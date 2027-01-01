"""由正式 CSV 產生離線儀表板與 Markdown 分析摘要。只讀 data/，只寫 output/。

由 health.py 呼叫；參數 h 是 health 模組，共用同一套讀檔與判讀規則。
"""
import calendar
import datetime as dt
import json
import re
import care
import vault
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

TEMPLATE = Path(__file__).with_name("dashboard.html")
STATUS = {"H": "偏高", "L": "偏低", "A": "異常", "N": "參考區間內", "": "無法判斷"}
ABNORMAL = {"H", "L", "A"}
KINDS = {"lab": "抽血與健檢", "inbody": "InBody"}  # 數據分開呈現；白話重點與建議合併
# 儀表板的身體分區：(名稱, 白話說明, 對照表分類, 個別項目代碼)；個別項目優先，都對不到的放「其他檢查」
TOPICS = (
    ("血糖", "身體處理糖分的狀況", {"血糖"}, set()),
    ("甲狀腺", "調節身體運作快慢的腺體", {"甲狀腺"}, set()),
    ("肝臟與腹部", "肝、膽的抽血結果與腹部超音波", {"肝膽功能"}, {"ABD_US", "AFP"}),
    ("體重與脂肪", "體重、脂肪和肌肉的比例", {"身體量測"}, set()),
    ("眼睛、聽力與睡眠", "視力、眼壓、聽力與睡眠", set(), {"VA_OD", "VA_OS", "COLORV", "IOP_OD", "IOP_OS", "HEARING", "SLEEP"}),
    ("心臟與血壓", "血壓、心電圖與心臟病風險", set(), {"SBP", "DBP", "PULSE", "EKG", "PE_CV", "CHD_RISK"}),
    ("血脂肪", "血液裡的膽固醇與油脂", {"血脂"}, set()),
    ("腎臟、尿酸與尿液", "腎臟過濾廢物的狀況", {"腎功能", "尿液檢查"}, set()),
    ("血液", "紅血球、白血球和血小板", {"血液常規", "白血球分類"}, set()),
)
OTHER_TOPIC = ("其他檢查", "骨骼、X 光與其他項目")
FOLLOW = ("回診", "追蹤", "門診")
HOME_LIMIT = 3  # 首頁「現在要做的事」最多幾件
STABLE = 3  # 連續幾次在參考範圍內才稱為「持續在範圍內」


def status_of(h, row):
    """報告與程式任一方認為異常就列為異常；方向以報告標記優先。"""
    reported, computed = h.flag_kind(row["flag_reported"]), row["flag_computed"]
    if reported in ("H", "L"):
        return reported
    if computed in ABNORMAL:
        return computed
    return reported or computed


def basis(h, row):
    """可比較的條件；任何一項不同就不能直接比較。"""
    ref = h.row_ref(row)
    if ref:
        low, low_inc, high, high_inc = ref
        ref_key = (Decimal(low) if low else None, low_inc, Decimal(high) if high else None, high_inc)
    else:
        ref_key = h.squash(row["ref_raw"])
    specimen = h.squash(row["specimen"])
    return {"檢體": specimen, "單位": row["unit"], "檢驗方法": h.squash(row["method"]), "參考區間": ref_key}


def comparison_limit(prev, cur):
    """儀表板、就診摘要與睡眠對照共用的比較限制。"""
    different = [k for k in cur["basis"] if cur["basis"][k] != prev["basis"][k]]
    if different:
        return "、".join(different) + "不同，不直接比較"
    if cur["op"] or prev["op"]:
        return "含 < 或 >，不計算差值"
    if (cur["num"] is None) != (prev["num"] is None):
        return "結果格式不同，不直接比較"
    return ""


def compare(prev, cur):
    """與前一次比較。不可比較時說明原因，不給差值。"""
    out = {"prev_" + k: prev[k] for k in ("date", "date_kind", "facility", "report", "id", "value", "unit")}
    out.update(diff="", pct="", reason=comparison_limit(prev, cur), caution="", linked=False, comparable=False)
    if out["reason"]:
        return out
    out["comparable"] = bool(cur["status"] and prev["status"])
    if cur["num"] is None:
        out["reason"] = "結果相同" if cur["value"] == prev["value"] else "非數值結果，請直接看內容"
        return out
    # 精確數字可比較，但不一定有足夠的參考資訊判斷狀態。
    out["linked"] = True
    if not out["comparable"]:
        out["reason"] = "可比較數值，判讀依據不足，無法比較是否在範圍內"
    a, b = Decimal(prev["num"]), Decimal(cur["num"])
    diff = b - a
    out["diff"] = f"{diff:+f}" if diff else "0"
    if a:
        out["pct"] = f"{diff / abs(a) * 100:+.1f}%" if diff else "0%"
    if not cur["method"]:
        out["caution"] = "未註明檢驗方法" + ("，且院所不同" if cur["facility"] != prev["facility"] else "")
    return out


