"""睡眠與用藥：全部使用虛構資料，在暫存資料夾執行。"""
import datetime as dt
import sys
from pathlib import Path

from test_health import Base, h
import care
import rhythm

TODAY = dt.date(2024, 3, 20)


def night(wake, **kw):
    r = dict.fromkeys(rhythm.SLEEP_FIELDS, "")
    day = dt.date.fromisoformat(wake) - dt.timedelta(days=1)
    r.update(wake_date=wake, dinner_date=day.isoformat(), status="reported", source="test",
             bedtime="23:00", first_wake="02:00", resleep="03:00", wake_time="07:00",
             awake_min="60", sleep_min="420")
    r.update(kw)
    return r


class RhythmTest(Base):
    def stage(self, name, sleep=(), meds=(), events=()):
        folder = self.p.staging / name
        folder.mkdir(parents=True)
        if sleep:
            h.write_csv(folder / "sleep.csv", rhythm.SLEEP_FIELDS, list(sleep))
        if meds:
            h.write_csv(folder / "medication.csv", rhythm.MED_FIELDS, list(meds))
        if events:
            h.write_csv(folder / "events.csv", care.FIELDS, list(events))

    def sleeps(self):
        return h.read_csv(self.p.sleep, rhythm.SLEEP_FIELDS)

    def test_span_crosses_midnight_and_check(self):
        self.assertEqual(rhythm.span("23:30", "07:20"), 470)
        self.assertEqual(rhythm.span("00:30", "03:00"), 150)
        self.assertEqual(rhythm.check_sleep(night("2024-03-10")), [])
        bad = rhythm.check_sleep(night("2024-03-10", sleep_min="500"))
        self.assertTrue(any("不符" in x for x in bad))
        self.assertTrue(rhythm.check_sleep(night("2024-03-10", dinner_date="2024-03-08")))
        self.assertTrue(rhythm.check_sleep(night("2024-03-10", status="missing")))  # 沒回報卻有時間
        self.assertTrue(rhythm.check_sleep(night("2024-03-10", first_wake="08:00")))  # 夜醒晚於起床

    def test_import_requires_confirmation_and_dedupes(self):
        self.stage("batch", sleep=[night("2024-03-10"), night("2024-03-11", bedtime="22:30", sleep_min="")],
                   meds=[dict(item="虛構藥", record="prescription", source="photo_ocr", status="pending_check")])
        code, out = self.run_cmd("sleep-import", "batch")
        self.assertEqual(code, 0, out)
        self.assertIn("尚未寫入", out)
        self.assertFalse(self.p.sleep.exists())
        code, out = self.run_cmd("sleep-import", "batch", "--user-confirmed")
        self.assertEqual(code, 0, out)
        rows = self.sleeps()
        self.assertEqual([r["id"] for r in rows], ["S0001", "S0002"])
        self.assertEqual(rows[1]["sleep_min"], str(rhythm.span("22:30", "07:00") - 60))  # 由時間推算
        self.assertTrue((self.p.done / "batch").is_dir())
        # 再匯入同樣內容：全部去重，不重複寫入
        self.stage("again", sleep=[night("2024-03-10")])
        code, out = self.run_cmd("sleep-import", "again", "--user-confirmed")
        self.assertIn("去重 1", out)
        self.assertEqual(len(self.sleeps()), 2)

    def test_conflict_not_overwritten_and_pending_filled(self):
        pending = night("2024-03-12", status="pending", bedtime="", first_wake="", resleep="", wake_time="",
                        awake_min="", sleep_min="")
        self.stage("one", sleep=[night("2024-03-10"), pending])
        self.assertEqual(self.run_cmd("sleep-import", "one", "--user-confirmed")[0], 0)
        self.stage("two", sleep=[night("2024-03-10", awake_min="90", sleep_min="330"), night("2024-03-12")])
        code, out = self.run_cmd("sleep-import", "two", "--user-confirmed")
        self.assertEqual(code, 0, out)
        self.assertIn("未覆蓋：2024-03-10", out)
        by = {r["wake_date"]: r for r in self.sleeps()}
        self.assertEqual(by["2024-03-10"]["awake_min"], "60")      # 衝突的不覆蓋
        self.assertEqual(by["2024-03-12"]["status"], "reported")   # 待回報的被補上

    def test_invalid_import_writes_nothing(self):
        self.stage("bad", sleep=[night("2024-03-10"), night("2024-03-11", stress="9")])
        code, out = self.run_cmd("sleep-import", "bad", "--user-confirmed")
        self.assertNotEqual(code, 0)
        self.assertFalse(self.p.sleep.exists())
        self.assertTrue((self.p.staging / "bad").is_dir())

    def test_sleep_add_and_fix(self):
        args = ("sleep-add", "2024-03-15", "--bedtime", "23:30", "--first-wake", "02:30", "--wake-time", "07:30",
                "--awake-min", "30", "--stress", "4", "--nap", "0", "--habit-a")
        self.assertEqual(self.run_cmd(*args)[0], 0)
        row = self.sleeps()[0]
        self.assertEqual((row["dinner_date"], row["sleep_min"], row["habit_a"], row["habit_b"]), ("2024-03-14", "450", "yes", ""))
        self.assertNotEqual(self.run_cmd(*args, "--note", "不同")[0], 0)   # 已有回報且內容不同
        with self.assertRaises(SystemExit):  # 缺少 --reason，argparse 直接拒絕
            self.run_cmd("sleep-fix", "2024-03-15", "--set", "stress=3")
        code, out = self.run_cmd("sleep-fix", "2024-03-15", "--set", "stress=3", "--reason", "記錯")
        self.assertEqual(code, 0, out)
        row = self.sleeps()[0]
        self.assertEqual(row["stress"], "3")
        self.assertIn("記錯", row["note"])
        self.assertNotEqual(self.run_cmd("sleep-fix", "2024-03-15", "--set", "wake_date=2024-03-16", "--reason", "x")[0], 0)

    def test_missing_night_has_no_times(self):
        self.assertEqual(self.run_cmd("sleep-add", "2024-03-16", "--status", "missing")[0], 0)
        self.assertNotEqual(self.run_cmd("sleep-add", "2024-03-17", "--status", "missing", "--bedtime", "23:00")[0], 0)

    def test_med_add_keeps_status_and_verify_covers_new_files(self):
        code, out = self.run_cmd("med-add", "虛構藥", "--record", "prescription", "--source", "photo_ocr",
                                 "--dose", "每日1次", "--note", "規格待核對")
        self.assertEqual(code, 0, out)
        self.assertEqual(h.read_csv(self.p.meds, rhythm.MED_FIELDS)[0]["status"], "pending_check")
        self.assertNotEqual(self.run_cmd("med-add", "虛構藥", "--record", "prescription", "--source", "photo_ocr",
                                         "--note", "不同")[0], 0)
        self.assertEqual(self.run_cmd("verify")[0], 0)
        rows = h.read_csv(self.p.meds, rhythm.MED_FIELDS)
        rows[0]["status"] = "亂寫"
        h.write_csv(self.p.meds, rhythm.MED_FIELDS, rows)
        self.assertNotEqual(self.run_cmd("verify")[0], 0)

    def test_backup_and_version_include_new_files(self):
        self.run_cmd("sleep-add", "2024-03-15", "--bedtime", "23:00", "--wake-time", "07:00")
        before = care.version(h, self.p)
        self.run_cmd("sleep-add", "2024-03-16", "--status", "missing")
        self.assertNotEqual(before, care.version(h, self.p))
        self.assertTrue(any((d / "sleep.csv").exists() for d in self.p.backups.iterdir()))

    def test_analysis_alerts_and_no_diagnosis(self):
        rows = [night(f"2024-03-{d:02d}", sleep_min="330", awake_min="90", first_wake="02:00", wake_time="06:30",
                      stress="4") for d in (14, 15, 16, 17, 18)]
        rows.append(night("2024-03-19", status="missing", bedtime="", first_wake="", resleep="", wake_time="",
                          awake_min="", sleep_min=""))
        rows.append(night("2024-03-20", status="pending", bedtime="", first_wake="", resleep="", wake_time="",
                          awake_min="", sleep_min=""))
        meds = [dict.fromkeys(rhythm.MED_FIELDS, "") | dict(
            id="M0001", item="範例藥", record="prescription", source="photo_ocr",
            status="pending_check", start="2024-03-10")]
        notes, asks, _ = rhythm.alerts(rows, meds, [], TODAY, rhythm.RULES)
        joined = "\n".join(notes + asks)
        self.assertIn("少於 6:00", joined)
        self.assertIn("沒有回報：2024-03-19", joined)
        self.assertIn("尚待回報", joined)
        self.assertIn("對照藥袋", joined)
        for word in ("確診", "停藥", "減量", "診斷為"):
            self.assertNotIn(word, joined)

    def test_stale_gap_alert_and_group_floor(self):
        rows = [night("2024-03-01"), night("2024-03-02", stress="4")]
        notes, _, _ = rhythm.alerts(rows, [], [], TODAY, rhythm.RULES)
        self.assertTrue(any("天沒有睡眠回報" in x for x in notes))
        table = "\n".join(rhythm.group_table(rhythm.nights(rows), 5))
        self.assertIn("資料不足", table)

    def test_report_file_built_and_alert_rules_override(self):
        self.run_cmd("sleep-add", "2024-03-15", "--bedtime", "23:00", "--wake-time", "07:00", "--awake-min", "30")
        text = (self.p.output / "睡眠與用藥觀察.md").read_text(encoding="utf-8")
        self.assertIn("不是診斷", text)
        (self.tmp / "config" / "alert_rules.json").write_text('{"short_min": 300}', encoding="utf-8")
        self.assertEqual(rhythm.rules(self.p)["short_min"], 300)
        (self.tmp / "config" / "alert_rules.json").write_text('{"nope": 1}', encoding="utf-8")
        with self.assertRaises(ValueError):
            rhythm.rules(self.p)
        self.assertNotEqual(self.run_cmd("alerts")[0], 0)  # 設定檔壞掉時給明確錯誤
        (self.tmp / "config" / "alert_rules.json").unlink()
        code, out = self.run_cmd("alerts")
        self.assertEqual(code, 0, out)
        self.assertIn("觀察提醒", out)


