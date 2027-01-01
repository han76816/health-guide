"""Health Agent 本機工具：掃描、建立待核對資料、檢查、匯入、更正與完整性驗證。

只用 Python 標準函式庫；view 指令另需 Pillow（PDF 另需 pdftoppm）。
本工具不連網，也不會刪除任何原始報告。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import unicodedata
from decimal import Decimal
from pathlib import Path

REPORT_FIELDS = ["report_id", "doc_type", "report_date", "facility", "imported_at", "notes"]
FILE_FIELDS = ["report_id", "page_no", "original_filename", "archive_path", "sha256"]
RESULT_FIELDS = [
    "result_id", "report_id", "source_page", "collected_date", "collected_time", "facility",
    "raw_name", "test_code", "standard_name", "specimen", "method",
    "value_raw", "comparator", "value_num", "unit_raw", "unit",
    "ref_raw", "ref_low", "ref_high", "flag_reported", "flag_computed",
    "review_status", "review_note",
]
SECOND_FIELDS = ["source_page", "collected_date", "raw_name", "value_raw", "unit_raw", "ref_raw", "flag_reported"]
# 可人工填寫或更正的欄位；其餘由程式計算
EDITABLE = {
    "source_page", "collected_date", "collected_time", "facility", "raw_name", "test_code", "specimen",
    "method", "value_raw", "unit_raw", "ref_raw", "ref_low", "ref_high", "flag_reported", "review_status",
}

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
TEXT_EXT = {".txt", ".csv", ".md"}
SUPPORTED = IMAGE_EXT | TEXT_EXT | {".pdf"}
IGNORED_NAMES = {"thumbs.db", "desktop.ini", ".gitkeep", ".ds_store"}


class HealthError(Exception):
    """可以直接顯示給使用者的錯誤。"""


# ---------- 路徑與 CSV ----------

class Paths:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.inbox = self.root / "inbox"
        self.archive = self.root / "archive"
        self.data = self.root / "data"
        self.staging = self.data / "staging"
        self.done = self.staging / "_done"
        self.backups = self.data / "backups"
        self.output = self.root / "output"
        self.catalog = self.root / "config" / "test_catalog.csv"
        self.reports = self.data / "reports.csv"
        self.files = self.data / "report_files.csv"
        self.results = self.data / "lab_results.csv"
        self.sleep = self.data / "sleep.csv"
        self.meds = self.data / "medication.csv"

    def ensure(self):
        for d in (self.inbox, self.archive, self.staging, self.backups, self.output):
            d.mkdir(parents=True, exist_ok=True)
        for path, fields in self.tables():
            if not path.exists():
                write_csv(path, fields, [])

    def personal(self):
        """使用者自行記錄的資料（事件、睡眠、用藥），可能尚未建立。"""
        return [self.data / "events.csv", self.sleep, self.meds]

    def tables(self):
        return ((self.reports, REPORT_FIELDS), (self.files, FILE_FIELDS), (self.results, RESULT_FIELDS))


def read_csv(path, fields, required=None):
    """required 有指定時，其餘欄位可省略（視為空白），但不接受不認得的欄位。"""
    if not path.exists():
        raise HealthError(f"找不到檔案：{path}")
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        names = reader.fieldnames or []
        missing = [c for c in required or fields if c not in names]
        unknown = [c for c in names if c not in fields] if required else []
        if missing:
            raise HealthError(f"{path.name} 缺少欄位：{', '.join(missing)}")
        if unknown:
            raise HealthError(f"{path.name} 有不認得的欄位：{', '.join(unknown)}")
        rows = []
        for n, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise HealthError(f"{path.name} 第 {n} 行的欄位數不符；內容含逗號時要用雙引號包起來。")
            rows.append({c: row.get(c, "").strip() for c in fields})
        return rows


def write_csv(path, fields, rows):
    """先寫暫存檔再取代，避免寫到一半損壞；utf-8-sig 讓 Excel 能正確顯示中文。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    try:
        os.replace(tmp, path)
    except PermissionError as e:
        raise HealthError(f"無法寫入 {path.name}，可能正被 Excel 開啟，請關閉後再試。") from e


def backup(p):
    target = p.backups / dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target.mkdir(parents=True)
    for path in [*(q for q, _ in p.tables()), *p.personal(), p.data / "ai_notes.md"]:
        if path.is_file():
            shutil.copy2(path, target / path.name)
    return target


def restore(p, folder):
    for path, _ in p.tables():
        # 內容沒變的檔案不必動，避免又碰到被鎖住的檔案
        if path.read_bytes() != (folder / path.name).read_bytes():
            shutil.copy2(folder / path.name, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---------- 文字、數值、單位 ----------

SUPER = str.maketrans({"⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5",
                       "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9"})


def clean(text):
    """統一全形半形與符號。上標先轉成 ^n，避免 10³ 變成 103。"""
    text = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "^" + m.group().translate(SUPER), text)
    text = unicodedata.normalize("NFKC", text)
    for a, b in (("≦", "<="), ("≤", "<="), ("≧", ">="), ("≥", ">="),
                 ("–", "-"), ("—", "-"), ("−", "-"), ("μ", "u"), ("×", "x")):
        text = text.replace(a, b)
    return text.strip()


def squash(text):
    return re.sub(r"\s+", "", clean(text)).casefold()


def norm_name(text):
    return "".join(c for c in clean(text).casefold() if c.isalnum() or c in "%#")


NUM = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"


def parse_value(raw):
    """回傳 (比較符號, 數字文字)。不是單純數字（如 1+、陰性、0-2）就回傳空白，保留原文。"""
    m = re.fullmatch(rf"(<=|>=|<|>)?\s*({NUM})", clean(raw))
    return (m.group(1) or "", m.group(2).replace(",", "").lstrip("+")) if m else ("", "")


def parse_ref(raw, unit_raw=""):
    """回傳 (下限, 含下限, 上限, 含上限)；無法明確判讀時回傳 None。"""
    text = re.sub(r"\s+", "", clean(raw))
    unit = re.sub(r"\s+", "", clean(unit_raw))
    if unit and text.casefold().endswith(unit.casefold()):
        text = text[: -len(unit)]
    if len(text) > 2 and text[0] + text[-1] in ("()", "[]"):
        text = text[1:-1]
    m = re.fullmatch(rf"({NUM})(?:-|~|至|to)({NUM})", text)
    if m:
        return m.group(1).replace(",", ""), True, m.group(2).replace(",", ""), True
    m = re.fullmatch(rf"(<=|>=|<|>)({NUM})", text)
    if m:
        op, n = m.group(1), m.group(2).replace(",", "")
        return ("", True, n, op == "<=") if op[0] == "<" else (n, op == ">=", "", True)
    return None


