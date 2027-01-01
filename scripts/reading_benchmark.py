"""用虛構報告測試讀圖。只把 report.html 的截圖或紙本照片交給受測者。

py scripts/reading_benchmark.py generate sample
py scripts/reading_benchmark.py score sample/response.csv [--json]
"""
import argparse
import csv
import json
import sys
from collections import defaultdict
from html import escape
from pathlib import Path


FIELDS = ("raw_name", "value_raw", "unit_raw", "ref_raw")
# 保留印刷原文，連尾數 0 都是考題。報告、答案檔與評分共用同一份虛構資料。
ITEMS = (
    ("空腹血糖", "98", "mg/dL", "70-99"),
    ("糖化血色素", "5.60", "%", "4.0-5.9"),
    ("HDL-C", "58", "mg/dL", ">=40"),
    ("LDL-C", "108", "mg/dL", "<130"),
    ("白血球計數", "6.08", "10^3/uL", "4.00-10.00"),
    ("紅血球計數", "4.80", "10^6/uL", "4.20-5.80"),
    ("血色素", "14.2", "g/dL", "12.0-16.0"),
    ("血球容積比", "42.1", "%", "36.0-48.0"),
    ("AST", "21", "U/L", "8-40"),
    ("肌酸酐", "0.81", "mg/dL", "0.60-1.20"),
    ("eGFR", ">90", "mL/min/1.73m^2", ">=60"),
    ("CRP", "<0.05", "mg/L", "<=3.0"),
)


def render_report():
    rows = "\n".join(
        "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in item) + "</tr>"
        for item in ITEMS
    )
    return """<!doctype html>
<html lang="zh-Hant-TW">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>虛構健檢報告｜讀圖測試 A</title>
<style>
body { margin:0; background:#e9efef; color:#183542; font:16px/1.45 "Microsoft JhengHei",sans-serif }
main { max-width:784px; margin:20px auto; padding:24px 36px; background:white;
       border-top:6px solid #087369; box-shadow:0 4px 20px #14394814 }
header,footer { display:flex; align-items:center; justify-content:space-between; gap:12px }
header { color:#05635d; font-weight:bold; letter-spacing:.08em }
strong { padding:4px 10px; border:1px solid; font-size:14px }
h1 { margin:10px 0 4px; font-size:30px; letter-spacing:.1em }
p,footer { font-size:14px; color:#405d68 }
p { margin:0 0 18px }
table { width:100%; border-collapse:collapse; text-align:left; white-space:nowrap }
th,td { padding:8px 14px; border-bottom:1px solid #cbd9dc }
th { background:#e3f2ef; color:#084f4d; border-block:2px solid #4c8784; font-size:15px }
td { font-family:Consolas,"Microsoft JhengHei",monospace; font-variant-numeric:tabular-nums }
td:nth-child(2) { font-weight:bold; font-size:17px }
tr:nth-child(4n) td { border-bottom:2px solid #83a5a7 }
footer { margin-top:16px }
@media screen and (max-width:700px) {
  main { padding:12px; margin:0; min-width:fit-content }
  th,td { padding:8px 5px; font-size:14px }
}
@page { size:A4; margin:15mm }
@media print {
  body { background:white; color:black }
  main { padding:6mm 0; margin:0; box-shadow:none }
  th,td { padding:3mm 2mm }
  tr { break-inside:avoid }
}
</style>
<main>
<header>示範健檢中心<strong>虛構樣本 ‧ 僅供讀圖測試</strong></header>
<h1>健康檢查報告</h1>
<p>採檢日期　2026-04-16　　報告編號　SAMPLE-A</p>
<table>
<thead><tr><th>檢驗項目</th><th>檢驗結果</th><th>單位</th><th>參考範圍</th></tr></thead>
<tbody>
""" + rows + """
</tbody>
</table>
<footer>本頁資料及參考範圍均為虛構，請勿用於醫療判斷。<span>1 / 1</span></footer>
</main>
</html>
"""


def generate(folder):
    try:
        folder.mkdir(parents=True)
    except FileExistsError:
        raise ValueError("目標已存在，請指定新的資料夾。") from None
    with (folder / "report.html").open("x", encoding="utf-8") as f:
        f.write(render_report())
    for name, rows in (("answer_key.csv", ITEMS), ("template.csv", ())):
        with (folder / name).open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            writer.writerows(rows)


def score(path):
    """依名稱逐項核對。多交的列加進分母，重複項目整組不計分。"""
    answers = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, strict=True)
        if next(reader, None) != list(FIELDS):
            raise ValueError("作答 CSV 首列須為 " + ",".join(FIELDS))
        for row in reader:
            if not row:
                continue
            if len(row) != len(FIELDS):
                raise ValueError(f"作答 CSV 第 {reader.line_num} 行須有 4 欄。")
            name, *values = (cell.strip() for cell in row)
            answers[name].append(values)

    correct, total = 0, len(ITEMS)
    errors = []

    def record(kind, name, field, expected, actual):
        errors.append(dict(type=kind, raw_name=name, field=field, expected=expected, actual=actual))

    for name, *key in ITEMS:
        rows = answers.pop(name, [])
        if not rows:
            record("missing", name, "raw_name", name, "")
        elif len(rows) > 1:
            total += len(rows) - 1
            record("duplicate", name, "raw_name", "1", str(len(rows)))
        elif rows[0] == key:
            correct += 1
        else:
            for field, expected, actual in zip(FIELDS[1:], key, rows[0]):
                if expected != actual:
                    record("mismatch", name, field, expected, actual)
    for name, rows in answers.items():
        total += len(rows)
        for _ in rows:
            record("extra", name, "raw_name", "", name)
    return dict(correct=correct, total=total, accuracy=round(100 * correct / total, 2), errors=errors)


def print_result(result):
    print(f"讀圖正確率 {result['accuracy']:.2f}%（答對 {result['correct']} / {result['total']} 項）")
    labels = {"missing": "漏答", "extra": "多答", "duplicate": "重複作答", "mismatch": "抄錄不符"}
    for error in result["errors"]:
        kind = error["type"]
        detail = ""
        if kind == "mismatch":
            detail = f" {error['field']} 應為 {error['expected']!r}，作答 {error['actual']!r}"
        elif kind == "duplicate":
            detail = f" 共 {error['actual']} 列，整組不計分"
        print(f"- {labels[kind]} {error['raw_name']!r}{detail}")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="使用虛構健檢報告測試逐項讀圖正確率。")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("generate", help="建立離線報告、標準答案和空白範本")
    build.add_argument("folder", type=Path, help="尚未建立的資料夾")
    check = commands.add_parser("score", help="核對作答 CSV，四欄全對才計分")
    check.add_argument("path", type=Path, help="作答 CSV（UTF-8）")
    check.add_argument("--json", action="store_true", help="以 JSON 顯示分數與錯誤明細")
    args = parser.parse_args()
    try:
        if args.command == "generate":
            generate(args.folder)
            print("已建立虛構報告 report.html、標準答案 answer_key.csv 和空白範本 template.csv。")
        else:
            result = score(args.path)
            if args.json:
                print(json.dumps(result))
            else:
                print_result(result)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