CHANGES = {"new": "新出現超出範圍", "ongoing": "持續超出範圍", "recovered": "回到範圍內",
           "stable": "維持在範圍內", "first": "首次紀錄", "unknown": "無法比較狀態", "pending": "待確認"}


def change_group(prev, cur):
    if cur["unclear"]:
        return "pending"
    if not cur["change"]:
        return "first"
    if not cur["change"]["comparable"]:
        return "unknown"
    if cur["status"] in ABNORMAL:
        return "ongoing" if prev["status"] in ABNORMAL else "new"
    return "recovered" if prev["status"] in ABNORMAL else "stable"


def direction(prev, cur, change):
    """只描述同側超界的距離；院所標記和跨越兩端均不推論好壞。"""
    side = cur["status"]
    if not change["comparable"] or side != prev["status"] or side not in ("H", "L"):
        return ""
    if not distance_text(prev) or not distance_text(cur):
        return ""
    delta = Decimal(change["diff"])
    if not delta:
        return "與前次相同"
    return "更接近範圍" if (delta < 0) == (side == "H") else "離範圍更遠"


def trend_summary(points):
    """限最近一段連續可比較紀錄。以最新檢查日往前一年，容許前後 45 天。"""
    if not points:
        return {}
    last = points[-1]
    run = streak(points)
    out = {"run": run, "annual_reason": "沒有約一年前的可比較紀錄"}
    if not last["date"]:
        return out
    end = dt.date.fromisoformat(last["date"])
    # 只取連續可比較區段；一年前與三年前各自選最接近的日期。
    candidates = []
    for prev, cur in zip(reversed(points[:-1]), reversed(points[1:])):
        c = cur["change"]
        if not c["comparable"] or not c["linked"]:
            out["annual_reason"] = c["reason"] or "中間有無法比較的紀錄"
            break
        if prev["date"]:
            candidates.append((dt.date.fromisoformat(prev["date"]), prev))
    if not candidates:
        return out
    for years, key in ((1, "annual"), (3, "triennial"), (0, "earliest")):
        base = candidates[-1][1]
        if years:
            year = end.year - years
            if year < 1:
                continue
            target = end.replace(year=year, day=min(end.day, calendar.monthrange(year, end.month)[1]))
            day, base = min(candidates, key=lambda pair: abs(pair[0] - target))
            if abs((day - target).days) > 45:
                continue
        change = compare(base, last)
        change["direction"] = direction(base, last, change)
        change["group"] = change_group(base, dict(last, change=change))
        out[key] = change
    return out


def origin(pt):
    return f"{pt['date_kind']}日 {pt['date']}，{pt['facility'] or '院所未註明'}，{pt['report']}"


def range_text(pt):
    low, high, strict = pt["low"], pt["high"], pt["ref"].strip()[:1] in "<>" and "=" not in pt["ref"]
    if low and high:
        return f"{low} 到 {high}"
    if high:
        return f"低於 {high}" if strict else f"{high} 以下"
    if low:
        return f"高於 {low}" if strict else f"{low} 以上"
    return pt["ref"] or "報告沒有提供"


def distance_text(pt):
    """僅就確定的數值與本次報告的上下限說明距離。"""
    if pt["unclear"] or pt["op"] or pt["num"] is None:
        return ""
    value = Decimal(pt["num"])
    for status, bound, label in (("H", pt["high"], "高於上限"), ("L", pt["low"], "低於下限")):
        if pt["status"] == status and bound is not None:
            gap = (value - Decimal(bound)) if status == "H" else (Decimal(bound) - value)
            if gap > 0:
                return f"{label} {gap:f} {pt['unit']}".strip()
    return ""


def topic_of(item):
    return next((t[0] for t in TOPICS if item["code"] and item["code"] in t[3]),
                next((t[0] for t in TOPICS if item["category"] in t[2]), OTHER_TOPIC[0]))


def topics(latest, out):
    """燈號只看最近一次是否在範圍內；前後能不能比較留在項目明細說明。"""
    result = []
    rank = ("attention", "pending", "unknown", "partial", "normal")
    for name, plain in [t[:2] for t in TOPICS] + [OTHER_TOPIC]:
        mine = [pt for item, pt in latest if topic_of(item) == name]
        if not mine:
            continue
        tiles = {k: [t for t in out[k] if t["topic"] == name] for k, _, _ in GROUPS}
        unknown, pending = len(tiles["unknown"]), len(tiles["pending"])
        ok = len(mine) - len(tiles["attention"]) - unknown - pending
        if tiles["attention"]:
            group = "attention"
        elif ok:
            group = "partial" if unknown or pending else "normal"
        else:
            group = "pending" if pending else "unknown"
        parts = []
        main = tiles["attention"]
        if main:
            parts.append("、".join(t["name"] + ("（報告標示）" if t["status"] == "A" else t["label"]) for t in main[:2])
                         + (f"等 {len(main)} 項" if len(main) > 2 else ""))
        if tiles["watch"]:
            parts.append("、".join(t["name"] for t in tiles["watch"]) + "剛回到範圍")
        ok -= len(tiles["watch"])
        if ok:
            parts.append(f"{'其他 ' if parts else ''}{ok} 項在範圍內")
        if unknown:
            parts.append(f"{unknown} 項無法判斷")
        if pending:
            parts.append(f"{pending} 項待確認")
        dated = sorted((p for p in mine if p["date"]), key=lambda p: (p["date"], p["time"], p["id"]))
        first, last = (dated[0], dated[-1]) if dated else (mine[0], mine[0])
        result.append({"name": name, "plain": plain, "group": group, "say": "；".join(parts) + "。",
                       "date": last["date"], "date_kind": last["date_kind"], "progress": len(tiles["progress"]),
                       "first_date": first["date"], "first_kind": first["date_kind"],
                       "ids": [pt["id"] for pt in mine], "unknown_count": unknown})
    return sorted(result, key=lambda t: rank.index(t["group"]))