# 只統一「寫法」，不做任何換算
UNITS = {}
for _unit, _aliases in {
    "10^3/uL": ["10^3/ul", "x10^3/ul", "10*3/ul", "10e3/ul", "k/ul", "1000/ul", "thou/ul"],
    "10^6/uL": ["10^6/ul", "x10^6/ul", "10*6/ul", "10e6/ul", "m/ul", "million/ul"],
    "mL/min/1.73m^2": ["ml/min/1.73m^2", "ml/min/1.73m2", "ml/min/1.73"],
    "sec": ["sec", "secs", "second", "seconds", "秒"],
    "mm/hr": ["mm/hr", "mm/h", "mm/1hr"],
    "/HPF": ["/hpf", "hpf"], "/LPF": ["/lpf", "lpf"],
    "/uL": ["/ul", "cells/ul"],
    "S/CO": ["s/co"], "COI": ["coi"],
    "cm": ["cm", "公分", "公分cm"], "kg": ["kg", "公斤", "公斤kg"], "kg/m^2": ["kg/m2", "kg/m^2"], "kcal": ["kcal", "大卡"],
    "L": ["l", "公升"], "cm^2": ["cm^2", "cm2"], "分": ["分"], "°": ["°"],
    "mmHg": ["mmhg", "毫米汞柱", "毫米汞柱mmhg"], "次/分": ["次/分", "次/分time/min", "bpm"],
}.items():
    for _a in _aliases:
        UNITS[_a] = _unit
for _unit in ("% g/dL mg/dL ug/dL ng/dL g/L mg/L ug/L ng/mL pg/mL ug/mL fL pg U/L IU/L U/mL IU/mL mIU/mL "
              "uIU/mL mIU/L mU/L mmol/L umol/L nmol/L pmol/L mmol/mol mEq/L mL/min mg/g EU/dL").split():
    UNITS[_unit.casefold()] = _unit


def norm_unit(raw):
    """回傳 (單位, 是否認得)。"""
    key = squash(raw)
    return (UNITS[key], True) if key in UNITS else (raw.strip(), not key)


def specimen_group(text):
    t = clean(text).casefold()
    for group, words in (("尿液", ("尿", "urine")), ("糞便", ("糞", "便", "stool", "feces", "fecal")),
                         ("血液", ("血", "serum", "plasma", "blood"))):
        if any(w in t for w in words):
            return group
    return t


# ---------- 檢驗項目對照 ----------

class Catalog:
    FIELDS = ["test_code", "standard_name", "category", "specimen", "expected_units", "aliases", "plain"]

    def __init__(self, path):
        self.rows = {}
        self.index = {}
        for r in read_csv(path, self.FIELDS):
            if r["test_code"] in self.rows:
                raise HealthError(f"對照表的 test_code 重複：{r['test_code']}")
            r["units"] = r["expected_units"].split("|")
            self.rows[r["test_code"]] = r
            for alias in r["aliases"].split("|"):
                self.index.setdefault(norm_name(alias), set()).add(r["test_code"])

    def match(self, raw_name, specimen="", unit=""):
        """只有唯一符合才回傳代碼；無法確定時回傳候選清單，不猜。"""
        codes = self.index.get(norm_name(raw_name), set())
        if not codes:
            # 例如 GPT(ALT)：括號內外必須都指向同一項目，否則不自動對應
            # 「中文 英文」並列（如 血紅素 HGB）也一樣：兩邊都要指向同一項目
            parts = [s for s in re.split(r"[()\[\]]|(?<=[\u4e00-\u9fff])\s+(?=[A-Za-z])", clean(raw_name)) if norm_name(s)]
            if len(parts) > 1:
                codes = set.intersection(*(self.index.get(norm_name(s), set()) for s in parts))
        if specimen:
            codes = {c for c in codes if self.rows[c]["specimen"] == specimen_group(specimen)}
        if len(codes) > 1 and unit:
            codes = {c for c in codes if unit in self.rows[c]["units"]} or codes
        return (next(iter(codes)), []) if len(codes) == 1 else ("", sorted(codes))


# ---------- 計算欄位 ----------

NEGATIVE = {"-", "(-)", "陰性", "negative", "neg", "neg.", "nonreactive", "non-reactive", "陰性(-)", "negative(-)"}
POSITIVE = {"+", "(+)", "陽性", "positive", "pos", "reactive", "陽性(+)", "positive(+)"}


NORMAL_TEXT = {"正常", "無異狀", "無異常", "normal"}


def row_ref(row):
    ref = parse_ref(row["ref_raw"], row["unit_raw"])
    if ref is None and (row["ref_low"] or row["ref_high"]):
        ref = (row["ref_low"], True, row["ref_high"], True)
    return ref


def compute_flag(row):
    """依該報告自己的參考區間判斷 H/L/N/A；無法確定就留空。"""
    if not row["value_num"]:
        value, ref = squash(row["value_raw"]), squash(row["ref_raw"])
        if value in NORMAL_TEXT or (value and value == ref):
            return "N"  # 報告自己寫正常，或結果與參考值寫法相同（如 0-5）
        if ref in NEGATIVE:
            if value in NEGATIVE:
                return "N"
            if value in POSITIVE or re.fullmatch(r"\(?\d?\++\)?", value):
                return "A"
        return ""
    ref = row_ref(row)
    if ref is None:
        return ""
    low, low_inc, high, high_inc = ref
    v, op = Decimal(row["value_num"]), row["comparator"]
    lo = Decimal(low) if low else None
    hi = Decimal(high) if high else None
    below = lo is not None and (v < lo or (v == lo and not low_inc))
    above = hi is not None and (v > hi or (v == hi and not high_inc))
    if not op:
        return "L" if below else "H" if above else "N"
    if op[0] == "<":  # 真值小於 v
        if lo is not None and (v < lo or (v == lo and (op == "<" or not low_inc))):
            return "L"
        not_high = hi is None or v < hi or (v == hi and (op == "<" or high_inc))
        return "N" if not_high and (lo is None or lo <= 0) else ""
    if hi is not None and (v > hi or (v == hi and (op == ">" or not high_inc))):
        return "H"
    not_low = lo is None or v > lo or (v == lo and (op == ">" or low_inc))
    return "N" if not_low and hi is None else ""


