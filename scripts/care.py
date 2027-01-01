"""個人追蹤、時間軸與離線摘要。只有明確輸入的內容才會寫入。"""
import datetime as dt
import hashlib
import json
import re
from html import escape
from pathlib import Path

FIELDS = ["id", "kind", "date", "until", "title", "basis", "report_id", "due", "done"]
KINDS = {"visit": "就診", "medication": "用藥", "home": "居家量測", "life": "生活紀錄"}
DATE_NAMES = {"採檢": "採檢日", "報告": "報告日"}


def version(h, p):
    # 只依正式資料與對照表產生，不因重新產生網頁而改變。
    digest = hashlib.sha256()
    for path in [*(f for f, _ in p.tables()), p.catalog, *p.personal()]:
        if path.exists():
            digest.update((path.name + h.sha256(path)).encode())
    return digest.hexdigest()


def note_state(text, reports, current):
    lines = text.lstrip("\ufeff").splitlines()
    ids = re.findall(r"R(?:\d{8}|unknown)-\d{2,}", lines[0]) if lines and lines[0].startswith("依據報告：") else []
    missing = [r["id"] for r in reports if r["id"] not in ids]
    header = {s.partition("：")[0]: s.partition("：")[2].strip() for s in lines[1:3]}
    signed = header.get("資料版本", "")
    updated = header.get("分析時間", "")
    stale = ""
    if text.strip():
        if missing:
            stale = "有報告尚未納入，請更新分析。"
        elif not signed:
            stale = "舊建議缺少資料版本，請重新核對依據。"
        elif signed != current:
            stale = "資料已變動，請重新核對建議。"
        elif not updated:
            stale = "缺少分析時間，請重新核對建議。"
    return dict(missing=missing, updated=updated, version=current[:12], stale=stale)


def history(h, p):
    path = p.data / "events.csv"
    rows = h.read_csv(path, FIELDS) if path.exists() else []
    if len({r["id"] for r in rows}) != len(rows) or any(r["kind"] not in (*KINDS, "track") for r in rows):
        raise h.HealthError("個人紀錄編號重複或類型不明，請核對備份。")
    return rows


def register(sub, h):
    def command(name, desc):
        parser = sub.add_parser(name, help=desc)
        parser.set_defaults(fn=lambda p, args: record(h, p, args))
        return parser
    task = command("track", "新增追蹤事項")
    task.add_argument("--due", default="", help="預計完成日期，可留空")
    task.add_argument("--basis", required=True, help="誰提出或依據")
    event = command("event", "新增就診、用藥、居家量測或生活紀錄")
    event.add_argument("kind", choices=KINDS)
    event.add_argument("--until", default="", help="結束日期")
    event.add_argument("--date", required=True)
    for parser in (event, task):
        parser.add_argument("title")
        parser.add_argument("--report", default="", help="可選的來源報告編號")
    done = command("complete", "完成追蹤事項")
    done.add_argument("id")
    done.add_argument("--date", default=dt.date.today().isoformat())
    sub.add_parser("notes-version", help="顯示目前資料版本供核對後使用").set_defaults(
        fn=lambda p, _: print(f"資料版本：{version(h, p)}\n分析時間：{dt.datetime.now():%Y-%m-%d %H:%M}"))


def prepare_record(h, p, args):
    """命令列和網站共用同一套檢查。核對階段只改記憶體中的副本。"""
    rows = history(h, p)
    today = dt.date.today().isoformat()
    day = getattr(args, "date", today)
    if not h.parse_date(day):
        raise h.HealthError("日期需為有效的 YYYY-MM-DD，且不可晚於今天。")
    if args.cmd == "complete":
        task = next((r for r in rows if r["kind"] == "track" and r["id"] == args.id), None)
        if not task or task["done"] or day < task["date"]:
            raise h.HealthError("查無未完成的追蹤事項，或完成日期早於建立日期。")
        task["done"] = day
        key = task["id"]
    else:
        if args.report and args.report not in {r["report_id"] for r in h.read_csv(p.reports, h.REPORT_FIELDS)}:
            raise h.HealthError("查無指定的報告編號。")
        kind = getattr(args, "kind", "track")
        until, due = getattr(args, "until", ""), getattr(args, "due", "")
        if until and (not h.parse_date(until) or until < day):
            raise h.HealthError("結束日期必須介於開始日與今天之間。")
        if due:
            try:
                if dt.date.fromisoformat(due).isoformat() != due:
                    raise ValueError
            except ValueError:
                raise h.HealthError("預定日請使用有效的 YYYY-MM-DD。") from None
        basis = getattr(args, "basis", "").strip()
        title = args.title.strip()
        if not title or (kind == "track" and not basis):
            raise h.HealthError("請填寫內容及追蹤依據。")
        key = f"{'T' if kind == 'track' else 'E'}{len(rows) + 1:04d}"
        new = dict(id=key, kind=kind, date=day, until=until, title=title, basis=basis,
                   report_id=args.report, due=due, done="")
        for old in rows:
            if old["id"] == key or (not old["done"] and all(
                    old[k] == new[k] for k in FIELDS if k != "id" and not (kind == "track" and k == "date"))):
                raise h.HealthError("這筆紀錄已存在，請先核對。")
        rows.append(new)
    return rows, task if args.cmd == "complete" else new


def record(h, p, args):
    rows, entry = prepare_record(h, p, args)
    h.save_events(p, rows)
    print(f"已記錄 {entry['id']}。")
    h.refresh(p)


def safe_json(obj):
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")


