"""檯燈日誌只讀預覽。核對後才把完整夜晚併入既有睡眠表。"""
import csv
import datetime as dt
import hashlib
import io
import json
from pathlib import Path

import care
import rhythm

OFF, ON = "關閉檯燈", "打開檯燈"
SOURCE = "檯燈估算"
DAY = dt.timedelta(days=1)


def source_path(p):
    # 選配功能：在 config/local.json 用 sleeplog 指定日誌路徑，沒指定就讀專案資料夾。
    custom = rhythm.local_settings(p).get("sleeplog")
    return Path(custom).expanduser() if custom else p.root / "sleeplog.csv"


def parse(raw):
    groups = {}
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    for fields in reader:
        if not any(f.strip() for f in fields):
            continue
        try:
            stamp, action = (f.strip() for f in fields)
            pattern = "%Y-%m-%d %H:%M" + (":%S" if stamp.count(":") == 2 else "")
            t = dt.datetime.strptime(stamp.replace("/", "-"), pattern)
            if action not in (OFF, ON):
                raise ValueError
        except ValueError:
            raise ValueError(f"第 {reader.line_num} 行時間或開關格式有誤，整份暫停。") from None
        if 12 <= t.hour < 18:
            continue
        day = t.date() + DAY if t.hour >= 18 else t.date()
        groups.setdefault(day, []).append((t, action, reader.line_num, stamp))
    return groups


def estimate(day, entries, now):
    entries = sorted(entries, key=lambda x: (x[0], x[2]))
    # 午夜前最後一次關燈後若仍亮著，改從凌晨關燈起算。
    evening = [e for e in entries if e[0].date() < day]
    morning = entries[len(evening):]
    if morning and evening:
        if evening[-1][1] == ON and morning[0][1] == OFF:
            entries = morning
        elif evening[-1][1] == OFF and (len(evening) == 1 or evening[-2][1] == ON):
            entries = evening[-1:] + morning
    trace = " → ".join(f"#{n} {stamp} {a}" for _, a, n, stamp in entries)
    times = [e[0].replace(second=0) for e in entries]
    if [e[1] for e in entries] != [OFF, ON] * (len(entries) // 2):
        return None, trace, "待核對 · 缺筆或順序不符"
    if any(a >= b for a, b in zip(times, times[1:])):
        return None, trace, "待核對 · 同分鐘或重複開關"
    if entries[-1][0] > now or times[-1].date() != day:
        return None, trace, "待核對 · 尚無有效的早晨起床時間"
    bed, up = times[0], times[-1]
    intervals = list(zip(times[1:-1:2], times[2:-1:2]))
    minute = dt.timedelta(minutes=1)
    awake = sum((b - a) // minute for a, b in intervals)
    sleep = (up - bed) // minute - awake
    detail = f"夜醒 {len(intervals)} 次" + "".join(
        f" ／ {a:%H:%M}–{b:%H:%M}（{(b-a)//minute} 分）" for a, b in intervals)
    row = dict(bedtime=f"{bed:%H:%M}", wake_time=f"{up:%H:%M}",
               first_wake=f"{times[1]:%H:%M}" if intervals else "",
               resleep=f"{times[2]:%H:%M}" if intervals else "")
    row.update(wake_date=day.isoformat(), dinner_date=(day - DAY).isoformat(),
               awake_min=str(awake), sleep_min=str(sleep), source=SOURCE, status="estimated",
               note=f"{detail}｜sleeplog.csv · {trace}")
    return row, trace, ""


def review(h, p):
    raw = source_path(p).read_bytes()
    groups = parse(raw)
    rows = rhythm.load(h, p.sleep, rhythm.SLEEP_FIELDS)
    events = care.history(h, p)
    existing = {r["wake_date"]: r for r in rows}
    if len(existing) != len(rows):
        raise h.HealthError("睡眠起床日重複，請先核對。")
    incoming, lines = [], []
    now = dt.datetime.now()
    for day in sorted(groups, reverse=True):
        row, trace, state = estimate(day, groups[day], now)
        date = day.isoformat()
        if row:
            detail = row["note"].split("｜")[0]
            old = existing.get(date)
            if old and old["status"] in rhythm.HAS_TIMES:
                same = all(old[k] == row[k] for k in (*rhythm.TIME_FIELDS, "sleep_min", "awake_min"))
                if old["source"] == SOURCE:
                    same = same and old["note"].split("｜")[0] == detail
                state = "已有相同時間" if same else "與既有紀錄不同 · 不覆蓋"
            else:
                state = "可補登" if old else "可新增"
                if old:
                    row = {**old, **row, "note": " · ".join(filter(None, [row["note"], old["note"]]))}
                incoming.append(row)
            state += f" · 睡眠約 {rhythm.hm(int(row['sleep_min']))} · {detail} · 共 {row['awake_min']} 分"
        lines.append(f"{date}｜{state}｜{trace}")
    before = json.dumps(rows, sort_keys=True)
    rhythm.merge_sleep(rows, incoming)
    rhythm.validate_all(h, rows, [], events)
    digest = json.dumps([before, lines, rows, events], sort_keys=True).encode()
    token = hashlib.sha256(raw + b"\0" + digest).hexdigest()
    return lines, rows, len(incoming), token


def run(h, p, args):
    try:
        lines, rows, count, token = review(h, p)
    except (ValueError, csv.Error) as exc:
        raise h.HealthError(f"無法讀取 sleeplog.csv，請核對 UTF-8 格式。{exc}") from exc
    print("\n".join(lines) or "沒有夜間開關紀錄。")
    print(f"可匯入 {count} 晚。")
    if not args.user_confirmed:
        print(f"僅預覽，未寫入。核對碼 {token}")
        return
    if args.review != token:
        raise h.HealthError("核對碼缺少或內容已改變，請重新核對並取得同意。")
    if count:
        p.ensure()
        h.backup(p)
        h.write_csv(p.sleep, rhythm.SLEEP_FIELDS, rows)
        print(f"已匯入 {count} 晚。")
        h.refresh(p)


def register(sub, h):
    s = sub.add_parser("sleep-lights", help="核對檯燈日誌 sleeplog.csv（選配），預設只讀")
    s.add_argument("--review")
    s.add_argument("--user-confirmed", action="store_true")
    s.set_defaults(fn=lambda p, a: run(h, p, a))


def dashboard(h, p, observation):
    try:
        lines, _, count, _ = review(h, p)
        message = f"可匯入 {count} 晚" if lines else "沒有夜間紀錄"
    except FileNotFoundError:
        lines, message = [], "找不到 sleeplog.csv"
    except (OSError, ValueError, csv.Error, h.HealthError) as exc:
        lines, message = [], f"暫停匯入，請核對來源或既有資料。{exc}"
    keys = ("wake_date", *rhythm.TIME_FIELDS, "awake_min", "sleep_min", "source", "id", "status")
    nights = rhythm.nights(observation["rows"]) if observation else []
    return dict(message=message, preview=lines,
                nights=[dict({k: r[k] for k in keys},
                             intervals=r["note"].split("｜")[0] if r["source"] == SOURCE else "")
                        for r in reversed(nights)])

