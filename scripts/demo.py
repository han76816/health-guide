"""建立虛構示範資料。只寫到專案的 demo/（不進 Git），不碰正式資料。

py scripts/demo.py          建立資料與儀表板
py scripts/demo.py --serve  建立後開啟示範網站（連接埠 8792）
"""
import contextlib
import io
import shutil
import sys

import health as h

DEMO = h.Path(__file__).resolve().parents[1] / "demo"
FACILITY = "示範醫院"
# 名稱、單位、參考區間、三次虛構數值
ITEMS = [
    ("空腹血糖", "mg/dL", "70-99", ("96", "103", "108")),
    ("總膽固醇", "mg/dL", "0-200", ("214", "205", "192")),
    ("ALT", "U/L", "0-40", ("31", "28", "33")),
    ("肌酸酐", "mg/dL", "0.7-1.3", ("0.9", "1.0", "0.9")),
]
DATES = ("2023-03-06", "2024-03-11", "2025-03-10")


def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = h.main(["--root", str(DEMO), *args])
    if code:
        raise SystemExit(f"示範資料建立失敗（{' '.join(args)}）：\n{out.getvalue()}")
    return out.getvalue()


def add_report(index, day):
    p = h.Paths(DEMO)
    name = f"demo{index + 1}.txt"
    (p.inbox / name).write_text(f"虛構示範報告 {day}\n", encoding="utf-8")
    rid = run("stage", name, "--date", day, "--facility", FACILITY).split()[1].split("，")[0]
    rows = []
    for label, unit, ref, values in ITEMS:
        r = dict.fromkeys(h.RESULT_FIELDS, "")
        r.update(source_page="1", collected_date=day, facility=FACILITY, raw_name=label,
                 value_raw=values[index], unit_raw=unit, ref_raw=ref)
        rows.append(r)
    folder = p.staging / rid
    h.write_csv(folder / "results.csv", h.RESULT_FIELDS, rows)
    h.write_csv(folder / "second_read.csv", h.SECOND_FIELDS, [{c: r[c] for c in h.SECOND_FIELDS} for r in rows])
    run("check", rid)
    run("commit", rid, "--user-confirmed")


def build():
    if DEMO.exists():
        print("demo/ 已存在，沿用原有內容。要重建請先自行移除該資料夾。")
        return
    (DEMO / "config").mkdir(parents=True)
    shutil.copy(DEMO.parent / "config" / "test_catalog.csv", DEMO / "config")
    run("build")
    for index, day in enumerate(DATES):
        add_report(index, day)
    for day, bed, wake, awake in (("2025-03-08", "23:30", "07:00", "20"), ("2025-03-09", "00:10", "07:10", "45"),
                                  ("2025-03-10", "23:00", "06:30", "10")):
        run("sleep-add", day, "--bedtime", bed, "--wake-time", wake, "--awake-min", awake)
    run("track", "回診時詢問空腹血糖是否需要追蹤", "--basis", "自己安排", "--due", "2027-03-01")
    run("verify")
    print(f"已建立虛構示範資料。用瀏覽器開啟 {DEMO / 'output' / 'dashboard.html'}")


if __name__ == "__main__":
    build()
    if "--serve" in sys.argv:
        import desktop
        desktop.launch(port=8792, root=DEMO)