def derive(row, catalog):
    """填入計算欄位，回傳提醒文字清單。"""
    notes = []
    row["unit"], known = norm_unit(row["unit_raw"])
    if not known:
        notes.append(f"單位「{row['unit_raw']}」不在已知清單，請確認是否看錯")
    row["comparator"], row["value_num"] = parse_value(row["value_raw"])

    code, candidates = catalog.match(row["raw_name"], row["specimen"], row["unit"])
    if not code and row["test_code"] in catalog.rows:
        code = row["test_code"]
        notes.append(f"項目由人工指定為 {code}")
    elif not code and candidates:
        notes.append(f"可能是 {' 或 '.join(candidates)}，需要檢體或單位才能確定")
    elif not code:
        notes.append("尚未列入項目對照表")
    row["test_code"] = code
    row["standard_name"] = catalog.rows[code]["standard_name"] if code else ""
    if code and row["value_num"] and row["unit"] not in catalog.rows[code]["units"]:
        notes.append(f"單位「{row['unit'] or '空白'}」不是此項目的常見單位")

    ref = parse_ref(row["ref_raw"], row["unit_raw"])
    if ref:
        row["ref_low"], row["ref_high"] = ref[0], ref[2]
    elif row["ref_low"] or row["ref_high"]:
        notes.append("參考區間上下限由人工填寫")
    elif not row["ref_raw"]:
        notes.append("報告沒有參考區間")
    elif row["value_num"]:
        notes.append("參考區間無法自動判讀，未計算異常標記")
    row["flag_computed"] = ""
    if all(valid_number(row[c]) for c in ("ref_low", "ref_high")):
        row["flag_computed"] = compute_flag(row)
    return notes


def valid_number(text):
    return not text or re.fullmatch(r"-?\d+(\.\d+)?", text) is not None


def parse_date(text):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        d = dt.date.fromisoformat(text)
    except ValueError:
        return None
    return d if dt.date(1950, 1, 1) <= d <= dt.date.today() else None


# ---------- 檢查 ----------
# fatal：一定要修正；decide：要使用者決定；warn：提醒；dup：重複，自動略過
STATUSES = {"", "accepted", "unclear", "skip"}


def flag_kind(text):
    t = squash(text)
    if not t:
        return ""
    if t in {"n", "normal", "正常"}:
        return "N"
    if t[0] in "h↑▲" or "高" in t:
        return "H"
    if t[0] in "l↓▼" or "低" in t:
        return "L"
    return "A"


def same_day(a, b, report_dates):
    """兩筆都有採檢日期就比採檢日期；有一筆沒印時，改比報告日期。"""
    if a["collected_date"] and b["collected_date"]:
        return a["collected_date"] == b["collected_date"]
    day = report_dates.get(a["report_id"], "")
    return bool(day) and day == report_dates.get(b["report_id"], "")


def same_value(a, b):
    if a["value_num"] and b["value_num"]:
        return (a["comparator"], a["unit"], Decimal(a["value_num"])) == (b["comparator"], b["unit"], Decimal(b["value_num"]))
    return squash(a["value_raw"]) == squash(b["value_raw"]) and a["unit"] == b["unit"]


def same_item(a, b, report_dates):
    """同一天、同項目、同檢體，而且採檢時間沒有明確不同。"""
    if not same_day(a, b, report_dates):
        return False
    if a["collected_time"] and b["collected_time"] and a["collected_time"] != b["collected_time"]:
        return False
    if a["specimen"] and b["specimen"] and specimen_group(a["specimen"]) != specimen_group(b["specimen"]):
        return False
    if a["test_code"] and b["test_code"]:
        return a["test_code"] == b["test_code"]
    return norm_name(a["raw_name"]) == norm_name(b["raw_name"])


def check_row(row, catalog, pages, report_date):
    issues = []
    add = lambda level, msg: issues.append((level, msg))
    status = row["review_status"]
    if status not in STATUSES:
        add("fatal", f"review_status「{status}」無效，只能是空白、accepted、unclear 或 skip")
    if status and not row["review_note"]:
        add("fatal", f"標為 {status} 時必須在 review_note 說明原因")
    for msg in derive(row, catalog):
        add("warn", msg)
    if not row["raw_name"]:
        add("fatal", "缺少原始項目名稱")
    m = re.fullmatch(r"(\d+)(?:p[1-9]\d*)?", row["source_page"])
    if not m or m.group(1) not in pages:
        add("fatal", f"來源頁「{row['source_page']}」不存在")
    for col in ("ref_low", "ref_high"):
        if not valid_number(row[col]):
            add("fatal", f"{col} 必須是數字")
    if not row["collected_date"]:
        if not report_date:
            add("decide", "採檢日期與報告日期都沒有")
    elif not parse_date(row["collected_date"]):
        add("fatal", f"採檢日期「{row['collected_date']}」無效（需為西元 YYYY-MM-DD，且不可晚於今天）")
    elif report_date and row["collected_date"] > report_date:
        add("decide", "採檢日期晚於報告日期")
    if row["collected_time"] and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", row["collected_time"]):
        add("fatal", "採檢時間格式需為 HH:MM")
    if not row["value_raw"]:
        add("decide", "沒有數值")
    elif not row["value_num"] and re.search(r"\d", row["value_raw"]):
        add("warn", "內容含數字但不是單純數值，只保留原文")
    if not row["facility"]:
        add("warn", "缺少醫療院所")
    if all(row[c] and valid_number(row[c]) for c in ("ref_low", "ref_high")) and \
            Decimal(row["ref_low"]) > Decimal(row["ref_high"]):
        add("decide", "參考區間下限大於上限，可能看錯")
    return issues


