"""睡眠、晚餐與用藥紀錄，以及描述性分析與觀察提醒。

只記使用者明確交代的內容；缺的欄位保持空白，不推算、不補值。
不診斷、不建議停藥或調整劑量；提醒只是「值得留意或可以問醫師的事」。
"""
import datetime as dt
import json
import re
import shutil
import statistics

SLEEP_FIELDS = [
    "id", "wake_date", "dinner_date", "dinner_time", "dinner_time_kind", "dinner", "dinner_src", "drink",
    "stress", "nap_min", "exercise_min", "bedtime", "first_wake", "resleep", "wake_time",
    "awake_min", "sleep_min", "habit_a", "habit_b", "status", "source", "note",
]
MED_FIELDS = ["id", "item", "kind", "record", "dose_text", "start", "until", "source", "status", "check_note"]

# 睡眠狀態：reported 有回報；estimated 回報含估算上下限；missing 沒回報；pending 尚待回報
SLEEP_STATUS = {"reported", "estimated", "missing", "pending"}
HAS_TIMES = {"reported", "estimated"}
DINNER_SRC = {"", "self", "photo", "mixed"}
TIME_KIND = {"", "eat", "report"}
MED_RECORD = {"prescription", "adjustment", "reported_use", "history", "doctor_relayed", "event"}
MED_SOURCE = {"self", "doctor_relayed", "photo_ocr", "label"}
MED_STATUS = {"confirmed", "pending_check"}
TIME_FIELDS = ("bedtime", "first_wake", "resleep", "wake_time")

RULES = dict(
    gap_days=3,          # 超過幾天沒有睡眠回報就提醒
    window_days=7,       # 觀察視窗（天）
    short_min=360,       # 視為偏短的睡眠（分鐘）
    short_count=3,       # 視窗內偏短達幾晚才提醒
    long_awake_min=120,  # 單晚夜醒達此分鐘數就列出
    awake60_count=4,     # 視窗內夜醒 60 分鐘以上達幾晚才提醒
    med_pending_days=3,  # 用藥紀錄待核對超過幾天就提醒
    group_min_n=5,       # 分組比較每組至少幾晚，不足標「資料不足」
    lab_persist=3,       # 同一檢驗項目連續幾次都偏高或偏低才提醒
    wake_gap_from=0,     # 想觀察的「入睡後多久第一次醒」區間起點（分鐘）
    wake_gap_to=0,       # 區間終點（分鐘）；0 表示不統計
)
PLAIN_NOTE = "這些是時間上的並列，不代表原因；晚數少，只供觀察與就醫討論。"


def load(h, path, fields):
    return h.read_csv(path, fields) if path.exists() else []


def valid_date(text, future_ok=False):
    try:
        day = dt.date.fromisoformat(text)
    except ValueError:
        return False
    return day.isoformat() == text and (future_ok or day <= dt.date.today())


def mins(text):
    hh, mm = text.split(":")
    return int(hh) * 60 + int(mm)


def span(a, b):
    """從時間 a 走到時間 b 經過幾分鐘（可跨午夜）。"""
    return (mins(b) - mins(a)) % 1440


def hm(total):
    return f"{total // 60}:{total % 60:02d}"


def in_wake_band(gap, rule):
    return bool(rule["wake_gap_to"]) and rule["wake_gap_from"] <= gap <= rule["wake_gap_to"]


def band_text(rule):
    return f"{hm(rule['wake_gap_from'])}–{hm(rule['wake_gap_to'])}"


def rules(p):
    path = p.root / "config" / "alert_rules.json"
    merged = dict(RULES)
    if path.is_file():
        merged_in = json.loads(path.read_text(encoding="utf-8"))
        unknown = set(merged_in) - set(RULES)
        if unknown or not all(isinstance(v, int) and v >= 0 for v in merged_in.values()):
            raise ValueError("config/alert_rules.json 有不認得的項目或數值不是整數：" + "、".join(sorted(unknown)))
        merged.update(merged_in)
    return merged


def local_settings(p):
    """使用者自己的設定（不進 Git）：habits 習慣名稱、med_keywords 各主題的用藥關鍵字、
    med_reminders 用藥紀錄出現關鍵字時要列的提問、sleep_clues 各主題顯示的睡眠線索。"""
    path = p.root / "config" / "local.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


# ---------------------------------------------------------------- 檢查

