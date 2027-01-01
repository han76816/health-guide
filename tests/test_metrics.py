"""JSON 匯入整合測試。全部在隔離目錄使用虛構資料。"""
import json
from unittest.mock import patch

from test_health import Base, h
import care
import metrics
import rhythm
import vault


def record(day="2024-02-29", **values):
    return dict(date=day, metrics=values)


class MetricTest(Base):
    def setUp(self):
        super().setUp()
        self.path = self.tmp / "input.json"
        self.events = self.p.data / "events.csv"

    def send(self, *records, source="fake"):
        self.path.write_text(json.dumps(dict(version=1, source=source, records=records)), encoding="utf-8")

    def preview(self):
        code, out = self.run_cmd("import-json", str(self.path))
        self.assertEqual(code, 0, out)
        self.assertIn("尚未寫入", out)
        return out.split()[-1]

    def confirm(self, token):
        return self.run_cmd("import-json", str(self.path), "--user-confirmed", "--review", token)

    def apply(self):
        code, out = self.confirm(self.preview())
        self.assertEqual(code, 0, out)
        self.assertNotIn("產生失敗", out)
        return out

    def test_chart_groups_and_wake_date(self):
        import report
        events = []
        for source, key, value in [("one", "weight_kg", 54), ("two", "weight_kg", 55),
                                   ("one", "night_wakes", ["01:10", "02:30"]), ("one", "steps", 0)]:
            _, entry = metrics.observation("2024-02-29", source, "", key, value)
            events.append(entry)
        series, wakes = report.daily_charts(events)
        self.assertEqual(wakes, {"2024-03-01": 2})
        self.assertEqual(sorted((g["source"], g["unit"], g["points"][0]["num"]) for g in series),
                         [("one", "kg", 54), ("one", "步", 0), ("two", "kg", 55)])

    def test_partial_night_then_fill_and_replay(self):
        self.send(record(night_wakes=["01:15", "04:00"]))
        raw = self.path.read_bytes()
        token = self.preview()
        self.assertFalse(self.events.exists())
        self.assertNotEqual(self.run_cmd("import-json", str(self.path), "--user-confirmed")[0], 0)
        self.assertEqual(self.confirm(token)[0], 0)
        self.assertEqual(raw, self.path.read_bytes())
        self.assertIn("01:15、04:00", care.history(h, self.p)[0]["title"])
        self.send(record(wake_time="07:20", bedtime="23:30", resleep="01:40", next_wake_time="06:55"),
                  record("2024-03-01", wake_time="06:55"))
        self.assertIn("新增 4 項，重複 1 項", self.apply())
        rows = {r["wake_date"]: r for r in rhythm.parts(h, self.p)["rows"]}
        self.assertEqual(set(rows), {"2024-02-29", "2024-03-01"})
        self.assertEqual(rows["2024-02-29"]["wake_time"], "07:20")
        r = rows["2024-03-01"]
        self.assertEqual((r["first_wake"], r["wake_time"], r["awake_min"], r["sleep_min"]),
                         ("01:15", "06:55", "", ""))
        old = self.events.read_bytes()
        self.assertIn("沒有新指標", self.apply())
        self.assertEqual(self.events.read_bytes(), old)
        self.assertIn("04:00", (self.p.output / "dashboard.html").read_text(encoding="utf-8"))
        self.assertEqual(self.run_cmd("verify")[0], 0)

    def test_units_multiple_readings_zero_and_different_sources(self):
        self.send(record(steps=0, x_demo={"value": 2.5, "unit": "分"}),
                  dict(record(weight_kg=55.5), time="07:00"), dict(record(weight_kg=56), time="20:00"))
        self.apply()
        self.send(record(steps=12), source="fake2")
        self.apply()
        rows = care.history(h, self.p)
        self.assertEqual(len(rows), 5)
        self.assertIn("步數 0", rows[0]["title"])
        self.assertIn("kg", rows[2]["title"])
        self.assertEqual(rows[2]["kind"], "home")
        self.assertEqual(self.run_cmd("snapshot")[0], 0)

    def test_wrong_data_rejected_as_a_file(self):
        for bad in [record(), record("2024-02-30", steps=1), record(steps=-1), record(steps=False),
                    record(stress=6), record(wake_time="24:01"), record(x_demo=1), record(steps=None),
                    record(weight_kg=float("nan")), record(bedtime="23:30", night_wakes=["06:00"],
                                                           next_wake_time="05:00"),
                    record(night_wakes=[]), record(night_wakes=["01:03", "01:03"]),
                    record(sleep_min=1441), record(stpes=5), dict(record(steps=0), name="fake")]:
            with self.subTest(bad=bad):
                self.send(record(exercise_min=20), bad)
                self.assertNotEqual(self.run_cmd("import-json", str(self.path))[0], 0)
        self.path.write_text('{"version":1,"version":1,"source":"fake","records":[{"date":"2024-01-01",'
                             '"metrics":{"steps":1}}]}', encoding="utf-8")
        self.assertIn("重複", self.run_cmd("import-json", str(self.path))[1])
        self.assertFalse(self.events.exists())

    def test_existing_sleep_merge_and_conflict_both_directions(self):
        self.assertEqual(self.run_cmd("sleep-add", "2024-03-01", "--bedtime", "23:00")[0], 0)
        before = self.p.sleep.read_bytes()
        self.send(record(next_wake_time="07:05"))
        self.apply()
        self.assertEqual(self.p.sleep.read_bytes(), before)
        view = rhythm.parts(h, self.p)["rows"]
        self.assertEqual([(r["bedtime"], r["wake_time"]) for r in view], [("23:00", "07:05")])
        self.send(record(steps=123, bedtime="22:55"))
        self.assertIn("衝突", self.run_cmd("import-json", str(self.path))[1])
        self.send(record(next_wake_time="07:00"))
        self.assertIn("不同值", self.run_cmd("import-json", str(self.path))[1])
        self.assertNotEqual(self.run_cmd("sleep-fix", "2024-03-01", "--set", "wake_time=06:00",
                                         "--reason", "虛構")[0], 0)
        self.assertEqual(self.p.sleep.read_bytes(), before)
        self.assertEqual(len(care.history(h, self.p)), 1)

    def test_review_changes_lock_and_failed_write(self):
        self.send(record(steps=0))
        old = self.preview()
        self.send(record(steps=1))
        self.assertNotEqual(self.confirm(old)[0], 0)
        token = self.preview()
        self.assertEqual(self.run_cmd("event", "life", "虛構", "--date", "2024-02-28")[0], 0)
        self.assertNotEqual(self.confirm(token)[0], 0)
        token = self.preview()
        before = self.events.read_bytes()
        with vault.writer(h, self.p):
            self.assertNotEqual(self.confirm(token)[0], 0)
        with patch.object(h.os, "replace", side_effect=PermissionError):
            self.assertNotEqual(self.confirm(token)[0], 0)
        self.assertEqual(self.events.read_bytes(), before)
        self.assertEqual(self.confirm(token)[0], 0)
        self.assertEqual(len(care.history(h, self.p)), 2)

    def test_schema_and_each_standard_field(self):
        code, text = self.run_cmd("metrics-schema")
        self.assertEqual(code, 0)
        specs = json.loads(text)["properties"]["records"]["items"]["properties"]["metrics"]["properties"]
        values = dict(wake_time="07:00", bedtime="23:10", night_wakes=["01:00"], resleep="01:10",
                      next_wake_time="07:10", awake_min=10, sleep_min=470, dinner_time="18:00")
        self.send(record(**{k: values.get(k, 1) for k in specs}))
        self.apply()
        self.assertEqual(len(care.history(h, self.p)), len(metrics.FIELDS))
        self.assertEqual(self.run_cmd("verify")[0], 0)