def streak(pts):
    """最近連續幾次是同一狀態；中間有不能比較的就停止計數。"""
    run = 1
    while run < len(pts) and pts[-run]["change"]["comparable"] and pts[-run - 1]["status"] == pts[-1]["status"]:
        run += 1
    return run


def describe(pts):
    """只從最近一段可連續比較的資料判斷是否回到範圍。"""
    last = pts[-1]
    if last["unclear"]:
        return "pending", ["只有待確認的紀錄，未列入趨勢。"]
    if not last["status"]:
        return "unknown", ["這份報告沒有足夠資訊判斷是否在範圍內。"]
    start = len(pts) - 1
    while start and pts[start]["change"]["comparable"]:
        start -= 1
    recent = pts[start:]
    run = streak(pts)
    past = [pt for pt in recent if pt["status"] in ABNORMAL]
    lines = []
    if last["status"] in ABNORMAL:
        group = "attention"
        if len(pts) == 1:
            lines.append("目前只有這一次紀錄，還看不出變化。")
        elif run > 1:
            lines.append(f"已連續 {run} 次{STATUS[last['status']]}（從 {recent[-run]['date']} 開始）。")
        if len(recent) > 1:
            prev = recent[-2]
            lines.append(f"上一次（{prev['date']}）是 {prev['value']}，這次是 {last['value']}。前次來源為{origin(prev)}。")
    elif not past and start and (len(recent) < STABLE or any(p["status"] in ABNORMAL for p in pts[:start])):
        group = "changed"
        lines.append("最近一次在範圍內，無法直接判斷與先前紀錄的變化。")
    elif len(past) >= 2 and run >= STABLE:
        group = "progress"
        lines.append(f"先前可比較的紀錄有 {len(past)} 次超出範圍，目前已連續 {run} 次在範圍內。")
        side = past[-1]["status"]
        same = [pt for pt in past if pt["status"] == side and pt["num"] and not pt["op"]]
        if same and side in ("H", "L"):
            worst = (max if side == "H" else min)(same, key=lambda pt: Decimal(pt["num"]))
            lines.append(f"{'最高' if side == 'H' else '最低'}曾到 {worst['value']} {worst['unit']}（{origin(worst)}）。")
    elif past and run < STABLE:
        group = "watch"
        lines.append(f"先前是 {past[-1]['value']} {past[-1]['unit']}（{origin(past[-1])}），"
                     f"之後 {run} 次在範圍內，還不能確定已經穩定。")
    else:
        return "normal", []
    if start and (group == "changed" or len(recent) == 1):
        first, prev = recent[0], pts[start - 1]
        reason = first["change"]["reason"] if prev["status"] else "前次狀態無法判斷"
        lines.append(f"{origin(prev)} 與 {origin(first)} 的結果無法比較。{reason}。")
    if last["change"] and last["change"]["caution"]:
        lines.append(last["change"]["caution"] + "，請留意不同量法的影響。")
    return group, lines


GROUPS = (("attention", "需要注意", "最近一次超出參考範圍或院所有標記"),
          ("watch", "再觀察", "最近才回到範圍內"),
          ("changed", "前後無法比較", "檢查條件改變或結果無法直接比較"),
          ("pending", "尚待核對", "只有待確認紀錄，未列入趨勢"),
          ("unknown", "無法判斷", "報告沒有印參考範圍，或結果無法對照範圍"),
          ("progress", "持續在範圍內", f"先前曾多次超出，最近連續 {STABLE} 次以上在範圍內"))


def by_priority(tiles, reminders):
    """需留意項目的共用順序，不代表嚴重程度。

    一年內的優先，再看連續次數、院所是否提到、日期；每個身體分區先各出一項，避免同類項目占滿版面。
    """
    def key(t):
        names = [w for w in re.split(r"[\s（）()]+", t["name"] + " " + t["raw_name"]) if len(w) > 1]
        return not t["old"], t["run"], any(w in r for w in names for r in reminders), t["date"]

    ranked, seen = [], {}
    for t in sorted(tiles, key=key, reverse=True):
        turn = seen[t["topic"]] = seen.get(t["topic"], 0) + 1
        ranked.append((t["old"], turn, t))
    return [t for _, _, t in sorted(ranked, key=lambda x: x[:2])]