def check_sleep(r):
    bad = []
    status = r["status"]
    if status not in SLEEP_STATUS:
        bad.append("狀態不明")
    if not valid_date(r["wake_date"], status == "pending"):
        bad.append("起床日期無效")
    elif not (valid_date(r["dinner_date"]) and
              dt.date.fromisoformat(r["dinner_date"]) == dt.date.fromisoformat(r["wake_date"]) - dt.timedelta(days=1)):
        bad.append("晚餐日期必須是起床日期的前一天")
    for f in TIME_FIELDS + ("dinner_time",):
        if r[f] and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", r[f]):
            bad.append(f"{f} 需為 HH:MM")
    for f in ("awake_min", "sleep_min"):
        if r[f] and not r[f].isdigit():
            bad.append(f"{f} 需為整數分鐘")
    if r["stress"] not in ("", "1", "2", "3", "4", "5"):
        bad.append("壓力需為 1–5")
    for f in ("nap_min", "exercise_min"):
        if r[f] and not re.fullmatch(r"≤?\d+|\d+-\d+", r[f]):
            bad.append(f"{f} 格式不符（例：0、30、30-60、≤30）")
    if r["dinner_src"] not in DINNER_SRC or r["dinner_time_kind"] not in TIME_KIND:
        bad.append("晚餐來源或時間類型不明")
    for f in ("habit_a", "habit_b"):
        if r[f] not in ("", "yes"):
            bad.append(f"{f} 只能是 yes 或留空（留空代表沒有明確回報，不代表沒吃）")
    if status in ("missing", "pending") and any(r[f] for f in (*TIME_FIELDS, "awake_min", "sleep_min")):
        bad.append("沒回報或待回報的夜晚不可填入時間或時數")
    if status in HAS_TIMES and not r["bedtime"] and not r["wake_time"]:
        bad.append("有回報的夜晚至少要有入睡或起床時間")
    if not bad and status in HAS_TIMES and all(r[f] for f in ("bedtime", "first_wake", "wake_time")):
        a, b, c = (span(r["bedtime"], r[f]) for f in ("bedtime", "first_wake", "wake_time"))
        if r["resleep"]:
            b2 = span(r["bedtime"], r["resleep"])
            if not (b <= b2 <= c):
                bad.append("夜醒與再睡時間順序不合理")
        elif not b <= c:
            bad.append("夜醒時間晚於起床時間")
        if status == "reported" and r["awake_min"] and r["sleep_min"]:
            expect = c - int(r["awake_min"])
            if abs(expect - int(r["sleep_min"])) > 15:
                bad.append(f"睡眠時數與時間不符（依時間約 {hm(expect)}）")
    return bad


def check_med(r):
    bad = []
    if not r["item"]:
        bad.append("缺少品名或主題")
    if r["record"] not in MED_RECORD:
        bad.append("紀錄類型不明")
    if r["source"] not in MED_SOURCE:
        bad.append("來源不明")
    if r["status"] not in MED_STATUS:
        bad.append("核對狀態不明")
    for f in ("start", "until"):
        if r[f] and not valid_date(r[f]):
            bad.append(f"{f} 日期無效")
    if r["start"] and r["until"] and r["until"] < r["start"]:
        bad.append("結束日期早於開始日期")
    return bad


def problems(h, p):
    import care
    import metrics
    out = []
    sleep = load(h, p.sleep, SLEEP_FIELDS)
    meds = load(h, p.meds, MED_FIELDS)
    for rows, key, label in ((sleep, "wake_date", "起床日期"), (meds, "id", "編號")):
        seen = [r[key] for r in rows]
        out += [f"睡眠／用藥 {label}重複：{v}" for v in sorted({v for v in seen if seen.count(v) > 1})]
    out += [f"睡眠 {r['wake_date']}：{m}" for r in sleep for m in check_sleep(r)]
    out += [f"用藥 {r['id']}：{m}" for r in meds for m in check_med(r)]
    try:
        metrics.sleep_view(h, sleep, care.history(h, p))
    except h.HealthError as exc:
        out.append(str(exc))
    return out


# ---------------------------------------------------------------- 寫入

def next_id(rows, letter):
    nums = [int(r["id"][1:]) for r in rows if re.fullmatch(letter + r"\d{4}", r["id"])]
    return f"{letter}{max(nums, default=0) + 1:04d}"


def derive(r):
    """睡眠時數只由時間與夜醒分鐘算出；缺資料就留空。"""
    if r["status"] in HAS_TIMES and not r["sleep_min"] and r["bedtime"] and r["wake_time"] and r["awake_min"]:
        total = span(r["bedtime"], r["wake_time"]) - int(r["awake_min"])
        if total > 0:
            r["sleep_min"] = str(total)
    return r


