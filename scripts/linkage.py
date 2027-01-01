"""報告數據與睡眠、用藥的對照。

只做時間上的並列與資料整理：同時出現不等於因果，這裡不推論原因，也不判斷要不要用藥。
"""
import datetime as dt
from html import escape

import rhythm as R
import report

# 每個主題：常會一起追蹤的檢驗項目、回看時的條件與可以問醫師的事。
# meds 是用藥紀錄的比對關鍵字，預設空白；要用就在 config/local.json 依主題名稱填寫。
TOPICS = [
    dict(name="甲狀腺", items=["甲狀腺刺激素", "甲狀腺素", "游離甲狀腺素"], meds=[],
         review="看單位與參考範圍是否相同。", ask="這些甲狀腺檢查結果需要追蹤嗎？"),
    dict(name="血糖", items=["糖化血色素", "空腹血糖"], meds=[],
         review="糖化血色素與空腹血糖衡量的時間長度不同，不互相換算；抽血前是否空腹要註明。",
         ask="下次看診需要攜帶哪些血糖或生活紀錄？"),
    dict(name="血脂與肝酵素", items=["總膽固醇", "低密度脂蛋白膽固醇", "高密度脂蛋白膽固醇", "三酸甘油酯", "ALT", "AST"],
         meds=[], review="查看採檢日期、檢驗方法與參考範圍，空腹狀態只依原始紀錄確認。",
         ask="下次何時需要追蹤血脂或肝酵素？"),
    dict(name="血壓與腎功能", items=["收縮壓", "舒張壓", "脈搏", "肌酸酐", "腎絲球過濾率估算值"], meds=[],
         review="院所檢查與居家量測請分開看。", ask="是否需要記錄居家量測結果？"),
    dict(name="體重與身體組成", items=["體重", "體脂率", "骨骼肌重"], meds=[],
         review="InBody 與健檢的量測方法可能不同，請分開查看。", ask="", persist=False),
]
FLAG = {"H": "偏高", "L": "偏低", "A": "異常", "N": "範圍內", "": "無範圍可比"}
OUT = {"H", "L", "A"}


def lab_series(h, p):
    reports = {r["report_id"]: r for r in h.read_csv(p.reports, h.REPORT_FIELDS)}
    series = {}
    for r in h.read_csv(p.results, h.RESULT_FIELDS):
        if r["review_status"] in ("unclear", "skip") or not r["standard_name"]:
            continue
        rep = reports[r["report_id"]]
        day = r["collected_date"] or rep["report_date"]
        series.setdefault(r["standard_name"], []).append(dict(
            date=day, kind="採檢" if r["collected_date"] else "報告", value=r["value_raw"], unit=r["unit"],
            ref=r["ref_raw"], flag=report.status_of(h, r), rid=r["report_id"], specimen=r["specimen"],
            facility=r["facility"] or rep["facility"] or "院所未註明",
            basis=report.basis(h, r), op=r["comparator"], num=r["value_num"] or None, doc=rep["doc_type"]))
    for vals in series.values():
        vals.sort(key=lambda x: (x["date"], x["rid"]))
    return series


def recent_run(vals):
    """只取來源與比較條件一致且不含界限值的最近一段。"""
    last = vals[-1]
    start = len(vals) - 1
    while start:
        prev = vals[start - 1]
        if (report.comparison_limit(prev, last) or last["unit"] != prev["unit"]
                or (prev["doc"] == "inbody") != (last["doc"] == "inbody")
                or not prev["flag"] or not last["flag"]):
            break
        start -= 1
    return vals[start:]


def item_line(name, vals, last_n=5):
    last = vals[-1]
    recent = recent_run(vals[-last_n:])
    out = sum(x["flag"] in OUT for x in recent)
    text = f"{last['value']} {last['unit']}".strip()
    cmp_note = "（先前有不可比較的紀錄）" if len(recent) < min(last_n, len(vals)) else ""
    if not last["basis"]["檢驗方法"]:
        cmp_note += "（方法未註明）"
    recent_text = f"最近 {len(recent)} 次中 {out} 次超出範圍" if len(recent) > 1 else "僅列最近一筆"
    return dict(name=name, latest=text, date=f"{last['kind']}日 {last['date']} · {last['facility']}", flag=FLAG.get(last["flag"], last["flag"]),
                out=recent_text + cmp_note, rid=last["rid"], bad=last["flag"] in OUT)


