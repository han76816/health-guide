"""透過 CLI 在暫存資料夾產生虛構題目、作答並核對分數。"""
import codecs
import csv
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reading_benchmark.py"
HEADER = "raw_name,value_raw,unit_raw,ref_raw"


class ReadingBenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "測試 A"
        self.response = self.root / "作答.csv"

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", SCRIPT, *args], cwd=self.root,
            capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.stderr if code else result.stdout

    def generate(self):
        self.cli("generate", self.folder)
        key = self.folder / "answer_key.csv"
        self.assertTrue(key.read_bytes().startswith(codecs.BOM_UTF8))
        with key.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            self.assertEqual(next(reader), HEADER.split(","))
            return list(reader)

    def submit(self, rows):
        with self.response.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(HEADER.split(","))
            writer.writerows(rows)
        return json.loads(self.cli("score", self.response, "--json"))

    def test_offline_report_matches_key_and_template_is_blank(self):
        rows = self.generate()
        self.assertEqual(len(rows), 12)
        report = (self.folder / "report.html").read_text(encoding="utf-8")
        self.assertIn("虛構", report)
        self.assertIn("@media print", report)
        self.assertNotRegex(report, r"https?:|<script|answer_key")
        table = ET.fromstring(report[report.index("<table>"):report.index("</table>") + 8])
        self.assertEqual([[cell.text for cell in tr] for tr in table.findall("tbody/tr")], rows)
        template = self.folder / "template.csv"
        self.assertTrue(template.read_bytes().startswith(codecs.BOM_UTF8))
        self.assertEqual(template.read_text(encoding="utf-8-sig").splitlines(), [HEADER])
        score = json.loads(self.cli("score", template, "--json"))
        self.assertEqual((score["correct"], score["total"], score["accuracy"]), (0, 12, 0))
        self.assertEqual(len(score["errors"]), 12)

    def test_uses_built_in_key_ignores_order_and_outer_spaces(self):
        rows = self.generate()
        (self.folder / "answer_key.csv").write_text("已另存", encoding="utf-8")
        rows[0][0] = " 空腹血糖 "
        self.assertEqual(self.submit(reversed(rows)),
                         {"correct": 12, "total": 12, "accuracy": 100, "errors": []})

    def test_counts_wrong_item_once_and_lists_each_field(self):
        rows = {row[0]: row for row in self.generate()}
        rows["糖化血色素"][1] = "5.6"
        rows["CRP"][1:] = ["0.05", "mg/dL", "<3.0"]
        rows["eGFR"][1] = "<90"
        rows["肌酸酐"][1] = ""
        score = self.submit(rows.values())
        self.assertEqual((score["correct"], score["total"], score["accuracy"]), (8, 12, 66.67))
        errors = score["errors"]
        self.assertEqual(len(errors), 6)
        self.assertIn(dict(type="mismatch", raw_name="CRP", field="value_raw",
                           expected="<0.05", actual="0.05"), errors)
        self.assertEqual({e["field"] for e in errors if e["raw_name"] == "CRP"},
                         {"value_raw", "unit_raw", "ref_raw"})
        text = self.cli("score", self.response)
        for phrase in ("66.67%", "CRP", "value_raw", "<0.05", "mg/dL", "<=3.0"):
            self.assertIn(phrase, text)

    def test_typo_duplicate_missing_and_extra(self):
        rows = self.generate()
        rows[1][0] = "糖化血色索"
        rows.pop(2)
        rows.extend([rows[0], ["未列項目", "9", "%", "<10"]])
        score = self.submit(rows)
        self.assertEqual((score["correct"], score["total"], score["accuracy"]), (9, 15, 60))
        self.assertCountEqual([(e["type"], e["raw_name"]) for e in score["errors"]], [
            ("missing", "糖化血色素"), ("missing", "HDL-C"), ("duplicate", "空腹血糖"),
            ("extra", "糖化血色索"), ("extra", "未列項目"),
        ])

    def test_refuses_existing_directory_without_overwriting(self):
        self.folder.mkdir()
        report = self.folder / "report.html"
        report.write_text("已存在", encoding="utf-8")
        self.assertIn("已存在", self.cli("generate", self.folder, code=2))
        self.assertEqual(list(self.folder.iterdir()), [report])
        self.assertEqual(report.read_text(encoding="utf-8"), "已存在")

    def test_invalid_files_return_cli_error(self):
        self.cli("score", self.response, code=2)
        for content in ("", "name,value", HEADER + "\nA,1", HEADER + "\nA,1,%,0,多",
                        HEADER + '\nA,"1,%,0'):
            with self.subTest(content=content):
                self.response.write_text(content, encoding="utf-8")
                self.cli("score", self.response, "--json", code=2)
        self.response.write_bytes(b"\xff\xff")
        self.cli("score", self.response, code=2)