def merge_sleep(rows, incoming):
    """依起床日期去重：相同略過；原本沒回報或待回報的才補上；已有不同內容的列為衝突，不覆蓋。"""
    result = dict(new=[], updated=[], duplicate=[], conflict=[], pending=[])
    by_date = {r["wake_date"]: r for r in rows}
    for src in sorted(incoming, key=lambda r: r["wake_date"]):
        r = derive({**dict.fromkeys(SLEEP_FIELDS, ""), **src})
        old = by_date.get(r["wake_date"])
        if old is None:
            r["id"] = next_id(rows, "S")
            rows.append(r)
            by_date[r["wake_date"]] = r
            result["new"].append(r["wake_date"])
        elif all(old[k] == r[k] for k in SLEEP_FIELDS if k != "id"):
            result["duplicate"].append(r["wake_date"])
        elif old["status"] in ("missing", "pending") and r["status"] not in ("missing", "pending"):
            r["id"] = old["id"]
            old.update(r)
            result["updated"].append(r["wake_date"])
        else:
            result["conflict"].append(r["wake_date"])
        if r["status"] in ("missing", "pending"):
            result["pending"].append(r["wake_date"])
    return result


def merge_meds(rows, incoming):
    result = dict(new=[], duplicate=[], conflict=[], pending=[])
    for src in incoming:
        r = {**dict.fromkeys(MED_FIELDS, ""), **src}
        key = (r["item"], r["record"], r["start"], r["source"])
        old = next((x for x in rows if (x["item"], x["record"], x["start"], x["source"]) == key), None)
        if old is None:
            r["id"] = next_id(rows, "M")
            rows.append(r)
            result["new"].append(r["item"])
        elif all(old[k] == r[k] for k in MED_FIELDS if k != "id"):
            result["duplicate"].append(r["item"])
        else:
            result["conflict"].append(r["item"])
        if r["status"] == "pending_check":
            result["pending"].append(r["item"])
    return result


def merge_events(h, care, p, rows, incoming):
    result = dict(new=[], duplicate=[])
    reports = {r["report_id"] for r in h.read_csv(p.reports, h.REPORT_FIELDS)}
    for src in incoming:
        r = {**dict.fromkeys(care.FIELDS, ""), **src}
        if r["kind"] not in care.KINDS or not r["title"] or not valid_date(r["date"]):
            raise h.HealthError(f"個人事件內容無效：{r['title'] or r['date']}")
        if r["report_id"] and r["report_id"] not in reports:
            raise h.HealthError("個人事件的來源報告編號不存在。")
        if any((x["kind"], x["date"], x["title"]) == (r["kind"], r["date"], r["title"]) for x in rows):
            result["duplicate"].append(r["title"])
            continue
        r["id"] = f"E{len(rows) + 1:04d}"
        rows.append(r)
        result["new"].append(r["title"])
    return result


def validate_all(h, sleep, meds, events=None):
    import metrics
    errors = [f"睡眠 {r['wake_date']}：{m}" for r in sleep for m in check_sleep(r)]
    errors += [f"用藥 {r['item']}：{m}" for r in meds for m in check_med(r)]
    if errors:
        raise h.HealthError("內容有問題，未寫入：\n  " + "\n  ".join(errors))
    if events is not None:
        metrics.sleep_view(h, sleep, events)


def summary_line(label, res):
    parts = [f"{k} {len(v)}" for k, v in zip(("新增", "更新", "去重", "衝突待核對"),
             (res.get("new", []), res.get("updated", []), res.get("duplicate", []), res.get("conflict", [])))]
    return f"{label}：" + "、".join(parts)


