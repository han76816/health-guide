"""只使用隔離目錄中的虛構開關資料。"""
from unittest.mock import patch

from test_health import Base, h
import lights
import rhythm
import vault


class LightsTest(Base):
    def setUp(self):
        super().setUp()
        self.path = self.tmp / "sleeplog.csv"
        self.raw = ("2024/02/29 23:50,關閉檯燈\n\n2024-03-01 02:01:22,打開檯燈\n"
                    "2024-03-01 02:15,關閉檯燈\n2024-03-01 04:50,打開檯燈\n"
                    "2024-03-01 05:10,關閉檯燈\n2024-03-01 07:00,打開檯燈\n")
        self.path.write_text(self.raw, encoding="utf-8-sig")

    def preview(self):
        code, out = self.run_cmd("sleep-lights")
        self.assertEqual(code, 0, out)
        return out.strip().split()[-1]

    def confirm(self, token):
        return self.run_cmd("sleep-lights", "--review", token, "--user-confirmed")

    def test_multiple_and_replay(self):
        original = self.path.read_bytes()
        token = self.preview()
        self.assertFalse(self.p.sleep.exists())
        self.assertEqual(self.confirm(token)[0], 0)
        row, = h.read_csv(self.p.sleep, rhythm.SLEEP_FIELDS)
        self.assertEqual([row[k] for k in rhythm.TIME_FIELDS], ["23:50","02:01","02:15","07:00"])
        self.assertEqual((row["sleep_min"], row["awake_min"]), ("396", "34"))
        page = (self.p.output / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("夜醒 2 次", page)
        self.assertIn("04:50–05:10", page)
        self.assertIn("已有相同時間", page)
        self.assertEqual(self.run_cmd("verify")[0], 0)
        self.assertEqual(self.confirm(token)[0], 2)
        self.assertIn("可匯入 0 晚", self.confirm(self.preview())[1])
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(len(list(self.p.backups.iterdir())), 1)

    def test_midnight_and_zero(self):
        self.path.write_text("2024-02-29 19:00,關閉檯燈\n2024-02-29 20:00,打開檯燈\n"
                             "2024-03-01 08:05,打開檯燈\n2024-03-01 00:35,關閉檯燈\n"
                             "2024-03-01 23:15,關閉檯燈\n2024-03-02 04:00,打開檯燈\n"
                             "2024-03-02 04:30,關閉檯燈\n2024-03-02 07:00,打開檯燈", encoding="utf-8")
        _, rows, count, _ = lights.review(h, self.p)
        self.assertEqual(count, 2)
        self.assertEqual([(r["wake_date"], r["sleep_min"], r["awake_min"], r["first_wake"]) for r in rows],
                         [("2024-03-01","450","0",""), ("2024-03-02","435","30","04:00")])

    def test_incomplete_duplicate_and_bad(self):
        for raw in (self.raw.rsplit("2024",1)[0], self.raw.replace("02:15", "02:01"),
                    self.raw.replace("02:15,關閉", "02:15,打開")):
            self.path.write_text(raw, encoding="utf-8")
            out = self.confirm(self.preview())[1]
            self.assertIn("待核對", out)
            self.assertIn("可匯入 0 晚", out)
        self.path.write_text(self.raw+"broken", encoding="utf-8")
        self.assertEqual(self.run_cmd("sleep-lights")[0], 2)
        self.assertFalse(self.p.sleep.exists())

    def test_changed_locked_and_write_failure(self):
        token = self.preview()
        self.path.write_text(self.raw.replace("07:00","08:00"), encoding="utf-8")
        self.assertEqual(self.confirm(token)[0], 2)
        token = self.preview()
        with vault.writer(h, self.p):
            self.assertEqual(self.confirm(token)[0], 2)
        with patch.object(h.os, "replace", side_effect=PermissionError):
            self.assertEqual(self.confirm(token)[0], 2)
        self.assertFalse(self.p.sleep.exists())
        self.assertEqual(self.confirm(token)[0], 0)

    def test_preserve_existing(self):
        row = dict.fromkeys(rhythm.SLEEP_FIELDS, "")
        row.update(id="S0001", wake_date="2024-03-01", dinner_date="2024-02-29", dinner="麵",
                   note="測試", status="missing")
        h.write_csv(self.p.sleep, rhythm.SLEEP_FIELDS, [row])
        self.assertEqual(self.confirm(self.preview())[0], 0)
        saved, = h.read_csv(self.p.sleep, rhythm.SLEEP_FIELDS)
        self.assertEqual(saved["dinner"], "麵")
        self.assertIn("測試", saved["note"])
        self.path.write_text(self.raw.replace("07:00","08:00"), encoding="utf-8")
        self.assertIn("不覆蓋", self.confirm(self.preview())[1])
        self.assertEqual(h.read_csv(self.p.sleep, rhythm.SLEEP_FIELDS), [saved])

