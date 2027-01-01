"""只用暫存資料夾與虛構報告。"""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from test_health import Base, h, row
import care
import vault


class CareTest(Base):
    def prepare(self):
        return self.import_ok([row("ALT", "25", "U/L", "0-40", specimen="血清")])

    def test_track_and_complete(self):
        rid = self.prepare()
        step = ("track", "預約追蹤", "--basis", "自行安排", "--report", rid, "--due", "2030-02-28")
        self.assertNotEqual(self.run_cmd(*step[:-1], "2030-02-29")[0], 0)
        self.assertEqual(self.run_cmd(*step)[0], 0)
        self.assertNotEqual(self.run_cmd(*step)[0], 0)
        self.assertIn("預約追蹤", (self.p.output / "visit.html").read_text(encoding="utf-8"))
        self.assertEqual(self.run_cmd("complete", "T0001")[0], 0)
        self.assertNotEqual(self.run_cmd("complete", "T0001")[0], 0)
        self.assertTrue(care.history(h, self.p)[0]["done"])
        self.assertNotIn("預約追蹤", (self.p.output / "visit.html").read_text(encoding="utf-8"))
        self.assertIn("追蹤完成", (self.p.output / "dashboard.html").read_text(encoding="utf-8"))
        self.assertTrue(any((d / "events.csv").exists() for d in self.p.backups.iterdir()))

    def test_event_dates_sources_and_safe_rendering(self):
        self.prepare()
        step = ("event", "home", "測試</script><b>量測", "--date", "2024-01-01")
        for tail in [("--report", "UNKNOWN"), ("--until", "2023-12-31"), ("--date", "2999-01-01")]:
            self.assertNotEqual(self.run_cmd(*step, *tail)[0], 0)
        self.assertFalse(care.history(h, self.p))
        self.assertEqual(self.run_cmd(*step)[0], 0)
        page = (self.p.output / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("測試&lt;/script&gt;&lt;b&gt;量測", page)
        self.assertNotIn("測試</script>", page)
        self.assertEqual(len(self.results()), 1)

    def test_ai_versions_and_header_only(self):
        rid = self.prepare()
        path = self.p.data / "ai_notes.md"
        header = self.run_cmd("notes-version")[1].strip()
        note = f"依據報告：{rid}\n{header}\n## 綜合建議\n- **舊值**：確認"
        self.assertTrue(care.note_state("依據報告：\n" + rid, [{"id": rid}], "")["missing"])
        self.assertTrue(care.note_state("依據報告：" + rid, [{"id": rid}], "123")["stale"])
        path.write_text(note, encoding="utf-8")
        self.assertEqual(self.run_cmd("build")[0], 0)

        def warning():
            text = (self.p.output / "dashboard.html").read_text(encoding="utf-8")
            return json.JSONDecoder().raw_decode(text.split("const DATA = ", 1)[1])[0]["advice"]["stale"]

        self.assertFalse(warning())
        self.assertEqual(self.run_cmd("fix", rid + "-001", "--set", "value_raw=27", "--reason", "虛構更正")[0], 0)
        self.assertIn("資料已變動", warning())
        self.assertIn("資料已變動", (self.p.output / "健康分析報告.md").read_text(encoding="utf-8"))
        self.assertEqual(path.read_text(encoding="utf-8"), note)

    def test_visit_not_comparable_and_unclear(self):
        self.prepare()
        for day, v, ref, status in (("04", "22", "0-40", ""), ("05", "19", "0-45", ""), ("06", "99", "0-45", "unclear")):
            date = "2024-" + day + "-10"
            self.import_ok([row("ALT", v, "U/L", ref, specimen="血清", collected_date=date, review_status=status,
                                review_note="待核" if status else "")], name=day + ".jpg", date=date, content=day.encode())
        html = (self.p.output / "visit.html").read_text(encoding="utf-8")
        data = json.JSONDecoder().raw_decode(html.split("const data=", 1)[1])[0]
        self.assertEqual([p["value"] for p in data["items"][0]["history"]], ["19"])
        self.assertIn("參考區間不同", data["items"][0]["reason"])
        self.assertTrue(data["items"][0]["newer_pending"])
        self.assertNotIn("99", [pt["value"] for pt in data["items"][0]["history"]])
        self.assertIn("default-src 'none'", html)
        self.assertNotRegex(html, r'(src|href)="https?://')

    def test_summary_and_visit_first_result(self):
        self.prepare()
        self.assertEqual(self.run_cmd("track", "帶回報告", "--basis", "自行安排")[0], 0)
        html = (self.p.output / "visit.html").read_text(encoding="utf-8")
        info = json.JSONDecoder().raw_decode(html.split("const data=", 1)[1])[0]
        self.assertEqual(info["items"][0]["reason"], "首次已確認紀錄")
        self.assertEqual(len(info["items"][0]["history"]), 1)
        text = (self.p.output / "健康分析報告.md").read_text(encoding="utf-8")
        brief, full = text.split("# 完整報告與判讀依據")
        self.assertIn("帶回報告", brief)
        self.assertIn("最新一份報告", brief)
        self.assertIn("客觀檢驗結果", full)

    def test_snapshot_restore_and_corruption(self):
        self.prepare()
        self.run_cmd("event", "visit", "測試", "--date", "2024-03-10")
        self.assertEqual(self.run_cmd("snapshot")[0], 0)
        backup = next(self.p.backups.glob("health-*"))
        before = self.p.results.read_bytes()
        with tempfile.TemporaryDirectory() as outside:
            dest = Path(outside) / "restored"
            self.assertNotEqual(self.run_cmd("check-backup", str(backup), "--restore-to", str(self.tmp))[0], 0)
            args = ("check-backup", str(backup), "--restore-to", str(dest))
            code, msg = self.run_cmd(*args)
            self.assertEqual(code, 0, msg)
            self.assertEqual(vault.checksums(h, h.Paths(dest)), vault.checksums(h, self.p))
            self.assertNotEqual(self.run_cmd(*args)[0], 0)
            (backup / "data" / "events.csv").write_text("損壞", encoding="utf-8")
            dest2 = Path(outside) / "corrupt"
            self.assertNotEqual(self.run_cmd("check-backup", str(backup), "--restore-to", str(dest2))[0], 0)
            self.assertFalse(dest2.exists())
            self.assertEqual(self.p.results.read_bytes(), before)

    def test_concurrent_writer_and_failed_record(self):
        self.prepare()
        step = ("event", "life", "測試", "--date", "2024-03-10")
        with vault.writer(h, self.p):
            self.assertNotEqual(self.run_cmd(*step)[0], 0)
        self.assertFalse(care.history(h, self.p))
        self.assertEqual(self.run_cmd(*step)[0], 0)
        old = care.history(h, self.p)
        with patch.object(h, "write_csv", side_effect=h.HealthError("檔案被占用")):
            self.assertNotEqual(self.run_cmd("event", "visit", "受阻", "--date", "2024-01-01")[0], 0)
        self.assertEqual(care.history(h, self.p), old)

    def test_never_recreate_missing_official_table(self):
        self.prepare()
        moved = self.tmp / "hold.csv"
        self.p.results.rename(moved)
        for command in ("build", "verify", "recompute"):
            self.assertNotEqual(self.run_cmd(command)[0], 0)
            self.assertFalse(self.p.results.exists())
        moved.rename(self.p.results)