def cmd_import(h, p, args):
    import care
    folder = p.staging / args.folder
    if not folder.is_dir() or folder.parent != p.staging:
        raise h.HealthError("請指定 data/staging 底下的資料夾名稱。")
    inc_sleep = load(h, folder / "sleep.csv", SLEEP_FIELDS) if (folder / "sleep.csv").exists() else []
    inc_meds = load(h, folder / "medication.csv", MED_FIELDS) if (folder / "medication.csv").exists() else []
    inc_events = load(h, folder / "events.csv", care.FIELDS) if (folder / "events.csv").exists() else []
    sleep, meds, events = load(h, p.sleep, SLEEP_FIELDS), load(h, p.meds, MED_FIELDS), care.history(h, p)
    r_sleep, r_meds = merge_sleep(sleep, inc_sleep), merge_meds(meds, inc_meds)
    r_events = merge_events(h, care, p, events, inc_events)
    validate_all(h, sleep, meds, events)
    print(summary_line("睡眠", r_sleep))
    print(summary_line("用藥", {**r_meds, "updated": []}))
    print(f"個人事件：新增 {len(r_events['new'])}、去重 {len(r_events['duplicate'])}")
    print(f"待核對：睡眠沒回報或待回報 {len(r_sleep['pending'])} 晚、用藥待核對 {len(r_meds['pending'])} 項")
    for label, res in (("睡眠", r_sleep), ("用藥", r_meds)):
        if res["conflict"]:
            print(f"  ! {label}與既有內容不同，未覆蓋：{'、'.join(res['conflict'])}")
    if not args.user_confirmed:
        print("以上是預覽，尚未寫入。請看過核對表確認無誤後，加 --user-confirmed 執行。")
        return 0
    if (p.done / args.folder).exists():
        raise h.HealthError("同名的已完成資料夾已存在，請改名後再匯入。")
    h.backup(p)
    h.write_csv(p.sleep, SLEEP_FIELDS, sleep)
    h.write_csv(p.meds, MED_FIELDS, meds)
    if r_events["new"]:
        h.write_csv(p.data / "events.csv", care.FIELDS, events)
    shutil.move(str(folder), str(p.done / args.folder))
    print("已匯入，原核對資料移到 staging/_done。")
    h.refresh(p)
    return 0


def sleep_row(args):
    r = dict.fromkeys(SLEEP_FIELDS, "")
    wake = args.wake_date
    if valid_date(wake, True):
        r["dinner_date"] = (dt.date.fromisoformat(wake) - dt.timedelta(days=1)).isoformat()
    r.update(wake_date=wake, dinner_time=args.dinner_time, dinner_time_kind=args.dinner_time_kind,
             dinner=args.dinner, dinner_src=args.dinner_src, drink=args.drink, stress=args.stress,
             nap_min=args.nap, exercise_min=args.exercise, bedtime=args.bedtime, first_wake=args.first_wake,
             resleep=args.resleep, wake_time=args.wake_time, awake_min=args.awake_min,
             sleep_min=args.sleep_min, habit_a="yes" if args.habit_a else "", habit_b="yes" if args.habit_b else "",
             status=args.status, source=args.source, note=args.note)
    return r


def cmd_sleep_add(h, p, args):
    import care
    rows = load(h, p.sleep, SLEEP_FIELDS)
    res = merge_sleep(rows, [sleep_row(args)])
    validate_all(h, rows, [], care.history(h, p))
    if res["conflict"]:
        raise h.HealthError("這一晚已有回報且內容不同；要更正請用 sleep-fix 並寫明原因。")
    if res["duplicate"]:
        print("這一晚已有相同紀錄，未變動。")
        return 0
    h.backup(p)
    h.write_csv(p.sleep, SLEEP_FIELDS, rows)
    print(f"已記錄 {args.wake_date} 的睡眠（{'更新' if res['updated'] else '新增'}）。")
    h.refresh(p)
    return 0


def cmd_sleep_fix(h, p, args):
    import care
    rows = load(h, p.sleep, SLEEP_FIELDS)
    row = next((r for r in rows if r["wake_date"] == args.wake_date), None)
    if not row:
        raise h.HealthError("查無這個起床日期的紀錄。")
    for item in args.set:
        key, _, value = item.partition("=")
        if key not in SLEEP_FIELDS or key in ("id", "wake_date"):
            raise h.HealthError(f"不能更正欄位：{key}")
        row[key] = value.strip()
    row["note"] = (row["note"] + "；" if row["note"] else "") + f"[更正 {dt.date.today().isoformat()}：{args.reason}]"
    validate_all(h, rows, [], care.history(h, p))
    h.backup(p)
    h.write_csv(p.sleep, SLEEP_FIELDS, rows)
    print(f"已更正 {args.wake_date}。")
    h.refresh(p)
    return 0


def cmd_med_add(h, p, args):
    rows = load(h, p.meds, MED_FIELDS)
    new = dict(item=args.item.strip(), kind=args.kind, record=args.record, dose_text=args.dose,
               start=args.start, until=args.until, source=args.source, status=args.status,
               check_note=args.note)
    res = merge_meds(rows, [new])
    validate_all(h, [], rows)
    if res["conflict"]:
        raise h.HealthError("已有同品名、類型、開始日與來源的紀錄但內容不同，請先核對。")
    if res["duplicate"]:
        print("已有相同紀錄，未變動。")
        return 0
    h.backup(p)
    h.write_csv(p.meds, MED_FIELDS, rows)
    print(f"已記錄用藥紀錄：{args.item}。")
    h.refresh(p)
    return 0