def due_window(text, base):
    """讀出院所寫明的回診或追蹤期限，傳回（起日, 迄日）。沒寫清楚就不推測。"""
    try:
        base = dt.date.fromisoformat(base)
        if m := re.search(r"(?<!\d)(\d{2,4})\s*年\s*(\d{1,2})\s*月\s*(?:(\d{1,2})\s*日|(上旬|中旬|下旬))?", text):
            year, month = int(m[1]) + (1911 if int(m[1]) < 1911 else 0), int(m[2])
            final = calendar.monthrange(year, month)[1]
            first, last = {"上旬": (1, 10), "中旬": (11, 20), "下旬": (21, final)}.get(m[4], (1, final))
            if m[3]:
                first = last = int(m[3])
            start, end = dt.date(year, month, first), dt.date(year, month, last)
            return (start.isoformat(), end.isoformat()) if end >= base else None
        if m := re.search(r"([一二兩三四五六七八九十]|(?<!\d)\d{1,2})\s*個月內", text):
            months = int(m[1]) if m[1].isdigit() else {"兩": 2}.get(m[1]) or "一二三四五六七八九十".index(m[1]) + 1
            year, month = divmod(base.year * 12 + base.month - 1 + months, 12)
            day = min(base.day, calendar.monthrange(year, month + 1)[1])
            return base.isoformat(), dt.date(year, month + 1, day).isoformat()
    except ValueError:
        pass
    return None


def highlights(items, reports, today=None):
    out = {k: [] for k, _, _ in GROUPS}
    out.update(normal=0, reminder=[], topics=[], merged=[], followups=[])
    today = today or dt.date.today()
    try:
        year_ago = today.replace(year=today.year - 1).isoformat()
    except ValueError:
        year_ago = today.replace(year=today.year - 1, day=28).isoformat()
    series = [(i, [pt for pt in i["points"] if not pt["unclear"]] or i["points"][-1:]) for i in items]
    latest = []
    for item, pts in series:
        last = pts[-1]
        group, lines = describe(pts)
        if group == "attention":
            twin = next(((i, p[-1]) for i, p in series if item["code"] and item["code"] == i["code"]
                         and item["kind"] != i["kind"] and not p[-1]["unclear"]), None)
            if twin:
                other, pt = twin
                if (pt["date"], other["kind"]) > (last["date"], item["kind"]):
                    if pt["status"] in ABNORMAL:  # 同一件事只算一次，以較新的那筆代表
                        out["merged"].append(last["id"])
                        continue
                else:
                    lines.append(f"對照：{KINDS[other['kind']]}（{pt['date']}）是 {pt['value']} {pt['unit']}"
                                 f"（{STATUS[pt['status']]}），量法不同，不能相減。來源為{origin(pt)}。")
        latest.append((item, last))
        if group == "normal":
            out["normal"] += 1
            continue
        old = bool(last["date"]) and last["date"] < year_ago
        if old:
            lines.append("這筆結果距今已超過一年。")
        tile = {k: item[k] for k in ("key", "kind", "name", "plain")}
        tile.update({k: last[k] for k in ("date", "date_kind", "facility", "report", "id", "value", "unit", "unclear", "raw_name")})
        status = "" if last["unclear"] else last["status"]
        tile.update(group=group, topic=topic_of(item), status=status, label="待確認" if last["unclear"] else STATUS[status], range=range_text(last),
                    num=None if last["op"] or last["unclear"] else last["num"], low=last["low"], high=last["high"], lines=lines,
                    old=old, run=streak(pts))
        out[group].append(tile)
    recent = {r["facility"]: r for r in reports if r["date"] >= year_ago}
    out["reminder"] = [f"{r['date_kind']}日 {r['date']} {r['facility']}（{r['id']}）：{s.strip().removeprefix('醫師意見：')}"
                       for r in sorted(recent.values(), key=lambda r: r["date"], reverse=True)
                       for s in r["notes"].split("；") if any(k in s for k in FOLLOW)]
    out["attention"] = by_priority(out["attention"], out["reminder"])
    out["topics"] = topics(latest, out)
    windows = {}
    for r in recent.values():
        for s in r["notes"].split("；"):
            if any(k in s for k in FOLLOW) and (window := due_window(s, r["date"])):
                windows.setdefault((window, r["id"]), (r, []))[1].append(s.strip().removeprefix("醫師意見："))
    out["followups"] = [{"report": rid, "report_date": r["date"], "facility": r["facility"], "start": start, "end": end, "texts": texts}
                        for ((start, end), rid), (r, texts) in sorted(windows.items(), key=lambda x: (x[0][0][1], x[0][1]))]
    return out


ASK = "需要注意的項目，看診時可以問醫師：需不需要追蹤？多久後再追蹤？"


