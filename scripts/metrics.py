"""個人指標 JSON v1。逐項存為既有事件，睡眠依起床日合併顯示。"""
import datetime as dt
import hashlib
import json
import math
import re

import care
import rhythm
import vault

PREFIX = "metrics-v1:"
DAY = dt.timedelta(days=1)
CLOCK = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"
SOURCE = r"^[A-Za-z0-9一-龥][A-Za-z0-9一-龥_.-]{0,63}$"
CUSTOM = r"^x_[a-z][a-z0-9_]{0,39}$"
UNIT = r"^[a-zA-Z0-9一-龥%°µ²³./_-]{1,16}$"
# 名稱、單位、型別。鍵名固定帶單位，不替來源做單位換算。
SLEEP = {
    "wake_time": ("當日起床", "", "clock"),
    "bedtime": ("當晚入睡", "", "clock"),
    "night_wakes": ("夜醒", "", "clocks"),
    "resleep": ("首次夜醒後再睡", "", "clock"),
    "next_wake_time": ("隔天起床", "", "clock"),
    "awake_min": ("整晚清醒", "分鐘", "integer"),
    "sleep_min": ("整晚睡眠", "分鐘", "integer"),
}
LIFE = {
    "steps": ("步數", "步", "integer"), "exercise_min": ("運動", "分鐘", "integer"),
    "nap_min": ("午睡", "分鐘", "integer"), "stress": ("壓力", "級", "integer"),
    "water_ml": ("飲水", "mL", "number"), "dinner_time": ("晚餐進食", "", "clock"),
}
HOME = {
    "weight_kg": ("體重", "kg", "number"), "body_fat_pct": ("體脂率", "%", "number"),
    "systolic_mmhg": ("收縮壓", "mmHg", "number"), "diastolic_mmhg": ("舒張壓", "mmHg", "number"),
    "heart_rate_bpm": ("心率", "bpm", "number"), "glucose_mg_dl": ("居家血糖", "mg/dL", "number"),
    "spo2_pct": ("血氧", "%", "number"), "temperature_c": ("體溫", "°C", "number"),
}
FIELDS = {**SLEEP, **LIFE, **HOME}


def field_specs():
    clock = dict(type="string", pattern=CLOCK)
    props = {}
    for key, (label, unit, kind) in FIELDS.items():
        if kind == "clock":
            spec = clock.copy()
        elif kind == "clocks":
            spec = dict(type="array", items=clock, minItems=1, uniqueItems=True)
        else:
            spec = dict(type=kind, minimum=0)
            if key == "stress":
                spec.update(minimum=1, maximum=5)
            elif key.endswith("_min"):
                spec.update(maximum=1440)
            elif key.endswith("_pct"):
                spec.update(maximum=100)
        props[key] = dict(spec, title=label, description=unit or "HH:MM")
    return props


SPECS = field_specs()