def med_reminders(meds, reminders):
    """用藥紀錄含使用者指定的關鍵字時，列出使用者自己寫的那句提問。"""
    text = " ".join(m["item"].lower() for m in meds)
    return [ask for word, ask in (reminders or {}).items() if word.lower() in text]


def cmd_rename_columns(h, p, args):
    """舊版睡眠表的欄名改成現行名稱；只改標題列，資料一個位元組都不動。可重複執行。"""
    pairs = dict(x.split("=", 1) for x in args.map if "=" in x)
    if len(pairs) != len(args.map) or not all(v in SLEEP_FIELDS and k not in SLEEP_FIELDS for k, v in pairs.items()):
        raise h.HealthError("請用 --map 舊欄名=現行欄名，例如 --map old=habit_a。")
    if not p.sleep.is_file():
        print("沒有睡眠資料，不需要轉換。")
        return 0
    raw = p.sleep.read_bytes()
    head, sep, body = raw.partition(b"\n")
    names = head.decode("utf-8-sig").rstrip("\r").split(",")
    if not any(n in pairs for n in names):
        print("欄名已是現行版本，沒有變更。")
        return 0
    new = [pairs.get(n, n) for n in names]
    if len(set(new)) != len(new):
        raise h.HealthError("轉換後欄名重複，未變更。")
    backup = p.backups / f"sleep-before-rename-{dt.datetime.now():%Y%m%d-%H%M%S-%f}.csv"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(raw)
    bom = b"\xef\xbb\xbf" if head.startswith(b"\xef\xbb\xbf") else b""
    end = b"\r" if head.endswith(b"\r") else b""
    p.sleep.write_bytes(bom + ",".join(new).encode("utf-8") + end + sep + body)
    print(f"已轉換欄名。原檔備份在 {backup}")
    return 0


def cmd_alerts(h, p, _args):
    text = render(h, p)
    print(text or "尚無睡眠或用藥紀錄。")
    return 0


def register(sub, h):
    s = sub.add_parser("sleep-import", help="把核對過的睡眠、用藥與事件資料夾匯入（預設只預覽）")
    s.add_argument("folder", help="data/staging 底下的資料夾名稱")
    s.add_argument("--user-confirmed", action="store_true")
    s.set_defaults(fn=lambda p, a: cmd_import(h, p, a))
    s = sub.add_parser("sleep-add", help="記錄一晚睡眠；欄位沒提供就留空")
    s.add_argument("wake_date", help="起床日期 YYYY-MM-DD（晚餐日是前一天）")
    for flag, dest in (("--dinner", "dinner"), ("--drink", "drink"), ("--dinner-time", "dinner_time"),
                       ("--stress", "stress"), ("--nap", "nap"), ("--exercise", "exercise"),
                       ("--bedtime", "bedtime"), ("--first-wake", "first_wake"), ("--resleep", "resleep"),
                       ("--wake-time", "wake_time"), ("--awake-min", "awake_min"), ("--sleep-min", "sleep_min"),
                       ("--note", "note")):
        s.add_argument(flag, dest=dest, default="")
    s.add_argument("--dinner-time-kind", default="", choices=sorted(TIME_KIND))
    s.add_argument("--dinner-src", default="self", choices=sorted(DINNER_SRC - {""}))
    s.add_argument("--habit-a", action="store_true", help="這晚明確回報有做習慣 A（名稱可在 config/local.json 設定）")
    s.add_argument("--habit-b", action="store_true", help="這晚明確回報有做習慣 B")
    s.add_argument("--status", default="reported", choices=sorted(SLEEP_STATUS))
    s.add_argument("--source", default="chat")
    s.set_defaults(fn=lambda p, a: cmd_sleep_add(h, p, a))
    s = sub.add_parser("sleep-fix", help="更正一晚睡眠（需寫明原因）")
    s.add_argument("wake_date")
    s.add_argument("--set", action="append", required=True, metavar="欄位=值")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=lambda p, a: cmd_sleep_fix(h, p, a))
    s = sub.add_parser("med-add", help="新增用藥或就診交代紀錄；不會改動既有藥品狀態")
    s.add_argument("item")
    s.add_argument("--kind", default="")
    s.add_argument("--record", required=True, choices=sorted(MED_RECORD))
    s.add_argument("--dose", default="", help="使用者或單據上的原文用法，不換算")
    s.add_argument("--start", default="")
    s.add_argument("--until", default="")
    s.add_argument("--source", required=True, choices=sorted(MED_SOURCE))
    s.add_argument("--status", default="pending_check", choices=sorted(MED_STATUS))
    s.add_argument("--note", default="")
    s.set_defaults(fn=lambda p, a: cmd_med_add(h, p, a))
    s = sub.add_parser("sleep-rename-columns", help="舊版睡眠表欄名轉成現行名稱（只改標題列）")
    s.add_argument("--map", action="append", required=True, metavar="舊欄名=現行欄名")
    s.set_defaults(fn=lambda p, a: cmd_rename_columns(h, p, a))
    sub.add_parser("alerts", help="顯示睡眠與用藥的描述性分析與觀察提醒").set_defaults(
        fn=lambda p, a: cmd_alerts(h, p, a))