def advice(ai_text, reports):
    """AI 推論中「## 綜合建議」：第一層條列是「標題：一句話」，縮排的是細節；同時列出尚未納入的報告。"""
    todo = []
    for s in ai_text.partition("## 綜合建議")[2].split("\n## ")[0].splitlines():
        text = s.strip()[2:].replace("**", "").strip()
        if s.startswith("- "):
            title, _, say = text.partition("：")
            todo.append({"title": title, "say": say, "more": []})
        elif s.strip().startswith("- ") and todo:
            todo[-1]["more"].append(text)
    return {"todo": todo,
            "missing": [r["id"] for r in reports if r["id"] not in ai_text]}


def offline_source(path):
    return "../" + quote(path)


def collect(h, p, *, today=None, source_url=offline_source):
    """整理成儀表板與摘要共用的資料。"""
    catalog = h.Catalog(p.catalog)
    reports = h.read_csv(p.reports, h.REPORT_FIELDS)
    files = h.read_csv(p.files, h.FILE_FIELDS)
    rows = h.read_csv(p.results, h.RESULT_FIELDS)
    report_dates = {r["report_id"]: r["report_date"] for r in reports}
    kinds = {r["report_id"]: "inbody" if r["doc_type"] == "inbody" else "lab" for r in reports}
    paths = {(f["report_id"], f["page_no"]): f["archive_path"] for f in files}
    order = {code: i for i, code in enumerate(catalog.rows)}

    changes = {rid: {k: [] for k in CHANGES} for rid in report_dates}
    items = {}
    for row in rows:
        code = row["test_code"]
        key = code or "raw:" + h.norm_name(row["raw_name"]) + ":" + h.specimen_group(row["specimen"])
        kind = kinds.get(row["report_id"], "lab")
        if kind != "lab":
            key = kind + ":" + key
        item = items.setdefault(key, {
            "key": key, "code": code, "kind": kind, "name": row["standard_name"] or row["raw_name"],
            "category": catalog.rows[code]["category"] if code in catalog.rows else "尚未分類",
            "plain": catalog.rows[code]["plain"] if code in catalog.rows else "",
            "order": order.get(code, len(order)), "points": []})
        page = row["source_page"].split("p")[0]
        item["points"].append({
            "id": row["result_id"], "report": row["report_id"],
            "date": row["collected_date"] or report_dates.get(row["report_id"], ""),
            "time": row["collected_time"], "date_kind": "採檢" if row["collected_date"] else "報告",
            "facility": row["facility"], "raw_name": row["raw_name"], "method": row["method"], "specimen": row["specimen"],
            "value": row["value_raw"], "num": row["value_num"] or None, "op": row["comparator"], "unit": row["unit"],
            "ref": row["ref_raw"], "low": row["ref_low"] or None, "high": row["ref_high"] or None,
            "status": status_of(h, row), "reported": row["flag_reported"], "computed": row["flag_computed"],
            "unclear": row["review_status"] != "confirmed", "note": row["review_note"],
            "source": source_url(paths.get((row["report_id"], page), "")),
            "basis": basis(h, row), "change": None})
    for item in items.values():
        item["topic"] = topic_of(item)
        item["points"].sort(key=lambda x: (x["date"], x["time"], x["id"]))
        prev = None
        for point in item["points"]:
            if prev and not point["unclear"]:
                point["change"] = compare(prev, point)
                point["change"]["direction"] = direction(prev, point, point["change"])
            point["distance"] = distance_text(point)
            point["range"] = range_text(point)
            group = change_group(prev, point)
            point["group"] = group
            changes[point["report"]][group].append(point["id"])
            if not point["unclear"]:
                prev = point
        item["trend"] = trend_summary([p for p in item["points"] if not p["unclear"]])
        for point in item["points"]:
            del point["basis"]
    items = sorted(items.values(), key=lambda x: (x["kind"] != "lab", x["order"], x["name"]))
    dates = {}
    flagged = {rid: [] for rid in report_dates}
    for item in items:
        for pt in item["points"]:
            dates.setdefault(pt["report"], []).append(pt["date"])
            if not pt["unclear"] and pt["status"] in ABNORMAL:
                flagged[pt["report"]].append(pt["id"])
    report_list = [{
        "id": r["report_id"], "date": r["report_date"] or max(dates.get(r["report_id"], [""])),
        "flagged": flagged[r["report_id"]], "changes": changes[r["report_id"]], "date_kind": "報告" if r["report_date"] else "採檢",
        "kind": kinds[r["report_id"]], "facility": r["facility"], "notes": r["notes"], "count": len(dates.get(r["report_id"], [])),
        "files": [source_url(f["archive_path"]) for f in files if f["report_id"] == r["report_id"]],
    } for r in reports]
    report_list.sort(key=lambda r: (r["date"], r["id"]))
    days = [d for group in dates.values() for d in group if d]
    return {"date_from": min(days, default=""), "date_to": max(days, default=""),
            "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "items": items, "reports": report_list,
            "highlights": highlights(items, report_list, today)}