def schema():
    custom = dict(type="object", required=["value", "unit"], additionalProperties=False,
                  properties=dict(value=dict(type="number"), unit=dict(type="string", pattern=UNIT)))
    values = dict(type="object", minProperties=1, properties=SPECS,
                  patternProperties={CUSTOM: custom}, additionalProperties=False)
    no_sleep = {"not": {"anyOf": [{"required": [k]} for k in SLEEP]}}
    record = dict(type="object", required=["date", "metrics"], additionalProperties=False,
                  properties=dict(date=dict(type="string", format="date", pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"),
                                  time=dict(type="string", pattern=CLOCK), metrics=values),
                  dependencies={"time": {"properties": {"metrics": no_sleep}}})
    return dict(title="Health Agent 個人指標 v1", type="object", additionalProperties=False,
                **{"$schema": "http://json-schema.org/draft-07/schema#"},
                required=["version", "source", "records"],
                properties=dict(version=dict(const=1), source=dict(type="string", pattern=SOURCE),
                                records=dict(type="array", minItems=1, items=record)))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 有重複欄位")
    return obj


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def number(v):
    return type(v) is int or (type(v) is float and math.isfinite(v))


def describe(key, value):
    if matches(CUSTOM, key):
        require(isinstance(value, dict) and set(value) == {"value", "unit"} and
                number(value["value"]) and matches(UNIT, value["unit"]), f"{key} 需要數值 value 和單位 unit")
        return f"{key} {value['value']} {value['unit']}"
    require(key in FIELDS, f"未知指標 {key}，請查 metrics-schema")
    label, unit, kind = FIELDS[key]
    if kind == "clock":
        require(matches(CLOCK, value), f"{key} 請用 HH:MM")
    elif kind == "clocks":
        require(isinstance(value, list) and value and all(matches(CLOCK, v) for v in value)
                and len(set(value)) == len(value), "night_wakes 請依序填入不重複的 HH:MM 陣列")
        value = "、".join(value)
    else:
        spec = SPECS[key]
        require(number(value) and (kind != "integer" or type(value) is int)
                and spec["minimum"] <= value <= spec.get("maximum", math.inf), f"{key} 數值或格式不符")
    return f"{label} {value} {unit}".strip()


def observation(day, source, time, key, value):
    require(matches(SOURCE, source), "請提供不含個資的來源代號")
    require(isinstance(day, str) and rhythm.valid_date(day), "日期需為 YYYY-MM-DD，且不可晚於今天")
    require(time == "" or matches(CLOCK, time), "量測時間需為 HH:MM")
    require(not time or key not in SLEEP, "睡眠已有時間，請將有 time 的量測另列一筆")
    if key == "next_wake_time":
        day = (dt.date.fromisoformat(day) + DAY).isoformat()
        require(rhythm.valid_date(day), "隔天起床不可在未來")
        key = "wake_time"
    period = "當晚至隔天" if key in SLEEP and key != "wake_time" else time
    title = f"{period} {describe(key, value)} · {source}".strip()
    basis = PREFIX + json.dumps([source, time, key, value], ensure_ascii=False, sort_keys=True)
    row = dict.fromkeys(care.FIELDS, "")
    row.update(date=day, kind="life" if key in LIFE or key in SLEEP else "home", title=title, basis=basis)
    return (day, source, time, key), row


def incoming(raw):
    doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
    require(isinstance(doc, dict) and set(doc) == {"version", "source", "records"}
            and type(doc["version"]) is int and doc["version"] == 1, "需要 version 1、source、records")
    require(isinstance(doc["records"], list) and doc["records"], "records 至少一筆")
    for n, rec in enumerate(doc["records"], 1):
        try:
            require(isinstance(rec, dict) and set(rec) in ({"date", "metrics"}, {"date", "metrics", "time"})
                    and isinstance(rec["metrics"], dict) and rec["metrics"], "需要 date 和非空的 metrics")
            require("time" not in rec or matches(CLOCK, rec["time"]), "time 請用 HH:MM")
            for key, value in rec["metrics"].items():
                yield observation(rec["date"], doc["source"], rec.get("time", ""), key, value)
        except ValueError as exc:
            raise ValueError(f"第 {n} 筆：{exc}") from exc


def indexed(events):
    index = {}
    for event in events:
        if event["kind"] not in ("life", "home") or not event["basis"].startswith(PREFIX):
            continue
        parts = json.loads(event["basis"][len(PREFIX):], object_pairs_hook=unique_keys)
        require(isinstance(parts, list) and len(parts) == 4 and isinstance(parts[2], str), "指標格式損壞")
        key, row = observation(event["date"], *parts)
        require(key not in index and {**row, "id": event["id"]} == event, f"指標重複或內容不一致 {event['id']}")
        index[key] = event
    return index


def combined_sleep(rows, index):
    """僅在讀取時補上睡眠欄位。各來源仍可由事件編號追溯，不回寫 sleep.csv。"""
    nights = {r["wake_date"]: r.copy() for r in rows}
    wakes = {}
    changed = set()
    for (day, source, _, key), event in index.items():
        if key not in SLEEP:
            continue
        value = json.loads(event["basis"][len(PREFIX):])[3]
        date = dt.date.fromisoformat(day)
        wake = date if key == "wake_time" else date + DAY
        wd = wake.isoformat()
        if wd not in nights:
            nights[wd] = dict.fromkeys(rhythm.SLEEP_FIELDS, "")
            nights[wd].update(id=event["id"], wake_date=wd, dinner_date=(wake - DAY).isoformat(), source=source)
        r = nights[wd]
        if key == "night_wakes":
            require(wakes.setdefault(wd, value) == value, f"{wd} 夜醒來源有衝突")
            key, value = "first_wake", value[0]
        require(not r[key] or r[key] == str(value), f"{wd} 的 {key} 與另一來源衝突，沒有覆蓋")
        r[key] = str(value)
        changed.add(wd)
    for wd in changed:
        r = nights[wd]
        bed, end = r["bedtime"], r["wake_time"]
        times = list(wakes.get(wd, [r["first_wake"]] if r["first_wake"] else []))
        if r["resleep"]:
            times.insert(1, r["resleep"])
        sequence = [t for t in [bed, *times, end] if t]
        elapsed = sum(rhythm.span(a, b) for a, b in zip(sequence, sequence[1:]))
        require(elapsed < 1440 and len(set(sequence)) == len(sequence), f"{wd} 睡眠時間順序有誤")
        if bed and end:
            require(int(r["awake_min"] or 0) <= elapsed and int(r["sleep_min"] or 0) <= elapsed,
                    f"{wd} 時數超過入睡到起床的時間")
        # 尚未有起床日或缺乏起訖時間時，仍保留每個事件，不假設已完成一晚睡眠。
        if not rhythm.valid_date(wd) or not (bed or end):
            if not r["status"]:
                nights.pop(wd)
            elif r["status"] in ("missing", "pending"):
                nights[wd] = next(old for old in rows if old["wake_date"] == wd)
            continue
        if r["status"] not in rhythm.HAS_TIMES:
            r["status"] = "reported"
        errors = rhythm.check_sleep(r)
        require(not errors, f"{wd} " + "、".join(errors))
    return list(nights.values())


def sleep_view(h, rows, events):
    try:
        return combined_sleep(rows, indexed(events))
    except (ValueError, OverflowError, RecursionError) as exc:
        raise h.HealthError(f"個人指標：{exc}") from exc


def import_json(h, p, args):
    raw = vault.local(h, args.file).read_bytes()
    events = care.history(h, p)
    sleep = rhythm.load(h, p.sleep, rhythm.SLEEP_FIELDS)
    review = []
    added = 0
    try:
        index = indexed(events)
        for key, row in incoming(raw):
            old = index.get(key)
            if old:
                require(json.loads(old["basis"][len(PREFIX):]) == json.loads(row["basis"][len(PREFIX):]),
                        f"{key[0]} {key[2]} {key[3]} 同來源有不同值，請核對")
            else:
                row["id"] = f"E{len(events) + 1:04d}"
                index[key] = row
                events.append(row)
                added += 1
            review.append(f"{'重複' if old else '新增'} | {row['date']} | {row['title']}")
        combined_sleep(sleep, index)
    except (ValueError, OverflowError, RecursionError) as exc:
        raise h.HealthError(f"這份 JSON 未匯入：{exc}") from exc
    if len({e["id"] for e in events}) != len(events):
        raise h.HealthError("個人事件編號衝突，未匯入。")
    # 核對碼綁定來源原文、核對內容與既有資料。預覽不建表、不改原檔。
    data = json.dumps([review, events, sleep], sort_keys=True).encode()
    token = hashlib.sha256(raw + b"\0" + data).hexdigest()
    print("\n".join(review))
    print(f"新增 {added} 項，重複 {len(review) - added} 項。")
    if not args.user_confirmed:
        print(f"僅預覽，尚未寫入。核對碼 {token}")
        return
    if args.review != token:
        raise h.HealthError("核對碼缺少或資料已變動，請重新預覽並取得同意。")
    if not added:
        print("沒有新指標，未寫入。")
        return
    p.ensure()
    h.backup(p)
    h.write_csv(p.data / "events.csv", care.FIELDS, events)
    print(f"已匯入 {added} 項。")
    h.refresh(p)


def register(sub, h):
    s = sub.add_parser("metrics-schema", help="列出個人指標 JSON v1 格式與單位")
    s.set_defaults(fn=lambda p, a: print(json.dumps(schema(), ensure_ascii=False, indent=2)))
    s = sub.add_parser("import-json", help="核對一份個人指標 JSON，預設只預覽")
    s.add_argument("file", help="本機 UTF-8 JSON 檔案")
    s.add_argument("--review", help="此次預覽的核對碼")
    s.add_argument("--user-confirmed", action="store_true")
    s.set_defaults(fn=lambda p, a: import_json(h, p, a))