# ---------------------------------------------------------------- 分析

def med(vals):
    return statistics.median(vals) if vals else None


def fmt_hm(v):
    return "—" if v is None else hm(round(v))


def fmt_min(v):
    return "—" if v is None else f"{round(v)} 分"


def nights(rows):
    out = []
    for r in rows:
        if r["status"] not in HAS_TIMES:
            continue
        gap = span(r["bedtime"], r["first_wake"]) if r["bedtime"] and r["first_wake"] else None
        out.append(dict(r, _sleep=int(r["sleep_min"]) if r["sleep_min"] else None,
                        _awake=int(r["awake_min"]) if r["awake_min"] else None, _gap=gap))
    return sorted(out, key=lambda r: r["wake_date"])


def yes_no(text):
    return None if text == "" else text != "0"


GROUPS = [
    ("壓力", lambda r: None if not r["stress"] else int(r["stress"]) >= 4, "壓力 4 以上", "壓力 3 以下"),
    ("午睡", lambda r: yes_no(r["nap_min"]), "有午睡", "沒午睡"),
    ("運動", lambda r: yes_no(r["exercise_min"]), "有運動", "沒運動"),
    ("入睡時間", lambda r: None if not r["bedtime"] else mins(r["bedtime"]) < 360, "00:00 之後入睡", "00:00 前入睡"),
]


def habit_groups(names):
    return [(names[key], lambda r, key=key: r[key] == "yes", "有明確回報", "沒有明確回報（不代表沒有）")
            for key in ("habit_a", "habit_b") if names.get(key)]


def group_table(ns, floor, habits=None):
    lines = ["| 比較 | 分組 | 晚數 | 睡眠時數中位數 | 夜醒中位數 |", "|---|---|---|---|---|"]
    for label, fn, yes, no in GROUPS + habit_groups(habits or {}):
        for name, want in ((yes, True), (no, False)):
            sel = [r for r in ns if fn(r) is want]
            tag = "（資料不足）" if len(sel) < floor else ""
            lines.append(f"| {label} | {name} | {len(sel)}{tag} | "
                         f"{fmt_hm(med([r['_sleep'] for r in sel if r['_sleep'] is not None]))} | "
                         f"{fmt_min(med([r['_awake'] for r in sel if r['_awake'] is not None]))} |")
    return lines