class LinkageTest(Base):
    def seed_labs(self, tsh_flags=("H", "H", "H")):
        import linkage
        reports, results = [], []
        for i, flag in enumerate(tsh_flags):
            rid = f"R2024020{i + 1}-01"
            day = f"2024-02-0{i + 1}"
            reports.append(dict(report_id=rid, doc_type="lab", report_date=day, facility="虛構醫院", imported_at="", notes=""))
            r = dict.fromkeys(h.RESULT_FIELDS, "")
            r.update(result_id=rid + "-001", report_id=rid, source_page="1", collected_date=day, facility="虛構醫院",
                     raw_name="ALT", standard_name="ALT", value_raw="99", unit="U/L", unit_raw="U/L",
                     ref_raw="0-40", flag_computed=flag, review_status="")
            results.append(r)
        h.write_csv(self.p.reports, h.REPORT_FIELDS, reports)
        h.write_csv(self.p.results, h.RESULT_FIELDS, results)
        return linkage

    def test_optional_sleep_clues_and_med_reminders_come_from_settings(self):
        linkage = self.seed_labs()
        series = linkage.lab_series(h, self.p)
        rows = [night("2024-02-02", id="S0001", dinner="測試晚餐")]
        keywords = {"血脂與肝酵素": ["範例藥"]}
        meds = [dict(item="範例藥", status="confirmed", start="", until="", record="history")]
        self.assertEqual(linkage.build(series, rows, meds, keywords)[0]["clue"], "")
        topic = linkage.build(series, rows, meds, keywords, {"血脂與肝酵素": "dinner"})[0]
        self.assertEqual(topic["clue"], "有 1 晚記錄晚餐內容。")
        self.assertIn("睡眠／生活線索：", "\n".join(linkage.md([topic], [])))
        self.assertEqual(rhythm.med_reminders(meds, {"範例": "虛構提問？"}), ["虛構提問？"])
        self.assertEqual(rhythm.med_reminders(meds, None), [])

    def test_first_wake_band_is_off_until_set(self):
        import linkage
        rows = [night("2024-02-02", id="S0001")]   # 23:00 入睡、02:00 第一次醒
        self.assertNotIn("內醒來", linkage.sleep_clue("night_waking", rows))
        rule = rhythm.RULES | {"wake_gap_from": 150, "wake_gap_to": 200}
        self.assertIn("1 晚在入睡後 2:30–3:20 內醒來", linkage.sleep_clue("night_waking", rows, rule))
        rows = [night("2024-03-19", awake_min="10"), night("2024-03-20", awake_min="10")]
        self.assertEqual(rhythm.alerts(rows, [], [], TODAY, rhythm.RULES)[1], [])
        self.assertEqual(len(rhythm.alerts(rows, [], [], TODAY, rule)[1]), 1)

    def test_old_sleep_header_is_renamed_without_touching_rows(self):
        head = ",".join(rhythm.SLEEP_FIELDS).replace("habit_a", "old_a").replace("habit_b", "old_b")
        body = ",".join("yes" if f == "habit_a" else "" for f in rhythm.SLEEP_FIELDS) + "\r\n"
        self.p.sleep.parent.mkdir(parents=True, exist_ok=True)
        self.p.sleep.write_bytes(("\ufeff" + head + "\r\n" + body).encode("utf-8"))
        args = ("sleep-rename-columns", "--map", "old_a=habit_a", "--map", "old_b=habit_b")
        self.run_cmd(*args)
        once = self.p.sleep.read_bytes()
        self.run_cmd(*args)
        self.assertEqual(self.p.sleep.read_bytes(), once)
        self.assertEqual(once.split(b"\r\n", 1)[1], body.encode())
        self.assertEqual(rhythm.load(h, self.p.sleep, rhythm.SLEEP_FIELDS)[0]["habit_a"], "yes")
        self.assertEqual(len(list(self.p.backups.glob("sleep-before-rename-*.csv"))), 1)

    def test_persistent_needs_same_direction_and_unit(self):
        linkage = self.seed_labs()
        series = linkage.lab_series(h, self.p)
        self.assertEqual(len(linkage.persistent(series, rhythm.RULES)), 1)
        series = self.seed_labs(("H", "N", "H")).lab_series(h, self.p)
        self.assertEqual(linkage.persistent(series, rhythm.RULES), [])
        series = self.seed_labs().lab_series(h, self.p)
        series["ALT"][1]["unit"] = "IU/L"          # 單位不同不當作連續
        self.assertEqual(linkage.persistent(series, rhythm.RULES), [])

    def test_timeline_distinguishes_sleep_dinner_and_undated_prescription(self):
        row = night("2024-02-02", id="S0001", dinner="測試晚餐", status="estimated")
        med = dict(item="範例", start="", until="", id="M0001", status="pending_check", record="prescription")
        entries = list(rhythm.timeline_rows(dict(rows=[row], meds=[med])))
        self.assertEqual([e[0] for e in entries], ["2024-02-02", "2024-02-01", ""])
        self.assertIn("含估算", entries[0][3])
        self.assertIn("待核對", entries[2][3])
        self.assertIn("處方", entries[2][3])

    def test_cross_section_has_no_unrecorded_events_or_mixed_methods(self):
        linkage = self.seed_labs()
        series = linkage.lab_series(h, self.p)
        last = series["ALT"][-1]
        last["basis"]["檢驗方法"] = "新方法"
        self.assertFalse(linkage.persistent(series, rhythm.RULES))
        topic = linkage.build({"ALT": [last]}, [], [])[0]
        self.assertFalse(topic["meds"])
        self.assertIn("虛構醫院", topic["lines"][0]["date"])

    def test_windows_do_not_double_count_a_report_on_the_same_day(self):
        linkage = self.seed_labs()
        series = linkage.lab_series(h, self.p)
        point = series["ALT"][0]
        series["其他"] = [dict(point, kind="報告"), dict(point, date="2024-02-04")]
        windows = linkage.windows(series, [night("2024-02-01")], [])
        self.assertEqual([w["date"] for w in windows if w["rid"] == point["rid"]],
                         ["2024-02-01", "2024-02-04"])
        self.assertEqual(windows[0]["kind"], "採檢日／報告")
        self.assertEqual(point["kind"], "採檢")

    def test_windows_only_cover_sleep_period_and_flag_missing_start(self):
        linkage = self.seed_labs()
        rows = [night("2024-02-0%d" % d) for d in (1, 2, 3)]
        meds = [dict.fromkeys(rhythm.MED_FIELDS, "") | dict(item="虛構藥", record="reported_use", start="2024-02-02", status="confirmed"),
                dict.fromkeys(rhythm.MED_FIELDS, "") | dict(item="沒日期藥", record="reported_use", status="confirmed")]
        wins = linkage.windows(linkage.lab_series(h, self.p), rows, meds)
        self.assertEqual([w["rid"] for w in wins], ["R20240201-01", "R20240202-01", "R20240203-01"])
        self.assertEqual(wins[0]["meds"], "—")                # 起始日在報告之後，不算當時用藥
        self.assertEqual(wins[2]["meds"], "虛構藥")
        self.assertEqual(wins[2]["no_start"], 1)
        self.assertEqual(linkage.windows(linkage.lab_series(h, self.p), [night("2024-03-01")], meds)[0:0], [])
        self.assertEqual(linkage.windows(linkage.lab_series(h, self.p), [night("2024-03-01")], meds), [])

    def test_report_and_dashboard_have_cross_section_without_cause_words(self):
        self.seed_labs()
        self.run_cmd("sleep-add", "2024-02-03", "--bedtime", "23:00", "--wake-time", "07:00", "--awake-min", "60")
        (self.p.root / "config").mkdir(exist_ok=True)
        (self.p.root / "config" / "local.json").write_text(
            '{"med_keywords": {"血脂與肝酵素": ["範例藥"]}}', encoding="utf-8")
        self.run_cmd("med-add", "範例藥", "--record", "prescription", "--source", "photo_ocr", "--start", "2024-02-02")
        text = (self.p.output / "睡眠與用藥觀察.md").read_text(encoding="utf-8")
        self.assertIn("報告數據與睡眠、用藥的對照", text)
        self.assertIn("血脂與肝酵素", text)
        self.assertIn("範例藥（待核對）", text)
        for word in ("導致", "造成", "引起", "證明", "診斷為", "建議停藥", "建議減量"):
            self.assertNotIn(word, text)
        page = (self.p.output / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("睡眠與用藥觀察", page)
        self.assertEqual(page.count("<details"), page.count("</details>"))

    def test_html_escapes_user_text(self):
        self.run_cmd("sleep-add", "2024-02-03", "--bedtime", "23:00", "--wake-time", "07:00", "--awake-min", "60",
                     "--dinner", "<script>x</script>")
        self.run_cmd("med-add", "<b>藥</b>", "--record", "prescription", "--source", "self", "--note", "<i>x</i>")
        page = (self.p.output / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn("<b>藥</b>", page)
