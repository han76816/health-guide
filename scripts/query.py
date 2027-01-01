"""在本機唯讀查詢正式報告。僅回傳指定欄位，不讀取原始檔、私人備註或待匯入資料。"""
import datetime as dt
import json

import report


def register(sub, h):
    s = sub.add_parser("query", help="唯讀查詢檢驗結果（預設最近 20 筆已確認資料）")
    s.add_argument("item", nargs="?", help="原名、標準名稱的關鍵字，或完整代碼、別名")
    s.add_argument("--report", help="完整報告編號")
    s.add_argument("--from", dest="start", help="起日 YYYY-MM-DD（含當天）")
    s.add_argument("--to", dest="end", help="迄日 YYYY-MM-DD（含當天）")
    s.add_argument("--review", choices=("confirmed", "unclear", "all"), default="confirmed",
                   help="已確認（預設）、待核對或全部")
    s.add_argument("--limit", type=int, default=20, help="最多顯示幾筆，預設 20")
    s.add_argument("--json", action="store_true", help="輸出 UTF-8 JSON")
    s.set_defaults(fn=lambda p, args: run(h, p, args))


def validate(h, args):
    for day in (args.start, args.end):
        if day is not None:
            try:
                if dt.date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            except ValueError:
                raise h.HealthError("日期需為有效的 YYYY-MM-DD。") from None
    if args.start and args.end and args.start > args.end:
        raise h.HealthError("起日不可晚於迄日。")
    if args.limit < 1:
        raise h.HealthError("顯示筆數必須大於 0。")
    if any(x is not None and not x.strip() for x in (args.item, args.report)):
        raise h.HealthError("項目或報告編號不可只填空白。")


FIELDS = ("report_id", "result_id", "source_page", "collected_time", "raw_name", "standard_name",
          "test_code", "specimen", "method", "value_raw", "unit_raw", "ref_raw", "flag_reported",
          "review_status")


def results(h, p, args):
    reports = {}
    for doc in h.read_csv(p.reports, h.REPORT_FIELDS):
        rid = doc["report_id"]
        if not rid or rid in reports:
            raise h.HealthError("報告編號空白或重複，請先核對正式資料。")
        reports[rid] = doc

    term = h.squash(args.item or "")
    codes = h.Catalog(p.catalog).index.get(h.norm_name(term), set()) if term else set()
    matches = []
    for row in h.read_csv(p.results, h.RESULT_FIELDS):
        rid = row["report_id"]
        if args.report and rid != args.report:
            continue
        if args.review != "all" and row["review_status"] != args.review:
            continue
        if term and not (term in h.squash(row["raw_name"]) or term in h.squash(row["standard_name"])
                         or term == h.squash(row["test_code"]) or row["test_code"] in codes):
            continue
        if rid not in reports:
            raise h.HealthError("檢驗結果找不到對應報告，請先核對正式資料。")
        doc = reports[rid]
        day = row["collected_date"] or doc["report_date"]
        if (args.start and day < args.start) or (args.end and (not day or day > args.end)):
            continue
        source = "collected" if row["collected_date"] else "report" if day else "unknown"
        confirmed = row["review_status"] == "confirmed"
        status = report.STATUS.get(report.status_of(h, row), "無法判斷") if confirmed else "待核對"
        matches.append({**{key: row[key] for key in FIELDS}, "date": day, "date_kind": source,
                        "facility": row["facility"] or doc["facility"], "doc_type": doc["doc_type"],
                        "status": status})
    matches.sort(key=lambda r: (r["date"], r["collected_time"], r["result_id"]), reverse=True)
    return matches


def text_line(r):
    label = {"collected": "採檢日", "report": "報告日", "unknown": "日期不明"}[r["date_kind"]]
    date = f"{label} {r['date']} {r['collected_time']}".strip()
    name = r["raw_name"]
    if r["standard_name"] and r["standard_name"] != name:
        name += f"（{r['standard_name']}）"
    value = f"{r['value_raw'] or '未記載'} {r['unit_raw']}".strip()
    return (f"{date}｜{r['facility'] or '院所未註明'}｜{r['report_id']} 第 {r['source_page']} 頁｜"
            f"{name} {value}｜參考 {r['ref_raw'] or '未註明'}｜{r['status']}｜"
            f"檢體 {r['specimen'] or '未註明'}｜方法 {r['method'] or '未註明'}")


def run(h, p, args):
    validate(h, args)
    matches = results(h, p, args)
    rows = matches[:args.limit]
    if args.json:
        print(json.dumps({"total": len(matches), "results": rows}, ensure_ascii=False))
    elif not rows:
        print("查無符合條件的資料。")
    else:
        print(f"符合 {len(matches)} 筆，顯示 {len(rows)} 筆（由新到舊）。")
        for row in rows:
            print(text_line(row))
