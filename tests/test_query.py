"""唯讀查詢只使用暫存區的虛構報告。"""
import json
import subprocess
import sys

from test_health import Base, ROOT, h, row


class QueryTest(Base):
    def cli(self, *args, root=None, expected=0):
        cmd = [sys.executable, "-B", str(ROOT / "scripts/health.py"),
               "--root", str(root or self.tmp), "query", *args]
        proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", cwd=self.tmp)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        if expected:
            self.assertEqual(proc.stdout, "")
            self.assertNotIn("Traceback", proc.stderr)
            return proc.stderr
        self.assertEqual(proc.stderr, "")
        return proc.stdout

    def snapshot(self):
        return {f.relative_to(self.tmp): (f.stat().st_mtime_ns, f.read_bytes()) if f.is_file() else None
                for f in self.tmp.rglob("*")}

    def test_real_cli_read_only_includes_source_and_preserves_raw_values(self):
        rid = self.import_ok([row("空腹血糖", "98.0", "mg/dL", "70-99", specimen="血液"),
                              row("ALT", "<5", "U/L", "0-40")])
        before = self.snapshot()
        text = self.cli("ALT")
        for token in ("採檢日 2024-03-10", "虛構醫院", rid, "<5 U/L", "0-40", "方法 未註明"):
            self.assertIn(token, text)
        self.assertNotIn("空腹血糖", text)
        payload = json.loads(self.cli("fpg", "--report", rid, "--json"))
        self.assertEqual(payload["total"], 1)
        record, = payload["results"]
        self.assertEqual(record["value_raw"], "98.0")
        self.assertEqual(record["test_code"], "GLU_AC")
        self.assertEqual(record["status"], "參考區間內")
        self.assertEqual(record["date_kind"], "collected")
        self.assertEqual(record["specimen"], "血液")
        self.assertNotIn("archive_path", record)
        self.assertEqual(self.snapshot(), before)

    def test_review_filter_hides_private_notes(self):
        self.import_ok([row("ALT", "55", "U/L", "0-40", review_status="unclear", review_note="虛構備註")])
        self.assertEqual(json.loads(self.cli("--json")), {"total": 0, "results": []})
        self.assertIn("查無", self.cli("ALT"))
        answer = self.cli("--review", "unclear", "--json")
        self.assertNotIn("虛構備註", answer)
        record, = json.loads(answer)["results"]
        self.assertEqual(record["status"], "待核對")
        self.assertEqual(record["review_status"], "unclear")
        self.assertIn("待核對", self.cli("--review", "all"))

    def test_date_source_order_limit_and_combined_filters(self):
        # 模擬同一檢驗項目有採檢日、僅有報告日、無可用日期三種來源。
        reports, rows = [], []
        for index, (sample, printed) in enumerate([("", "2024-03-11"), ("2024-03-10", "2024-03-12"), ("", "")]):
            rid = f"R{index}"
            reports.append(dict(report_id=rid, report_date=printed, doc_type="lab", facility="虛構院所"))
            rows.append(row("GPT", "30", "U/L", "0-40", report_id=rid, result_id=f"{rid}-1", test_code="ALT",
                            standard_name="丙胺酸轉胺酶", collected_date=sample, facility="", review_status="confirmed"))
        h.write_csv(self.p.reports, h.REPORT_FIELDS, reports)
        h.write_csv(self.p.results, h.RESULT_FIELDS, rows)
        recent = json.loads(self.cli("alt", "--from", "2024-03-10", "--to", "2024-03-11",
                                     "--limit", "1", "--json"))
        self.assertEqual(recent["total"], 2)
        first, = recent["results"]
        self.assertEqual((first["date_kind"], first["date"], first["facility"]), ("report", "2024-03-11", "虛構院所"))
        self.assertIn("報告日 2024-03-11", self.cli("轉胺酶", "--report", "R0"))
        self.assertIn("日期不明", self.cli("GPT", "--report", "R2"))
        self.assertIn("查無", self.cli("--report", "R2", "--to", "2024-03-11"))
        self.assertIn("查無", self.cli("--report", "R1", "--from", "2024-03-11"))

    def test_empty_and_missing_do_not_initialize_tables_or_lock(self):
        before = self.snapshot()
        self.assertIn("查無", self.cli())
        self.assertIn("找不到", self.cli("--json", root=self.tmp / "missing", expected=2))
        self.assertEqual(self.snapshot(), before)

    def test_invalid_filters_fail_without_returning_data(self):
        for args in [("--from", "2023-02-29"), ("--from", "2024-03-02", "--to", "2024-03-01"),
                     ("--limit", "0"), ("--report", " "), (" ",)]:
            with self.subTest(args=args):
                self.assertIn("錯誤", self.cli(*args, "--json", expected=2))

    def test_orphan_result_fails_without_guessing_source(self):
        h.write_csv(self.p.results, h.RESULT_FIELDS, [row("ALT", "12", report_id="missing",
                                                         review_status="confirmed")])
        self.assertIn("找不到對應報告", self.cli("--json", expected=2))