def home_tasks(events):
    pending = sorted((e for e in events if e["kind"] == "track" and not e["done"]),
                     key=lambda e: (e["due"] or "9999", e["id"]))
    return [{k: t[k] for k in ("id", "title", "due")} for t in pending]


def home_actions(data, events, todo=(), stale=""):
    """首頁「現在要做的事」：自訂追蹤優先，再接已核對的建議；建議過期時改列院所寫明期限的提醒。"""
    out = [{"source": "track", "title": t["title"], "say": "", "more": [], "when": t["due"], "due": t["due"]}
           for t in home_tasks(events)]
    if todo and not stale:
        out += [{"source": "advice", "when": "", "due": "", **t} for t in todo]
    else:
        for f in data["highlights"]["followups"]:
            more = [f"「{s}」" for s in f["texts"][1:]]
            limit = (dt.date.fromisoformat(f["end"]) + dt.timedelta(days=31)).isoformat()
            since = max(f["report_date"], (dt.date.fromisoformat(f["start"]) - dt.timedelta(days=31)).isoformat())
            more += [f"時間軸有 {e['date']} 的就診紀錄「{e['title']}」。如果就是這一次，拿到報告後請助理匯入。"
                     for e in events if e["kind"] == "visit" and since < e["date"] <= limit]
            same = f["start"] == f["report_date"]
            out.append({"source": "report", "report": f["report"], "title": f"{f['facility'] or '院所'}提醒的回診或追蹤",
                        "say": f"報告原文：「{f['texts'][0]}」（{f['report']}）", "more": more,
                        "when": (f"{f['end']} 前" if same else f["end"] if f["start"] == f["end"] else f"{f['start']} 至 {f['end']}"),
                        "due": f["end"]})
    waiting = sum(p["unclear"] for i in data["items"] for p in i["points"])
    if waiting:
        out.append({"source": "pending", "title": f"核對 {waiting} 筆看不清楚的結果", "say": "請對照原始報告，核對前不列入趨勢。",
                    "more": [], "when": "", "due": ""})
    return out[:HOME_LIMIT]


def one_page(data, events=()):
    """顯示最近一份報告，另列所有項目最近已確認結果，兩者分開計數。"""
    if not data["reports"]:
        return []
    r = data["reports"][-1]
    changes = r["changes"]
    last = [(item, next((p for p in reversed(item["points"]) if not p["unclear"]), None))
            for item in data["items"]]
    found = {p["id"]: (i, p) for i, p in last if p}
    flags = [found[t["id"]] for t in data["highlights"]["attention"]]
    waiting = sum(p["unclear"] for i, _ in last for p in i["points"])
    older = sum(bool(p and i["points"][-1]["unclear"]) for i, p in last)
    tasks = home_tasks(events)
    reminders = data["highlights"]["reminder"]
    flagged = []
    for item, p in flags[:HOME_LIMIT]:
        label = "院所標記" if p["status"] == "A" else STATUS[p["status"]]
        pending = "（另有新資料待確認）" if item["points"][-1]["unclear"] else ""
        flagged.append(f"{item['name']} {label}{pending} · {origin(p)}")
    if len(flags) > HOME_LIMIT:
        flagged.append(f"另有 {len(flags) - HOME_LIMIT} 項，請查看完整結果。")
    return [
        ("最新一份報告", [origin({**r, "report": r["id"]}),
                        f"共 {r['count']} 筆，需留意 {len(r['flagged'])} 筆，待確認 {len(changes['pending'])} 筆。",
                        f"首次紀錄 {len(changes['first'])} 筆，回到範圍內 {len(changes['recovered'])} 筆，"
                        f"無法比較狀態 {len(changes['unknown'])} 筆。"]),
        (f"各項最近已確認結果 · {len(flags)} 項需留意", flagged or
         ["目前沒有超出範圍或院所標記的已確認結果。"]),
        ("核對與追蹤", [f"待確認 {waiting} 筆，未列入趨勢。"
                       + (f"有 {older} 項沿用上次已確認結果。" if older else ""),
                       f"未完成追蹤 {len(tasks)} 件。"] +
         [f"{t['due'] or '日期待安排'} · {t['title']}（{t['id']}）" for t in tasks[:2]]),
        (f"院所提醒 · {len(reminders)} 則", (reminders[:2] or ["近一年各院所最近一份報告未擷取到提醒。"])
         + (["其他提醒請見完整報告。"] if len(reminders) > 2 else [])),
    ]


def render_dashboard(data, ai_text="", extra=""):
    data = {**data, "groups": GROUPS, "ask": ASK, "kinds": KINDS, "advice": {**advice(ai_text, data["reports"]), **data.get("note_state", {})}}
    if "brief" not in data:
        data["brief"] = one_page(data)
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")  # 避免資料內容被當成網頁標籤
    return TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", text, 1).replace("<!--EXTRA-->", extra, 1)