def compare_second_read(rows, second):
    """比對兩次判讀。回傳 {列索引: 差異} 與只出現在第二次的項目。"""
    key = lambda r: (r["source_page"], r["collected_date"], norm_name(r["raw_name"]))
    pool = {}
    for r in second:
        pool.setdefault(key(r), []).append(r)
    diffs = {}
    labels = {"value_raw": "數值", "unit_raw": "單位", "ref_raw": "參考區間", "flag_reported": "報告標記"}
    for i, row in enumerate(rows):
        matches = pool.get(key(row))
        if not matches:
            diffs[i] = ["第二次判讀沒有這一項（名稱、頁次或日期可能不同）"]
            continue
        other = matches.pop(0)
        found = [f"兩次判讀的{label}不同：「{row[c]}」與「{other[c]}」"
                 for c, label in labels.items() if squash(row[c]) != squash(other[c])]
        if found:
            diffs[i] = found
    return diffs, [r for group in pool.values() for r in group]


def evaluate(p, report_id):
    """讀取待核對資料並完成全部檢查，不寫入任何檔案。"""
    folder = staging_dir(p, report_id)
    catalog = Catalog(p.catalog)
    report = read_csv(folder / "report.csv", REPORT_FIELDS)
    files = read_csv(folder / "files.csv", FILE_FIELDS)
    rows = read_csv(folder / "results.csv", RESULT_FIELDS, ["source_page", "raw_name", "value_raw"])
    general = []  # 報告層級問題
    if len(report) != 1:
        raise HealthError("report.csv 必須剛好一筆。")
    report = report[0]
    if report["report_id"] != report_id or not files or any(f["report_id"] != report_id for f in files):
        raise HealthError("待核對資料的報告編號不一致。")
    if report["doc_type"] not in {"lab", "health_check", "inbody"}:
        general.append(("fatal", "無效的報告類型"))
    if report["report_date"] and not parse_date(report["report_date"]):
        general.append(("fatal", f"報告日期「{report['report_date']}」無效"))
    for f in files:
        src = p.inbox / f["original_filename"]
        if not src.is_file():
            general.append(("fatal", f"找不到原始檔：inbox/{f['original_filename']}"))
        elif sha256(src) != f["sha256"]:
            general.append(("fatal", f"原始檔內容已改變：inbox/{f['original_filename']}"))
    known = {f["sha256"]: f["report_id"] for f in read_csv(p.files, FILE_FIELDS)}
    for f in files:
        if f["sha256"] in known:
            general.append(("fatal", f"{f['original_filename']} 已匯入過（{known[f['sha256']]}）"))
    if not rows:
        general.append(("fatal", "還沒有任何檢驗項目"))

    if report["report_date"] and any(not r["collected_date"] for r in rows):
        general.append(("warn", "報告沒有印採檢日期，該欄留空；重複檢查與時間排序改用報告日期"))

    pages = {f["page_no"] for f in files}
    reports = read_csv(p.reports, REPORT_FIELDS) + [report]
    types = {r["report_id"]: r["doc_type"] for r in reports}
    report_dates = {r["report_id"]: r["report_date"] for r in reports}
    existing = read_csv(p.results, RESULT_FIELDS)
    issues = []
    for n, row in enumerate(rows, 1):
        row["report_id"], row["result_id"] = report_id, f"{report_id}-{n:03d}"
        issues.append(check_row(row, catalog, pages, report["report_date"]))
    covered = {r["source_page"].split("p")[0] for r in rows}
    for page in sorted(pages - covered, key=int):
        general.append(("warn", f"第 {page} 個檔案沒有擷取到任何項目，請確認是否遺漏"))

    if any(Path(f["original_filename"]).suffix.lower() not in TEXT_EXT for f in files):
        second_path = folder / "second_read.csv"
        second = read_csv(second_path, SECOND_FIELDS) if second_path.exists() else []
        if not second:
            general.append(("fatal", "尚未完成第二次判讀（second_read.csv）"))
        else:
            diffs, extra = compare_second_read(rows, second)
            for i, msgs in diffs.items():
                issues[i] += [("decide", m) for m in msgs]
            for r in extra:
                general.append(("fatal", f"第二次判讀多出：第 {r['source_page']} 頁「{r['raw_name']}」{r['value_raw']}，"
                                         "請回到原圖確認是否漏列"))

    marked = any(flag_kind(r["flag_reported"]) in ("H", "L", "A") for r in rows)
    for i, row in enumerate(rows):
        check_flags(row, marked, issues[i])
        check_magnitude(row, existing, issues[i], report_dates)
        if row["review_status"] == "skip":
            continue
        # 已正式匯入的資料優先，其次是同份報告中較前面的項目
        earlier = [r for r, iss in zip(rows[:i], issues) if r["review_status"] != "skip"
                   and not any(level == "dup" for level, _ in iss)]
        for old in existing + earlier:
            if not same_item(row, old, report_dates):
                continue
            same_place = squash(row["facility"]) == squash(old["facility"])
            if (types.get(old["report_id"]) == "inbody") != (report["doc_type"] == "inbody"):
                continue
            same_context = types.get(old["report_id"]) == report["doc_type"] and all(
                squash(old[c]) == squash(row[c]) for c in ("method", "specimen", "ref_raw", "flag_reported", "collected_time"))
            if same_context and same_value(row, old) and same_place and row["review_status"] == "" and old["review_status"] != "unclear":
                issues[i].append(("dup", f"與 {old['result_id']} 相同，匯入時自動略過"))
            elif same_value(row, old):
                issues[i].append(("decide", f"可能與 {old['result_id']} 重複（{old['facility'] or '院所空白'}）"))
            else:
                issues[i].append(("decide", f"與 {old['result_id']} 同日同項目但結果不同："
                                            f"既有「{old['value_raw']} {old['unit']}」"))
            break
    return folder, report, files, rows, issues, general


def check_flags(row, marked, issues):
    reported, computed = flag_kind(row["flag_reported"]), row["flag_computed"]
    if not computed:
        return
    if reported in ("H", "L") and computed != reported or reported == "A" and computed == "N" \
            or reported == "N" and computed != "N":
        issues.append(("decide", f"報告標記「{row['flag_reported']}」與依參考區間判斷的 {computed} 不符，可能看錯"))
    elif not reported and computed != "N":
        issues.append(("decide" if marked else "warn", f"依參考區間應為 {computed}，但報告沒有標記"))