def persistent(series, rule):
    """最近連續 N 次可比較且同方向才提醒。"""
    notes = []
    n = rule["lab_persist"]
    for topic in TOPICS:
        if not topic.get("persist", True):
            continue
        for name in topic["items"]:
            vals = series.get(name, [])[-n:]
            if len(vals) >= n and len(recent_run(vals)) == n and len({x["flag"] for x in vals}) == 1 \
                    and vals[0]["flag"] in ("H", "L"):
                notes.append(f"{name} 最近 {n} 次都{FLAG[vals[0]['flag']]}（最近一次 {vals[-1]['date']}，{vals[-1]['rid']}）。")
    return notes


def matched_meds(meds, keys):
    out = []
    for m in meds:
        if m["record"] in ("prescription", "adjustment", "reported_use", "history") and \
                any(k.lower() in m["item"].lower() for k in keys):
            out.append(f"{m['item']}（{'待核對' if m['status'] == 'pending_check' else '已記錄'}）")
    return out


def windows(series, rows, meds, days=7):
    """每份報告日期之前 N 天的睡眠概況與當時已記錄的用藥；睡眠資料之前的報告不列。"""
    ns = R.nights(rows)
    if not ns:
        return []
    first = ns[0]["wake_date"]
    seen = {}
    for vals in series.values():
        for x in vals:
            key = (x["rid"], x["date"])
            if key not in seen:
                seen[key] = dict(x)
            elif seen[key]["kind"] != x["kind"]:
                seen[key]["kind"] = "採檢日／報告"
    out = []
    for x in sorted(seen.values(), key=lambda point: point["date"]):
        rid = x["rid"]
        if x["date"] < first:
            continue
        end = dt.date.fromisoformat(x["date"])
        start = (end - dt.timedelta(days=days)).isoformat()
        sel = [r for r in ns if start < r["wake_date"] <= end.isoformat()]
        known = [m for m in meds if m["start"] and m["start"] <= x["date"] and m["record"] in ("prescription", "adjustment", "reported_use")
                 and (not m["until"] or m["until"] >= x["date"])]
        no_start = sum(1 for m in meds if not m["start"] and m["record"] in ("prescription", "reported_use"))
        out.append(dict(rid=rid, date=x["date"], kind=x["kind"], doc=x["doc"], n=len(sel),
                        sleep=R.fmt_hm(R.med([r["_sleep"] for r in sel if r["_sleep"] is not None])),
                        awake=R.fmt_min(R.med([r["_awake"] for r in sel if r["_awake"] is not None])),
                        meds="、".join(m["item"] + ("（待核對）" if m["status"] == "pending_check" else "") for m in known) or "—", no_start=no_start))
    return out


def sleep_clue(kind, rows, rule=R.RULES):
    """睡眠／生活線索：只數紀錄晚數，不推論原因。kind 由使用者在 config/local.json 指定。"""
    if kind == "night_waking":
        ns = R.nights(rows)
        if not ns:
            return ""
        gaps = [r["_gap"] for r in ns if r["_gap"] is not None]
        text = f"有 {sum(1 for r in ns if r['_awake'] is not None and r['_awake'] >= 60)} 晚記錄夜醒達 60 分鐘以上。"
        if gaps and rule["wake_gap_to"]:
            text += f"有首次夜醒時間的 {len(gaps)} 晚中，{sum(R.in_wake_band(g, rule) for g in gaps)} 晚在入睡後 {R.band_text(rule)} 內醒來。"
        return text
    if kind == "dinner":
        n = sum(1 for r in rows if r["dinner"])
        return f"有 {n} 晚記錄晚餐內容。" if n else ""
    return ""


def build(series, rows, meds, keywords=None, clues=None, rule=R.RULES):
    keywords, clues = keywords or {}, clues or {}
    topics = []
    for t in TOPICS:
        lines = [item_line(n, series[n]) for n in t["items"] if series.get(n)]
        used = matched_meds(meds, keywords.get(t["name"], t["meds"]))
        if not lines and not used:
            continue
        show_ask = t["ask"] if (any(x["bad"] for x in lines) or used) and t["ask"] else ""
        topics.append(dict(name=t["name"], lines=lines, meds=used, clue=sleep_clue(clues.get(t["name"]), rows, rule), review=t["review"], ask=show_ask))
    return topics


