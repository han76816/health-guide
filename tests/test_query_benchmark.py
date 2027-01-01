"""用虛構答案模擬完成轉錄，測試經正式匯入和唯讀查詢後的逐字保真度。"""
import csv
import json
import subprocess
import sys

from test_health import Base, ROOT, row


class QueryBenchmarkTest(Base):
    def test_round_trip_and_deliberate_reading_errors(self):
        folder = self.tmp / "虛構報告"
        answer = self.tmp / "作答.csv"

        def benchmark(*args):
            return subprocess.check_output(
                [sys.executable, ROOT / "scripts/reading_benchmark.py", *args],
                encoding="utf-8", cwd=self.tmp)

        benchmark("generate", folder)
        key = folder / "answer_key.csv"
        with key.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fields = reader.fieldnames
            entries = [row(r["raw_name"], r["value_raw"], r["unit_raw"], r["ref_raw"],
                           collected_date="2026-04-16") for r in reader]
        rid = self.import_ok(entries, name="sample.csv", content=key.read_bytes(), date="2026-04-16")
        code, output = self.run_cmd("query", "--report", rid, "--json")
        self.assertEqual(code, 0, output)
        rows = json.loads(output)["results"]
        self.assertEqual(len(rows), 12)

        def grade(records):
            with answer.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fields, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(records)
            return json.loads(benchmark("score", answer, "--json"))

        self.assertEqual(grade(rows), {"correct": 12, "total": 12, "accuracy": 100, "errors": []})
        next(r for r in rows if r["raw_name"] == "CRP")["value_raw"] = "0.05"
        score = grade(r for r in rows if r["raw_name"] != "eGFR")
        self.assertEqual((score["correct"], score["total"], score["accuracy"]), (10, 12, 83.33))
        self.assertCountEqual([(err["type"], err["raw_name"]) for err in score["errors"]],
                              [("mismatch", "CRP"), ("missing", "eGFR")])