def timeline_html(data, events, night_rows):
    rows = [(r["date"], "", "檢查報告", DATE_NAMES.get(r["date_kind"], "日期") + " · " +
             (r["facility"] or "院所未註明"), r["id"]) for r in data["reports"]]
    for e in events:
        if e["kind"] == "track":
            if e["done"]:
                rows.append((e["done"], "", "追蹤完成", e["title"], e["id"]))
        else:
            rows.append((e["date"], e["until"], KINDS[e["kind"]], e["title"], e["report_id"] or e["id"]))
    rows.extend(night_rows)
    kinds = sorted({r[2] for r in rows})
    options = "".join(f"<option>{escape(k)}</option>" for k in kinds)
    items = []
    for start, end, kind, title, source in sorted(rows, key=lambda r: r[0], reverse=True):
        date = start or "日期未註明"
        if end:
            date = f"{start} 至 {end}" if start else f"起日未註明，迄 {end}"
        items.append(f'<li data-start="{escape(start)}" data-end="{escape(end or start)}" data-kind="{escape(kind)}">'
                     f'<span class="when">{escape(date)}</span><span class="tag">{escape(kind)}</span>'
                     f'<span>{escape(title)}</span><small>{escape(source)}</small></li>')
    return f"""<details id="timeline"><summary>健康時間軸 · {len(rows)} 筆</summary>
<p class="muted">由新到舊，睡眠依起床日列出。日期篩選包含期間重疊的紀錄，略過未註明起日的資料。時間先後不代表因果。</p>
<div class="filters"><label>開始日期<input type="date" id="timeFrom"></label>
<label>結束日期<input type="date" id="timeTo"></label>
<label>事件類型<select id="timeKind"><option value="">全部類型</option>{options}</select></label>
<button type="button" id="timeReset">清除篩選</button></div>
<p class="muted" id="timeCount" role="status"></p>
<ol id="timeList">{"".join(items)}</ol></details>"""


def extras(data, events, backup_text, night_rows=()):
    tasks = [x for x in events if x["kind"] == "track"]
    order = sorted(tasks, key=lambda t: (bool(t["done"]), t["due"] or "9999", t["id"]))
    pending = sum(not t["done"] for t in tasks)
    task_rows = []
    for t in order:
        state = "已完成 " + t["done"] if t["done"] else "預計 " + t["due"] if t["due"] else "待安排"
        if t["due"] and not t["done"] and t["due"] < dt.date.today().isoformat():
            state = "已過預定日 · " + t["due"]
        task_rows.append((t["id"], t["title"], state, t["basis"], t["report_id"]))

    def table(headings, rows):
        head = "".join(f'<th scope="col">{col}</th>' for col in headings)
        body = "".join("<tr>" + "".join(f"<td>{escape(cell or '—')}</td>" for cell in row) + "</tr>" for row in rows)
        return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>' if rows else ""

    return f"""<section class="card hl">
<details id="tracking"><summary>追蹤清單 · {pending} 件未完成</summary>
<p class="muted">可以告訴助理「新增追蹤」，說明事項、依據和預定日，完成後說「完成追蹤」及編號。預定日由你或院所決定。</p>
{table(["編號", "事項", "進度", "依據", "來源"], task_rows)}</details>
{timeline_html(data, events, night_rows)}
<details><summary>資料備份與核對</summary><p>{escape(backup_text)}</p>
<p class="muted">可請助理「檢查資料完整性」或「建立完整備份」。同一顆硬碟的副本無法防止硬碟故障。</p></details></section>"""


def visit_page(data, events):
    """列印頁只帶最近三筆連續可比較的結果，不載入 AI 推論或整份歷史。"""
    entries = []
    for item in data["items"]:
        valid = [x for x in item["points"] if not x["unclear"]]
        if not valid:
            continue
        latest = valid[-1]
        chosen = [latest]
        for previous in reversed(valid[:-1]):
            change = chosen[-1]["change"]
            if len(chosen) >= 3 or not change or not (change["comparable"] or change["linked"]):
                break
            chosen.append(previous)
        stop = chosen[-1]["change"]
        reason = ""
        if len(chosen) < 3:
            if not stop:
                reason = "首次已確認紀錄" if len(chosen) == 1 else "僅有兩筆已確認紀錄"
            elif stop["reason"] and not stop["linked"]:
                reason = stop["reason"]
            else:
                reason = "缺少判讀依據，無法比較狀態"
        entries.append({
            "name": item["name"], "kind": "InBody" if item["kind"] == "inbody" else "抽血與健檢",
            "numeric_only": any(not p["change"]["comparable"] for p in chosen[:-1]),
            "reason": reason, "newer_pending": item["points"][-1]["unclear"],
            "id": latest["id"], "merged": latest["id"] in data["highlights"]["merged"],
            "ref": latest["ref"], "status": latest["status"], "date": latest["date"],
            "history": [{k: pt[k] for k in ("date", "date_kind", "value", "unit", "facility", "report", "id")}
                        for pt in chosen], "method": latest["method"],
        })
    # 需留意的項目沿用首頁順序，確保各身體分區都有代表；其餘由新到舊。
    rank = {t["id"]: n for n, t in enumerate(data["highlights"]["attention"])}
    entries.sort(key=lambda i: i["date"], reverse=True)
    entries.sort(key=lambda i: (rank.get(i["id"], len(rank)), i["status"] not in ("H", "L", "A")))
    tasks = sorted([t for t in events if t["kind"] == "track" and not t["done"]], key=lambda t: t["due"] or "9999")
    info = {"generated": data["generated"], "items": entries, "reminders": data["highlights"]["reminder"],
            "pending": [t["title"] + (" · " + t["due"] if t["due"] else "") + "（" + (t["report_id"] or t["basis"]) + "）"
                        for t in tasks]}
    return Path(__file__).with_name("visit.html").read_text(encoding="utf-8").replace("/*VISIT*/null", safe_json(info))