def alerts(rows, meds, events, today, rule):
    notes, asks = [], []
    ns = nights(rows)
    cutoff = (today - dt.timedelta(days=rule["window_days"])).isoformat()
    recent = [r for r in ns if r["wake_date"] > cutoff]
    if ns:
        latest = dt.date.fromisoformat(ns[-1]["wake_date"])
        if (today - latest).days > rule["gap_days"]:
            notes.append(f"已 {(today - latest).days} 天沒有睡眠回報（最近一筆 {latest}）。")
    for r in rows:
        if r["status"] == "pending" and r["wake_date"] <= (today + dt.timedelta(days=1)).isoformat():
            notes.append(f"{r['wake_date']} 早晨的睡眠尚待回報，不會用前一晚的數字代替。")
    gaps = [r["wake_date"] for r in rows if r["status"] == "missing" and r["wake_date"] > cutoff]
    if gaps:
        notes.append(f"最近 {rule['window_days']} 天有 {len(gaps)} 晚沒有回報：{'、'.join(gaps)}。")
    short = [r for r in recent if r["_sleep"] is not None and r["_sleep"] < rule["short_min"]]
    if len(short) >= rule["short_count"]:
        notes.append(f"最近 {rule['window_days']} 天有 {len(short)} 晚睡眠少於 {hm(rule['short_min'])}：" +
                     "、".join(r["wake_date"] for r in short) + "。")
    long_awake = [r for r in recent if r["_awake"] is not None and r["_awake"] >= 60]
    if len(long_awake) >= rule["awake60_count"]:
        notes.append(f"最近 {rule['window_days']} 天有 {len(long_awake)} 晚夜醒達 60 分鐘以上。")
    biggest = [r for r in recent if r["_awake"] is not None and r["_awake"] >= rule["long_awake_min"]]
    if biggest:
        notes.append("單晚夜醒達 %d 分鐘以上：%s。" % (rule["long_awake_min"],
                     "、".join(f"{r['wake_date']}（約 {r['_awake']} 分）" for r in biggest)))
    due = (today - dt.timedelta(days=rule["med_pending_days"])).isoformat()
    waiting = [m for m in meds if m["status"] == "pending_check" and m["record"] in ("prescription", "adjustment")
               and (not m["start"] or m["start"] <= due)]
    if waiting:
        names = "、".join(m["item"] for m in waiting[:6]) + ("…" if len(waiting) > 6 else "")
        notes.append(f"有 {len(waiting)} 項處方或調整紀錄還沒對照藥袋／原單：{names}。")
    # 可以問醫師的事：只在資料支持「有這件事」時才列
    if ns:
        wake_often = sum(1 for r in ns if r["_awake"] is not None and r["_awake"] >= 60)
        band = [r for r in ns if r["_gap"] is not None and in_wake_band(r["_gap"], rule)]
        gap_n = len([r for r in ns if r["_gap"] is not None])
        if wake_often * 2 >= len(ns) or (rule["wake_gap_to"] and gap_n and len(band) * 2 >= gap_n):
            asks.append("想請醫師看看記錄的夜醒情況，是否需要進一步評估？")
    limits = [e["title"] for e in events if any(w in e["title"] for w in ("未核對", "未確認"))]
    return notes, asks, limits


def parts(h, p, today=None):
    """分析結果；Markdown 報告與儀表板共用同一份。沒有任何紀錄時回傳 None。"""
    import care
    import linkage
    import metrics
    rows, meds = load(h, p.sleep, SLEEP_FIELDS), load(h, p.meds, MED_FIELDS)
    events = care.history(h, p)
    rows = metrics.sleep_view(h, rows, events)
    if not rows and not meds:
        return None
    today = today or dt.date.today()
    try:
        rule = rules(p)
        local = local_settings(p)
    except ValueError as e:
        raise h.HealthError(str(e)) from e
    notes, asks, limits = alerts(rows, meds, events, today, rule)
    asks += med_reminders(meds, local.get("med_reminders"))
    series = linkage.lab_series(h, p) if p.reports.exists() and p.results.exists() else {}
    notes = notes + linkage.persistent(series, rule)
    ns = nights(rows)
    count = {s: sum(r["status"] == s for r in rows) for s in sorted(SLEEP_STATUS)}
    summary = [f"共 {len(rows)} 晚：有回報 {count['reported']}、含估算 {count['estimated']}、"
               f"沒回報 {count['missing']}、待回報 {count['pending']}。沒回報的夜晚保持空白，不補值。"]
    groups = []
    if ns:
        gaps = [r["_gap"] for r in ns if r["_gap"] is not None]
        sleeps = [r["_sleep"] for r in ns if r["_sleep"] is not None]
        awakes = [r["_awake"] for r in ns if r["_awake"] is not None]
        band = [g for g in gaps if in_wake_band(g, rule)]
        summary += [
            f"有回報 {len(ns)} 晚（{ns[0]['wake_date']} 至 {ns[-1]['wake_date']} 起床）",
            f"睡眠時數：中位數 {fmt_hm(med(sleeps))}，範圍 {fmt_hm(min(sleeps) if sleeps else None)} "
            f"至 {fmt_hm(max(sleeps) if sleeps else None)}（依回報推算）",
            f"夜醒：中位數 {fmt_min(med(awakes))}，達 60 分鐘以上 {sum(a >= 60 for a in awakes)} 晚，"
            f"最長 {fmt_min(max(awakes) if awakes else None)}",
            f"入睡後多久第一次醒：中位數 {fmt_hm(med(gaps))}" +
            (f"，落在 {band_text(rule)} 內 {len(band)}／{len(gaps)} 晚" if rule["wake_gap_to"] else "")]
        groups = group_table(ns, rule["group_min_n"], local.get("habits"))
    return dict(today=today, rows=rows, meds=meds, rule=rule, notes=notes, asks=asks, limits=limits,
                summary=summary, groups=groups, topics=linkage.build(series, rows, meds, local.get("med_keywords"), local.get("sleep_clues"), rule),
                wins=linkage.windows(series, rows, meds))