def md(topics, wins):
    out = ["## 六、報告數據與睡眠、用藥的對照", "",
           "只整理時間上的並列：同時出現不代表有因果，也不代表需要調整任何藥。", ""]
    for t in topics:
        out += [f"### {t['name']}", ""]
        if t["lines"]:
            out += ["| 項目 | 最近一次 | 日期 | 狀態 | 近況 |", "|---|---|---|---|---|"]
            out += [f"| {x['name']} | {x['latest']} | {x['date']}（{x['rid']}） | {x['flag']} | {x['out']} |" for x in t["lines"]]
            out.append("")
        if t["meds"]:
            out.append("- 相關用藥紀錄：" + "、".join(t["meds"]))
        if t["clue"]:
            out.append("- 睡眠／生活線索：" + t["clue"])
        out.append("- 回看時：" + t["review"])
        if t["ask"]:
            out.append("- 可問醫師：" + t["ask"])
        out.append("")
    out += ["### 截至各次檢查當天的 7 天睡眠紀錄", ""]
    if wins:
        out += ["| 報告 | 日期 | 有回報晚數 | 睡眠中位數 | 夜醒中位數 | 當時已記錄起始日的用藥 |", "|---|---|---|---|---|---|"]
        out += [f"| {w['rid']} | {w['kind']}日 {w['date']} | {w['n']} | {w['sleep']} | {w['awake']} | {w['meds']} |" for w in wins]
        out += ["", f"有 {wins[0]['no_start']} 項用藥沒有起始日，無法判斷當時是否在使用。"
                    "睡眠紀錄開始之前的報告沒有對應的睡眠資料，不列入。"]
    else:
        out.append("目前沒有落在睡眠紀錄期間的報告。")
    return out + [""]


def html(parts, topics, wins):
    def table(head, body):
        th = "".join(f"<th scope='col'>{escape(c)}</th>" for c in head)
        tr = "".join("<tr>" + "".join(f"<td>{escape(str(c) or '—')}</td>" for c in row) + "</tr>" for row in body)
        return f"<div class='scroll'><table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>" if body else ""

    def ul(items):
        return "<ul>" + "".join(f"<li>{escape(x)}</li>" for x in items) + "</ul>" if items else ""

    cross = ""
    for t in topics:
        rows = [[x["name"], x["latest"], f"{x['date']}（{x['rid']}）", x["flag"], x["out"]] for x in t["lines"]]
        extra = ([("相關用藥紀錄：" + "、".join(t["meds"]))] if t["meds"] else []) + \
                ([("睡眠／生活線索：" + t["clue"])] if t["clue"] else []) + [("回看時：" + t["review"])] + \
                ([("可問醫師：" + t["ask"])] if t["ask"] else [])
        cross += f"<h4>{escape(t['name'])}</h4>" + table(["項目", "最近一次", "日期", "狀態", "近況"], rows) + ul(extra)
    wrows = [[w["rid"], f"{w['kind']}日 {w['date']}", w["n"], w["sleep"], w["awake"], w["meds"]] for w in wins]
    return f"""<section class="card hl">
<details id="sleep"><summary>睡眠與用藥觀察 · {len(parts['notes'])} 項提醒</summary>
<p class="muted">{escape(R.PLAIN_NOTE)}不是診斷，也不是用藥建議。</p>
<p class="coverage">{escape(parts['summary'][0])}</p>
<h4>觀察提醒</h4>{ul(parts['notes']) or '<p class="muted">目前沒有符合條件的提醒。</p>'}
<details><summary>睡眠數據與資料限制</summary>
{ul(parts['summary'][1:]) or '<p>尚無可整理的睡眠數據。</p>'}{ul(parts['limits'])}</details>
<details><summary>可以問醫師或藥師的事</summary>{ul(parts['asks']) or '<p class="muted">資料不足，沒有特別要整理的問題。</p>'}
</details><p class="muted">急性不適（明顯胸悶、嚴重心悸、白天嚴重嗜睡影響開車或工作）請儘快就醫。</p></details>
<details><summary>報告數據與睡眠、用藥的對照</summary>
<p class="muted">只整理時間上的並列：同時出現不代表有因果，也不代表需要調整任何藥。</p>{cross}
<h4>截至各次檢查當天的 7 天睡眠紀錄</h4>{table(["報告", "日期", "有回報晚數", "睡眠中位數", "夜醒中位數", "當時已記錄起始日的用藥"], wrows) or '<p class="muted">目前沒有落在睡眠紀錄期間的報告。</p>'}</details>
</section>"""