def change_text(change):
    if not change:
        return "首次紀錄"
    if change["diff"]:
        text = "持平" if change["diff"] == "0" else change["diff"] + (f"（{change['pct']}）" if change["pct"] else "")
        return text + ("＊" if change["caution"] else "") + (f"（{change['reason']}）" if change["reason"] else "")
    return change["reason"]


def render_summary(data, ai_text):
    cell = lambda s: str(s or "").replace("|", "\\|").replace("\n", " ").replace("<", "&lt;") or "—"
    items, reports = data["items"], data["reports"]
    lines = ["# 健康分析報告", "", f"- 產生時間：{data['generated']}"]
    if not reports:
        return "\n".join(lines + ["", "目前沒有已匯入的報告。"]) + "\n"
    unclear = [(i, pt) for i in items for pt in i["points"] if pt["unclear"]]
    abnormal = [(i, pt) for i in items for pt in i["points"] if pt["status"] in ABNORMAL and not pt["unclear"]]
    no_collected = any(pt["date_kind"] == "報告" for i in items for pt in i["points"])
    lines += [
        f"- 資料範圍：{data['date_from']} 至 {data['date_to']}，{len(reports)} 份報告、"
        f"{sum(len(i['points']) for i in items)} 項結果",
        "- 內容僅供整理與就醫討論參考，不是診斷，也不能取代醫師判斷。"]
    if no_collected:
        lines.append("- 部分報告沒有印採檢日期，日期欄標「報」的是報告日期。")
    show_date = lambda pt: pt["date"] + ("（報）" if pt["date_kind"] == "報告" else "")

    lines += ["", "## 一頁摘要", "", "需留意包含超出參考範圍或院所有標記的結果。檢查日期可能不同。"]
    for title, entries in data.get("brief") or one_page(data):
        lines += ["", "### " + title, ""] + ["- " + cell(entry) for entry in entries]
    lines += ["", "---", ""]
    hl = data["highlights"]
    lines += ["", "# 完整報告與判讀依據", "", "程式依各次報告的參考範圍整理，不是診斷。"]
    for item in items:
        if item["points"][-1]["unclear"]:
            previous = next((p for p in reversed(item["points"]) if not p["unclear"]), None)
            note = f"以下沿用上次已確認結果（{origin(previous)}）" if previous else "尚無已確認結果"
            lines.append(f"- **{cell(item['name'])}** 最新一筆待確認（{cell(origin(item['points'][-1]))}），{cell(note)}。")
    for key, title, hint in GROUPS:
        lines += ["", f"## {title}（{len(hl[key])} 項）", "", f"{hint}。", ""]
        lines += [f"- **{cell(c['name'])}：{cell(c['value'])} {cell(c['unit']) if c['unit'] else ''}".rstrip()
                  + f"**（{c['label']}；參考範圍 {cell(c['range'])}；{cell(origin(c))}，{c['id']}）"
                  + (f"<br>這是什麼：{cell(c['plain'])}。" if c["plain"] else "") + "<br>" + cell("".join(c["lines"]))
                  for c in hl[key]] or ["目前沒有。"]
    lines += ["", f"另外 {hl['normal']} 項最近一次都在參考範圍內。"]
    lines += ["", "## 院所提醒", ""] if hl["reminder"] else []
    lines += [f"- {cell(r)}" for r in hl["reminder"]]
    lines += ["", ASK] if hl["attention"] else []

    lines += ["", "## 各份報告與前次的變化", "",
              "本次標記包含超出參考範圍或院所標記的已確認結果。變化另計，首次紀錄也可能超出範圍。", "",
              "| 日期 | 院所 | 報告 | 本次標記（筆） | " + " | ".join(CHANGES.values()) + " |",
              "|" + "---|" * (4 + len(CHANGES))]
    for r in reversed(reports):
        lines.append("| " + " | ".join([r["date_kind"] + "日 " + r["date"], cell(r["facility"]), r["id"],
                                         str(len(r["flagged"])), *(str(len(ids)) for ids in r["changes"].values())]) + " |")
    lines += ["", "# 一、客觀檢驗結果"]
    cautions, kind = False, None
    for i in items:
        valid = [pt for pt in i["points"] if not pt["unclear"]]
        if not valid:
            continue
        if i["kind"] != kind:
            kind = i["kind"]
            lines += ["", f"## {KINDS[kind]}：各項目最近一次", "",
                      "| 分類 | 項目 | 日期 | 結果 | 單位 | 參考區間 | 狀態 | 與前次相比 | 來源 |", "|---|---|---|---|---|---|---|---|---|"]
        pt = valid[-1]
        cautions = cautions or bool(pt["change"] and pt["change"]["caution"])
        change = change_text(pt["change"])
        if pt["change"]:
            c = pt["change"]
            change += f"；前次 {c['prev_value']} {c['prev_unit']}（{c['prev_date_kind']}日 {c['prev_date']}，{c['prev_facility']}，{c['prev_report']}）"
        lines.append("| " + " | ".join(cell(x) for x in (
            i["category"], i["name"], show_date(pt), pt["value"], pt["unit"], pt["ref"], STATUS[pt["status"]], change,
            pt["facility"] + " " + pt["id"])) + " |")
    if cautions:
        lines += ["", "＊ 報告沒有註明檢驗方法，差值僅供參考。"]

    for kind, title in KINDS.items():
        found = [x for x in abnormal if x[0]["kind"] == kind]
        if not found:
            continue
        lines += ["", f"## {title}：異常紀錄", ""]
        lines += ["| 日期 | 項目 | 結果 | 參考區間 | 狀態 | 報告標記 | 院所 | 來源 |", "|---|---|---|---|---|---|---|---|"]
        for i, pt in sorted(found, key=lambda x: (x[1]["date"], x[1]["id"]), reverse=True):
            lines.append("| " + " | ".join(cell(x) for x in (
                show_date(pt), i["name"], f"{pt['value']} {pt['unit']}", pt["ref"], STATUS[pt["status"]],
                pt["reported"] or "報告未標，程式依參考區間判斷", pt["facility"], pt["id"])) + " |")
    if not abnormal:
        lines += ["", "沒有超出參考區間的紀錄。"]
    if unclear:
        lines += ["", "## 待確認資料（未列入分析）", ""]
        lines += [f"- {show_date(pt)} {cell(i['name'])}：{cell(pt['note'])}（{pt['id']}）" for i, pt in unclear]

    lines += ["", "# 二、醫師意見與院所註記", "", "以下照報告內容記錄：", ""]
    notes = [f"- {r['date']} {cell(r['facility'])}：{cell(r['notes'])}（{r['id']}）" for r in reports if r["notes"]]
    lines += notes or ["沒有紀錄。"]

    lines += ["", "# 三、AI 推論", ""]
    if ai_text.strip():
        state = data.get("note_state", {})
        missing = state.get("missing", [r["id"] for r in reports if r["id"] not in ai_text])
        if state.get("updated"):
            lines.extend([f"分析時間 {state['updated']} · 目前資料版本 {state['version']}", ""])
        if state.get("stale"):
            lines.extend([f"> **以下為待核對的舊建議。** {state['stale']}", ""])
        if missing:
            lines += [f"> 注意：以下內容撰寫時尚未納入 {'、'.join(missing)}，需要更新。", ""]
        lines.append(ai_text.strip())
    else:
        lines.append("尚未撰寫。可以請助理「更新分析報告」。")
    return "\n".join(lines) + "\n"