def check_magnitude(row, existing, issues, report_dates):
    if not row["value_num"]:
        return
    v = abs(Decimal(row["value_num"]))
    low, high = row["ref_low"], row["ref_high"]
    if high and valid_number(high) and Decimal(high) > 0 and v > Decimal(high) * 10 or \
            low and valid_number(low) and Decimal(low) > 0 and v < Decimal(low) / 10:
        issues.append(("warn", "數值與參考區間相差超過 10 倍，請確認小數點"))
    past = [r for r in existing if row["test_code"] and r["test_code"] == row["test_code"] and r["unit"] == row["unit"]
            and r["value_num"] and r["review_status"] == "confirmed"]
    if past:
        when = lambda r: r["collected_date"] or report_dates.get(r["report_id"], "")
        last = max(past, key=when)
        old = abs(Decimal(last["value_num"]))
        if old and v and (v / old >= 5 or old / v >= 5):
            issues.append(("warn", f"與 {when(last)} 的 {last['value_raw']} 相差 5 倍以上，請確認小數點"))


def is_blocking(row, level):
    return level == "fatal" or level == "decide" and row["review_status"] == ""


def blockers(rows, issues, general):
    out = [msg for level, msg in general if level == "fatal"]
    for row, iss in zip(rows, issues):
        out += [f"{row['result_id'][-3:]} {row['raw_name']}：{msg}" for level, msg in iss if is_blocking(row, level)]
    return out