def timeline_rows(d):
    """只列已記錄的事實。晚餐用當天日期，睡眠按起床日，處方不視為已服用。"""
    if not d:
        return
    for r in d["rows"]:
        status = {"reported": "已回報", "estimated": "含估算", "missing": "未回報", "pending": "待回報"}
        details = [status[r["status"]]]
        if r["sleep_min"]:
            minutes = int(r["sleep_min"])
            details.append(f"睡眠 {minutes // 60} 小時 {minutes % 60} 分")
        if r["awake_min"]:
            details.append(f"夜醒 {r['awake_min']} 分鐘")
        yield r["wake_date"], "", "睡眠", " · ".join(details), r["id"]
        if r["dinner"]:
            yield r["dinner_date"], "", "生活紀錄", "晚餐 · " + r["dinner"], r["id"]
    records = {"prescription": "處方", "adjustment": "調整紀錄", "reported_use": "自述使用",
               "history": "過往紀錄", "doctor_relayed": "醫師交代", "event": "事件"}
    for m in d["meds"]:
        label = "待核對 · " if m["status"] == "pending_check" else ""
        yield m["start"], m["until"], "用藥", label + records[m["record"]] + " · " + m["item"], m["id"]


def render_parts(d):
    import linkage
    if not d:
        return ""
    out = ["# 睡眠與用藥觀察", "",
           f"產生日期 {d['today']}。以下是描述與整理，不是診斷，也不是用藥建議。{PLAIN_NOTE}", "",
           "## 一、記錄完整度與睡眠概況", ""]
    out += [f"- {d['summary'][0]}", "", f"### 觀察重點（{len(d['notes'])} 項提醒）", ""]
    out += [f"- {x}" for x in d["notes"][:3]] or ["- 目前沒有符合提醒條件的項目。"]
    if len(d["notes"]) > 3:
        out.append("- 其餘提醒見下方第三節。")
    if len(d["summary"]) > 1:
        out += ["", "### 睡眠詳情", ""] + [f"- {x}" for x in d["summary"][1:]]
    out.append("")

    if d["groups"]:
        out += ["## 二、分組並列", "", PLAIN_NOTE, ""] + d["groups"] + [""]
    out += ["## 三、觀察提醒", ""]
    out += [f"- {x}" for x in d["notes"]] or ["- 目前沒有符合提醒條件的項目。"]
    out += ["", "## 四、可以問醫師或藥師的事", ""]
    asks = d["asks"] + [t["ask"] for t in d["topics"] if t["ask"] and t["ask"] not in d["asks"]]
    out += [f"- {x}" for x in asks] or ["- 目前資料不足，沒有特別要整理的問題。"]
    out += ["", "這些只是把資料整理成可討論的問題；是否有問題、要不要處理，由醫師判斷。"
            "若出現明顯胸悶、嚴重心悸、白天嚴重嗜睡影響開車或工作等急性不適，請儘快就醫。", ""]
    out += ["## 五、資料限制", ""] + ([f"- {x}" for x in d["limits"]] or ["- 目前沒有額外標註。"]) + [""]
    out += linkage.md(d["topics"], d["wins"])
    pending = [m for m in d["meds"] if m["status"] == "pending_check"]
    if pending:
        out += ["## 七、用藥與就診交代（待核對）", "",
                "| 品名／主題 | 類型 | 原文用法 | 來源 | 核對事項 |", "|---|---|---|---|---|"]
        out += [f"| {m['item']} | {m['record']} | {m['dose_text'] or '—'} | {m['source']} | {m['check_note'] or '—'} |"
                for m in pending]
        out += ["", "待核對代表尚未用藥袋或原單確認，不能當作已確定的處方。", ""]
    r = d["rule"]
    out += ["## 提醒設定", "",
            f"偏短睡眠 {hm(r['short_min'])}；觀察視窗 {r['window_days']} 天；偏短達 {r['short_count']} 晚提醒；"
            f"夜醒 60 分以上達 {r['awake60_count']} 晚提醒；單晚夜醒 {r['long_awake_min']} 分以上列出；"
            f"超過 {r['gap_days']} 天沒回報提醒；檢驗連續 {r['lab_persist']} 次同方向提醒。"
            "要調整可建立 `config/alert_rules.json`。", ""]
    return "\n".join(out)


def render(h, p, today=None):
    return render_parts(parts(h, p, today))


def observation_html(d):
    import linkage
    if not d:
        return ""
    d = {**d, "asks": d["asks"] + [t["ask"] for t in d["topics"] if t["ask"] and t["ask"] not in d["asks"]]}
    return linkage.html(d, d["topics"], d["wins"])