def daily_charts(events):
    """只取結構化數據，依來源與單位分開，不解讀自由文字。"""
    import metrics
    groups, wakes = {}, {}
    for (day, source, time, key), event in sorted(metrics.indexed(events).items()):
        value = json.loads(event["basis"][len(metrics.PREFIX):])[3]
        if key == "night_wakes":
            wakes[(dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()] = len(value)
        if key in metrics.SLEEP:
            continue
        if isinstance(value, dict):
            label, unit, value = key, value["unit"], value["value"]
        else:
            label, unit, kind = metrics.FIELDS[key]
            if kind not in ("number", "integer"):
                continue
        series = groups.setdefault((key, source, unit), dict(label=label, unit=unit, source=source, points=[]))
        series["points"].append(dict(date=day, time=time, num=value, id=event["id"]))
    return list(groups.values()), wakes


def pages(h, p, *, source_url=offline_source):
    """讀取同一份資料快照。網頁版直接回傳內容，離線版才寫到 output。"""
    data = collect(h, p, source_url=source_url)
    ai = p.data / "ai_notes.md"
    ai_text = ai.read_text(encoding="utf-8-sig") if ai.exists() else ""
    data["note_state"] = care.note_state(ai_text, data["reports"], care.version(h, p))
    events = care.history(h, p)
    import rhythm
    data["completed"] = [e["done"] for e in events if e["kind"] == "track" and e["done"]]
    data["tasks"] = home_tasks(events)
    data["actions"] = home_actions(data, events, advice(ai_text, data["reports"])["todo"], data["note_state"]["stale"])
    data["brief"] = one_page(data, events)
    observation = rhythm.parts(h, p)
    import lights
    data["lights"] = lights.dashboard(h, p, observation)
    data["daily"], wakes = daily_charts(events)
    for night in data["lights"]["nights"]:
        match = re.match(r"夜醒 (\d+) 次", night["intervals"])
        night["wake_count"] = int(match[1]) if match else wakes.get(night["wake_date"])
    extra = care.extras(data, events, vault.status(h, p), rhythm.timeline_rows(observation))
    extra += rhythm.observation_html(observation)
    out = {p.output / "visit.html": care.visit_page(data, events),
           p.output / "健康分析報告.md": render_summary(data, ai_text),
           p.output / "dashboard.html": render_dashboard(data, ai_text, extra)}
    watch = rhythm.render_parts(observation)
    if watch:
        out[p.output / "睡眠與用藥觀察.md"] = watch
    return out


def build(h, p):
    out = pages(h, p)
    for path, text in out.items():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return list(out)