def render_review(report, files, rows, issues, general):
    cell = lambda s: (s or "").replace("|", "\\|").replace("\n", " ") or "—"
    blocked = blockers(rows, issues, general)
    is_dup = [any(level == "dup" for level, _ in iss) for iss in issues]
    skip = sum(r["review_status"] == "skip" for r in rows)
    unclear = sum(r["review_status"] == "unclear" for r in rows)
    lines = [
        f"# 核對表 {report['report_id']}", "",
        f"- 報告類型：{cell(report['doc_type'])}",
        f"- 醫療院所：{cell(report['facility'])}",
        f"- 報告日期：{cell(report['report_date'])}",
        f"- 共 {len(rows)} 項；重複略過 {sum(is_dup)} 項、人工略過 {skip} 項、待確認 {unclear} 項",
        f"- **{'尚有 %d 個問題要先處理' % len(blocked) if blocked else '檢查通過，等待使用者確認'}**",
        f"- 備註：{cell(report['notes'])}", "", "## 原始檔", "",
    ]
    lines += [f"{f['page_no']}. {f['original_filename']}" for f in files]
    if blocked:
        lines += ["", "## 要先處理的問題", ""] + [f"- {b}" for b in blocked]
    remarks = [msg for level, msg in general if level == "warn"]
    if remarks:
        lines += ["", "## 提醒", ""] + [f"- {m}" for m in remarks]
    lines += ["", "## 全部項目", "",
              "| 序 | 頁 | 採檢日期 | 原始名稱 | 標準名稱 | 數值 | 單位 | 參考區間 | 報告標記 | 程式判斷 | 狀態 | 說明 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    names = {"": "待你確認", "accepted": "已決定", "unclear": "**待確認**", "skip": "略過"}
    for row, iss, dup in zip(rows, issues, is_dup):
        state = "重複略過" if dup else names.get(row["review_status"], "無效")
        if any(is_blocking(row, level) for level, _ in iss):
            state = "**有問題**"
        comment = "；".join([m for _, m in iss] + ([row["review_note"]] if row["review_note"] else []))
        context = "、".join(row[c] for c in ("facility", "specimen", "method") if row[c])
        comment = "；".join(filter(None, (context, comment)))
        when = " ".join(x for x in (row["collected_date"], row["collected_time"]) if x)
        cols = [row["result_id"][-3:], row["source_page"], when, row["raw_name"], row["standard_name"], row["value_raw"],
                row["unit_raw"], row["ref_raw"], row["flag_reported"], row["flag_computed"], state, comment]
        lines.append("| " + " | ".join(cell(c) for c in cols) + " |")
    return "\n".join(lines) + "\n"


# ---------- 指令 ----------

def natural(path):
    return [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", str(path))]


def report_files(item):
    files = [item] if item.is_file() else [f for f in item.rglob("*") if f.is_file()]
    return sorted((f for f in files if f.name.casefold() not in IGNORED_NAMES), key=natural)


def inbox_items(p):
    """依 inbox 第一層的檔案與資料夾分組列出。"""
    for item in sorted(p.inbox.iterdir(), key=lambda x: natural(x.name)):
        files = report_files(item)
        if files:
            yield item, files


def staged_files(p):
    return [f for d in sorted(p.staging.iterdir()) if (d / "files.csv").is_file()
            for f in read_csv(d / "files.csv", FILE_FIELDS)]


def cmd_scan(p, _args):
    archived = {f["sha256"]: f"已匯入過（{f['report_id']}）" for f in read_csv(p.files, FILE_FIELDS)}
    staged = {f["original_filename"]: f for f in staged_files(p)}
    seen, count = {}, 0
    for item, files in inbox_items(p):
        count += 1
        print(f"[{item.name}]")
        for f in files:
            rel = f.relative_to(p.inbox).as_posix()
            digest = sha256(f)
            if f.suffix.lower() not in SUPPORTED:
                state = "不支援，HEIC 請先轉成 JPG" if f.suffix.lower() in (".heic", ".heif") else "不支援的格式"
            elif digest in archived:
                state = archived[digest]
            elif digest in seen:
                state = f"與 {seen[digest]} 完全相同"
            elif rel in staged:
                state = f"已在核對中（{staged[rel]['report_id']}）"
            else:
                state = "待處理"
            seen.setdefault(digest, rel)
            print(f"  - {rel}：{state}")
    print(f"共 {count} 個項目。同一資料夾有多張圖時，請先確認是同一份報告，或是多份報告。" if count else "inbox 沒有待處理的報告。")


def cmd_stage(p, args):
    files = []
    for name in args.item:  # 同一份報告可以是多個檔案，依輸入順序編頁
        item = (p.inbox / name).resolve()
        if item == p.inbox or p.inbox not in item.parents or not item.exists():
            raise HealthError(f"inbox 裡找不到：{name}")
        found = report_files(item)
        if not found:
            raise HealthError(f"裡面沒有可處理的檔案：{name}")
        files += found
    bad = [f.name for f in files if f.suffix.lower() not in SUPPORTED]
    if bad:
        raise HealthError(f"有不支援的檔案：{', '.join(bad)}")
    if args.date != "unknown" and not parse_date(args.date):
        raise HealthError("--date 需為西元 YYYY-MM-DD 且不可晚於今天；看不出日期時用 unknown。")
    if args.report_date and not parse_date(args.report_date):
        raise HealthError("--report-date 需為西元 YYYY-MM-DD 且不可晚於今天。")
    digests = [sha256(f) for f in files]
    if len(set(digests)) != len(digests):
        raise HealthError("這份報告裡有兩個完全相同的檔案，請先確認。")
    known = {f["sha256"]: f["report_id"] for f in read_csv(p.files, FILE_FIELDS) + staged_files(p)}
    for f, d in zip(files, digests):
        if d in known:
            raise HealthError(f"{f.name} 已匯入過或正在核對（{known[d]}）。")

    # 報告沒印採檢日期時，編號改用報告日期
    day = args.report_date if args.date == "unknown" and args.report_date else args.date
    prefix = "R" + day.replace("-", "")
    used = {r["report_id"] for r in read_csv(p.reports, REPORT_FIELDS)}
    used |= {d.name for d in p.staging.iterdir()}
    n = 1
    while f"{prefix}-{n:02d}" in used:
        n += 1
    report_id = f"{prefix}-{n:02d}"
    folder = p.staging / report_id
    folder.mkdir()
    write_csv(folder / "report.csv", REPORT_FIELDS, [{
        "report_id": report_id, "doc_type": "lab", "report_date": args.report_date,
        "facility": args.facility, "imported_at": "", "notes": ""}])
    write_csv(folder / "files.csv", FILE_FIELDS, [{
        "report_id": report_id, "page_no": i, "original_filename": f.relative_to(p.inbox).as_posix(),
        "archive_path": "", "sha256": d} for i, (f, d) in enumerate(zip(files, digests), 1)])
    write_csv(folder / "results.csv", RESULT_FIELDS, [])
    write_csv(folder / "second_read.csv", SECOND_FIELDS, [])
    print(f"已建立 {report_id}，共 {len(files)} 個檔案：{folder}")
    for i, f in enumerate(files, 1):
        print(f"  第 {i} 個：{f.relative_to(p.inbox).as_posix()}")


def staging_dir(p, report_id):
    if not re.fullmatch(r"R(\d{8}|unknown)-\d{2,}", report_id):
        raise HealthError(f"報告編號格式不正確：{report_id}")
    folder = p.staging / report_id
    if not folder.is_dir():
        raise HealthError(f"找不到待核對的報告：{report_id}")
    return folder


def cmd_view(p, args):
    """產生放大、轉正或裁切的副本供判讀，原圖不動。"""
    from PIL import Image, ImageOps
    folder = staging_dir(p, args.report_id)
    m = re.fullmatch(r"(\d+)(?:p([1-9]\d*))?", args.page)
    entry = next((f for f in read_csv(folder / "files.csv", FILE_FIELDS) if m and f["page_no"] == m.group(1)), None)
    if not entry:
        raise HealthError(f"沒有第 {args.page} 頁。")
    src = p.inbox / entry["original_filename"]
    out_dir = folder / "view"
    out_dir.mkdir(exist_ok=True)
    if src.suffix.lower() == ".pdf":
        page = m.group(2) or "1"
        base = out_dir / f"{args.page}_pdf"
        subprocess.run(["pdftoppm", "-r", "200", "-f", page, "-l", page, "-singlefile", "-png", str(src), str(base)],
                       check=True)
        src = base.with_suffix(".png")
    elif src.suffix.lower() not in IMAGE_EXT:
        raise HealthError("文字檔請直接開啟。")
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        if args.rotate:
            im = im.rotate(-args.rotate, expand=True, fillcolor="white", resample=Image.Resampling.BICUBIC)
        if args.crop:
            try:
                l, t, r, b = (float(x) for x in args.crop.split(","))
            except ValueError:
                raise HealthError("--crop 格式為 左,上,右,下 的百分比，例如 0,0,100,50")
            if not (0 <= l < r <= 100 and 0 <= t < b <= 100):
                raise HealthError("--crop 的範圍需在 0 到 100，且左小於右、上小於下。")
            im = im.crop((int(im.width * l / 100), int(im.height * t / 100),
                          int(im.width * r / 100), int(im.height * b / 100)))
        if args.scale != 1:
            im = im.resize((max(1, int(im.width * args.scale)), max(1, int(im.height * args.scale))),
                           Image.Resampling.LANCZOS)
        n = len(list(out_dir.glob("view_*.png"))) + 1
        out = out_dir / f"view_{n:02d}_p{args.page}.png"
        im.save(out)
    print(f"{out}（{im.width}x{im.height}）")


def checked_review(folder, *values):
    digest = hashlib.sha256()
    for name in ("report.csv", "files.csv", "results.csv", "second_read.csv"):
        file = folder / name
        digest.update((name + (sha256(file) if file.is_file() else "-")).encode())
    return render_review(*values) + f"\n資料指紋 {digest.hexdigest()}\n"


def cmd_check(p, args):
    folder, report, files, rows, issues, general = evaluate(p, args.report_id)
    write_csv(folder / "results.csv", RESULT_FIELDS, rows)
    (folder / "review.md").write_text(checked_review(folder, report, files, rows, issues, general), encoding="utf-8")
    blocked = blockers(rows, issues, general)
    warns = sum(level == "warn" for iss in issues for level, _ in iss) + sum(lv == "warn" for lv, _ in general)
    dups = sum(any(level == "dup" for level, _ in iss) for iss in issues)
    print(f"{args.report_id}：{len(rows)} 項，重複 {dups} 項，提醒 {warns} 則，需處理 {len(blocked)} 個")
    for b in blocked:
        print(f"  ✗ {b}")
    print(f"核對表：{folder / 'review.md'}")
    return 1 if blocked else 0


def cmd_commit(p, args):
    if not args.user_confirmed:
        raise HealthError("必須先讓使用者看過核對表並明確同意，才能加上 --user-confirmed 匯入。")
    folder, report, files, rows, issues, general = evaluate(p, args.report_id)
    blocked = blockers(rows, issues, general)
    if blocked:
        raise HealthError("還有問題未處理：\n  " + "\n  ".join(blocked))
    review = folder / "review.md"
    if not review.exists() or review.read_text(encoding="utf-8") != checked_review(folder, report, files, rows, issues, general):
        raise HealthError("資料在核對表產生後有變動，請重新執行 check，並讓使用者再看一次。")

    keep = []
    for row, iss in zip(rows, issues):
        if row["review_status"] == "skip" or any(level == "dup" for level, _ in iss):
            continue
        keep.append({**row, "review_status": "unclear" if row["review_status"] == "unclear" else "confirmed"})
    skipped = len(rows) - len(keep)
    report["imported_at"] = dt.datetime.now().isoformat(timespec="seconds")
    if skipped:
        note = f"略過 {skipped} 項重複或不匯入的項目，詳見 staging/_done/{args.report_id}/review.md"
        report["notes"] = "；".join(x for x in (report["notes"], note) if x)

    year = args.report_id[1:5] if args.report_id[1].isdigit() else "unknown"
    dest = p.archive / year / args.report_id
    if dest.exists():
        raise HealthError(f"歸檔位置已存在，請先確認：{dest}")
    moves = []
    for f in files:
        target = dest / f"{int(f['page_no']):02d}_{Path(f['original_filename']).name}"
        f["archive_path"] = target.relative_to(p.root).as_posix()
        moves.append((p.inbox / f["original_filename"], target, f["sha256"]))

    new = {p.reports: [report], p.files: files, p.results: keep}
    saved = backup(p)
    moved = []
    try:
        dest.mkdir(parents=True)
        for src, target, digest in moves:
            os.rename(src, target)  # 同一顆硬碟內改位置，不重寫內容
            moved.append((src, target))
            if sha256(target) != digest:
                raise HealthError(f"歸檔後內容不一致：{target.name}")
        for path, fields in p.tables():
            write_csv(path, fields, read_csv(path, fields) + new[path])
    except BaseException:
        # 先還原原始檔，再還原 CSV；任何一步失敗都不能留下只完成一半的匯入
        for src, target in reversed(moved):
            os.rename(target, src)
        if dest.is_dir():
            dest.rmdir()
        restore(p, saved)
        raise
    # 以下只是收尾，失敗不影響已完成的匯入
    try:
        for _, target, _ in moves:
            os.chmod(target, stat.S_IREAD)
        p.done.mkdir(exist_ok=True)
        os.rename(folder, p.done / args.report_id)
        for d in sorted({d for src, _, _ in moves for d in src.parents if p.inbox in d.parents},
                        key=lambda d: -len(d.parts)):
            if not any(d.iterdir()):
                d.rmdir()  # 只移除已經空的子資料夾
    except OSError as e:
        print(f"提醒：匯入已完成，但收尾時有檔案被占用：{e}")
    print(f"已匯入 {args.report_id}：{len(keep)} 項，略過 {skipped} 項。原始檔：{dest}")
    refresh(p)


def save_events(p, rows):
    """呼叫端已持有 vault.writer，校驗完畢後才備份及取代正式檔。"""
    import care
    backup(p)
    write_csv(p.data / "events.csv", care.FIELDS, rows)


def refresh(p):
    """資料更新後重新產生儀表板與分析報告；失敗不影響已寫入的資料。"""
    try:
        cmd_build(p, None)
    except Exception as e:
        print(f"提醒：資料已更新，但儀表板產生失敗：{e}")


def cmd_build(p, _args):
    import report
    for path in report.build(sys.modules[__name__], p):
        print(f"已產生：{path}")


def cmd_fix(p, args):
    """更正已匯入的一筆資料，保留備份與更正紀錄。"""
    rows = read_csv(p.results, RESULT_FIELDS)
    row = next((r for r in rows if r["result_id"] == args.result_id), None)
    if not row:
        raise HealthError(f"找不到 {args.result_id}")
    if not args.reason.strip():
        raise HealthError("必須說明更正原因。")
    changes = []
    for pair in args.set:
        col, sep, value = pair.partition("=")
        if not sep or col not in EDITABLE:
            raise HealthError(f"不能更正「{pair}」，可更正的欄位：{', '.join(sorted(EDITABLE))}")
        if col == "review_status" and value not in ("confirmed", "unclear"):
            raise HealthError("review_status 只能改為 confirmed 或 unclear")
        changes.append(f"{col}「{row[col]}」→「{value}」")
        row[col] = value.strip()
        if col == "raw_name":
            row["test_code"] = ""  # 名稱改了就重新對應
        if col == "ref_raw":
            row["ref_low"] = row["ref_high"] = ""
    note = f"{dt.date.today()} 更正 {'、'.join(changes)}（{args.reason.strip()}）"
    pages = {f["page_no"] for f in read_csv(p.files, FILE_FIELDS) if f["report_id"] == row["report_id"]}
    report_dates = {r["report_id"]: r["report_date"] for r in read_csv(p.reports, REPORT_FIELDS)}
    # 沿用匯入時的檢查；待確認的資料允許缺值
    probe = {**row, "review_status": "unclear" if row["review_status"] == "unclear" else "", "review_note": note}
    issues = check_row(probe, Catalog(p.catalog), pages, report_dates.get(row["report_id"], ""))
    check_flags(probe, False, issues)
    bad = [m for level, m in issues if is_blocking(probe, level)]
    if bad:
        raise HealthError("更正後的資料有問題：" + "；".join(bad))
    for other in rows:
        if other is not row and same_item(probe, other, report_dates) and squash(probe["facility"]) == squash(other["facility"]):
            print(f"提醒：與 {other['result_id']} 是同日同項目，請確認是否重複。")
    row.update({k: v for k, v in probe.items() if k not in ("review_status", "review_note")})
    row["review_note"] = "；".join(x for x in (row["review_note"], note) if x)
    backup(p)
    write_csv(p.results, RESULT_FIELDS, rows)
    print(f"已更正 {args.result_id}：{'、'.join(changes)}")
    refresh(p)


def cmd_recompute(p, _args):
    """項目對照表更新後，重新計算標準名稱等欄位；原始內容不變。"""
    catalog = Catalog(p.catalog)
    rows = read_csv(p.results, RESULT_FIELDS)
    before = [dict(r) for r in rows]
    for r in rows:
        derive(r, catalog)
    changed = [(a, b) for a, b in zip(before, rows) if a != b]
    if changed:
        backup(p)
        write_csv(p.results, RESULT_FIELDS, rows)
    print(f"重新計算 {len(rows)} 項，更新 {len(changed)} 項。")
    for a, b in changed:
        print(f"  {b['result_id']} {b['raw_name']}：{a['test_code'] or '未對應'} → {b['test_code'] or '未對應'}")
    if changed:
        refresh(p)


def cmd_verify(p, _args):
    """確認原始檔沒被改動，以及三份 CSV 彼此對得上。"""
    reports, files, results = (read_csv(path, fields) for path, fields in p.tables())
    problems = []
    for rows, col in ((reports, "report_id"), (results, "result_id")):
        ids = [r[col] for r in rows]
        problems += [f"{col} 重複：{i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
    pages = {}
    from collections import Counter
    counts = Counter(x["report_id"] for x in results)
    for rep in reports:
        rid = rep["report_id"]
        review = p.done / rid / "review.md"
        match = re.search(r"共 (\d+) 項；重複略過 (\d+) 項、人工略過 (\d+) 項",
                          review.read_text(encoding="utf-8")) if review.is_file() else None
        if not match:
            problems.append(f"缺少有效核對表，無法核對筆數：{rid}")
        elif int(match[1]) - int(match[2]) - int(match[3]) != counts[rid]:
            problems.append(f"實際匯入筆數不符：{rid}")
    cat = Catalog(p.catalog)
    for row in results:
        probe = row.copy()
        derive(probe, cat)
        if row != probe:
            problems.append(f"衍生欄位不一致：{row['result_id']}")
        conflict = []
        check_flags(probe, False, conflict)
        if row["review_status"] == "confirmed" and any(level == "decide" for level, _ in conflict):
            problems.append(f"異常標記與結果不符：{row['result_id']}")
    indexed = set()
    for f in files:
        if f["page_no"] in pages.get(f["report_id"], set()):
            problems.append("原始檔頁次重複")
        indexed.add((p.root / f["archive_path"]).resolve())
        pages.setdefault(f["report_id"], set()).add(f["page_no"])
        path = p.root / f["archive_path"]
        if not path.is_file():
            problems.append(f"原始檔不見了：{f['archive_path']}")
        elif sha256(path) != f["sha256"]:
            problems.append(f"原始檔內容被改動：{f['archive_path']}")
    for path in p.archive.rglob("*"):
        if path.is_file() and path.name.casefold() not in IGNORED_NAMES and path.resolve() not in indexed:
            problems.append("歸檔有未列入索引的原始檔")
    known = {r["report_id"] for r in reports}
    problems += [f"報告沒有原始檔：{i}" for i in sorted(known - set(pages))]
    problems += [f"原始檔沒有對應報告：{i}" for i in sorted(set(pages) - known)]
    for r in results:
        if r["report_id"] not in known or r["source_page"].split("p")[0] not in pages.get(r["report_id"], ()):
            problems.append(f"檢驗結果追溯不到來源：{r['result_id']}")
    unclear = sum(r["review_status"] == "unclear" for r in results)
    unmapped = sorted({r["raw_name"] for r in results if not r["test_code"]})
    import rhythm
    problems += rhythm.problems(sys.modules[__name__], p)
    print(f"{len(reports)} 份報告、{len(files)} 個原始檔、{len(results)} 項結果；待確認 {unclear} 項")
    if unmapped:
        print("尚未對應標準名稱：" + "、".join(unmapped))
    for x in problems:
        print(f"  ✗ {x}")
    print("完整性檢查通過。" if not problems else f"發現 {len(problems)} 個問題。")
    return 1 if problems else 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Health Agent 本機工具")
    ap.add_argument("--root", default=Path(__file__).resolve().parent.parent, help="專案位置（測試用）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="列出 inbox 的報告並檢查重複").set_defaults(fn=cmd_scan)
    s = sub.add_parser("stage", help="為一份報告建立待核對資料")
    s.add_argument("item", nargs="+", help="檔名或資料夾；同一份報告有多個檔案時可一次列出")
    s.add_argument("--date", required=True, help="採檢日期 YYYY-MM-DD，看不出來用 unknown")
    s.add_argument("--report-date", default="", help="報告上印的報告日期，沒有就不填")
    s.add_argument("--facility", default="")
    s.set_defaults(fn=cmd_stage)
    s = sub.add_parser("view", help="產生放大或轉正的判讀副本")
    s.add_argument("report_id")
    s.add_argument("page", help="檔案序號，如 1；PDF 第 3 頁用 1p3")
    s.add_argument("--crop", help="左,上,右,下 百分比")
    s.add_argument("--rotate", type=float, default=0, help="順時針角度")
    s.add_argument("--scale", type=float, default=1)
    s.set_defaults(fn=cmd_view)
    s = sub.add_parser("check", help="檢查並產生核對表")
    s.add_argument("report_id")
    s.set_defaults(fn=cmd_check)
    s = sub.add_parser("commit", help="使用者確認後正式匯入")
    s.add_argument("report_id")
    s.add_argument("--user-confirmed", action="store_true")
    s.set_defaults(fn=cmd_commit)
    s = sub.add_parser("fix", help="更正已匯入的一筆資料")
    s.add_argument("result_id")
    s.add_argument("--set", action="append", required=True, metavar="欄位=值")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_fix)
    sub.add_parser("recompute", help="對照表更新後重新計算").set_defaults(fn=cmd_recompute)
    sub.add_parser("build", help="產生儀表板與分析報告").set_defaults(fn=cmd_build)
    sub.add_parser("verify", help="檢查原始檔與資料完整性").set_defaults(fn=cmd_verify)
    import care
    import query
    import rhythm
    import vault
    import metrics
    h = sys.modules[__name__]
    care.register(sub, h)
    query.register(sub, h)
    rhythm.register(sub, h)
    metrics.register(sub, h)
    import lights
    lights.register(sub, h)
    vault.register(sub, h)
    args = ap.parse_args(argv)
    p = Paths(args.root)
    try:
        if args.cmd in {"query", "verify", "notes-version", "check-backup", "alerts", "metrics-schema"}:
            return args.fn(p, args) or 0
        with vault.writer(h, p):
            missing = [q.name for q, _ in p.tables() if not q.is_file()]
            if missing and (len(missing) != 3 or p.done.exists() or
                            (p.archive.exists() and any(p.archive.iterdir()))):
                raise HealthError("正式資料表缺少 " + "、".join(missing) + "，請核對備份，未建立空白檔。")
            if args.cmd not in {"import-json", "sleep-lights"}:
                p.ensure()
            return args.fn(p, args) or 0
    except (HealthError, OSError, csv.Error, UnicodeError) as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
