"""全部使用虛構資料，並在暫存資料夾執行，不會碰到真實健康資料。

執行：py -m unittest discover -s tests
"""
import datetime as dt
import contextlib
import io
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import health as h  # noqa: E402
import report  # noqa: E402


def row(name, value, unit="", ref="", flag="", **kw):
    r = dict.fromkeys(h.RESULT_FIELDS, "")
    r.update(source_page="1", collected_date="2024-03-10", facility="虛構醫院", raw_name=name, value_raw=value,
             unit_raw=unit, ref_raw=ref, flag_reported=flag)
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="health-test-"))
        self.addCleanup(self.cleanup)
        (self.tmp / "config").mkdir()
        shutil.copy(ROOT / "config" / "test_catalog.csv", self.tmp / "config")
        self.p = h.Paths(self.tmp)
        self.p.ensure()

    def cleanup(self):
        for f in self.tmp.rglob("*"):
            if f.is_file():
                f.chmod(stat.S_IWRITE)
        shutil.rmtree(self.tmp)

    def run_cmd(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = h.main(["--root", str(self.tmp), *args])
        return code, out.getvalue()

    def stage(self, rows, content=b"fake-image-1", name="a.jpg", second=None, date="2024-03-10"):
        (self.p.inbox / name).write_bytes(content)
        code, out = self.run_cmd("stage", name, "--date", date, "--facility", "虛構醫院")
        self.assertEqual(code, 0, out)
        rid = out.split()[1].split("，")[0]
        self.write(rid, rows, second)
        return rid

    def write(self, rid, rows, second=None):
        folder = self.p.staging / rid
        h.write_csv(folder / "results.csv", h.RESULT_FIELDS, rows)
        second = rows if second is None else second
        h.write_csv(folder / "second_read.csv", h.SECOND_FIELDS, [{c: r[c] for c in h.SECOND_FIELDS} for r in second])

    def results(self):
        return h.read_csv(self.p.results, h.RESULT_FIELDS)

    def import_ok(self, rows, **kw):
        rid = self.stage(rows, **kw)
        code, out = self.run_cmd("check", rid)
        self.assertEqual(code, 0, out)
        code, out = self.run_cmd("commit", rid, "--user-confirmed")
        self.assertEqual(code, 0, out)
        return rid


class ParsingTest(unittest.TestCase):
    def test_value(self):
        for raw, want in {"45": ("", "45"), "<0.5": ("<", "0.5"), "≧60": (">=", "60"), "1,234": ("", "1234"),
                          "5.10": ("", "5.10"), "陰性": ("", ""), "1+": ("", ""), "0-2": ("", ""), "5.6 H": ("", "")}.items():
            self.assertEqual(h.parse_value(raw), want, raw)

    def test_ref(self):
        self.assertEqual(h.parse_ref("3.5～5.1"), ("3.5", True, "5.1", True))
        self.assertEqual(h.parse_ref("< 200 mg/dL", "mg/dL"), ("", True, "200", False))
        self.assertEqual(h.parse_ref("(0-40)"), ("0", True, "40", True))
        self.assertIsNone(h.parse_ref("男:13-17 女:12-16"))

    def test_unit_only_unifies_spelling(self):
        self.assertEqual(h.norm_unit("×10³/µL"), ("10^3/uL", True))
        self.assertEqual(h.norm_unit("mg/dl"), ("mg/dL", True))
        self.assertEqual(h.norm_unit("103/uL"), ("103/uL", False))  # 上標看漏，不可自行當成 10^3
        self.assertNotEqual(h.norm_unit("mg/L"), h.norm_unit("mg/dL"))

    def test_flag(self):
        def flag(value, ref):
            r = row("X", value, ref=ref)
            r["comparator"], r["value_num"] = h.parse_value(value)
            return h.compute_flag(r)
        for value, ref, want in [("45", "0-40", "H"), ("40", "0-40", "N"), ("5", "<5", "H"), ("5", "≤5", "N"),
                                 ("3", "4-10", "L"), ("<0.5", "<5", "N"), ("<0.5", "0.4-5", ""), (">100", "0-40", "H"),
                                 (">60", ">60", "N"), ("陰性", "陰性", "N"), ("2+", "(-)", "A"), ("±", "(-)", ""),
                                 ("45", "", "")]:
            self.assertEqual(flag(value, ref), want, (value, ref))


class CatalogTest(unittest.TestCase):
    def test_chinese_and_english_name_side_by_side(self):
        c = h.Catalog(ROOT / "config" / "test_catalog.csv")
        self.assertEqual(c.match("血紅素 HGB"), c.match("HGB"))
        self.assertEqual(c.match("血紅素 ALT"), ("", []))

    def setUp(self):
        self.c = h.Catalog(ROOT / "config" / "test_catalog.csv")

    def test_every_alias_resolves(self):
        for code, r in self.c.rows.items():
            for alias in r["aliases"].split("|"):
                for unit in r["units"]:
                    if unit:
                        self.assertTrue(h.norm_unit(unit) == (unit, True), unit)
                self.assertEqual(self.c.match(alias, r["specimen"], r["units"][0])[0], code, alias)

    def test_ambiguous_is_not_guessed(self):
        self.assertEqual(self.c.match("GPT(ALT)")[0], "ALT")
        self.assertEqual(self.c.match("Glucose(AC)")[0], "GLU_AC")
        self.assertEqual(self.c.match("Glucose(隨機)")[0], "")
        self.assertEqual(self.c.match("Creatinine", "", "mg/dL"), ("", ["CREA", "U_CREA"]))
        self.assertEqual(self.c.match("Creatinine", "Urine", "mg/dL")[0], "U_CREA")


class WorkflowTest(Base):
    GOOD = [("GPT(ALT)", "45", "U/L", "0-40", "H"), ("CRP", "<0.5", "mg/L", "<5", ""),
            ("自訂新項目", "陰性", "", "陰性", "")]

    def good(self):
        return [row(*x) for x in self.GOOD]

    def test_import_keeps_everything_and_archives_unchanged(self):
        rid = self.import_ok(self.good())
        got = self.results()
        self.assertEqual([r["raw_name"] for r in got], ["GPT(ALT)", "CRP", "自訂新項目"])
        self.assertEqual((got[0]["test_code"], got[0]["flag_computed"], got[0]["review_status"]), ("ALT", "H", "confirmed"))
        archived = self.tmp / h.read_csv(self.p.files, h.FILE_FIELDS)[0]["archive_path"]
        self.assertEqual(archived.read_bytes(), b"fake-image-1")
        self.assertFalse((self.p.inbox / "a.jpg").exists())
        self.assertTrue((self.p.done / rid / "review.md").exists())
        self.assertEqual(self.run_cmd("verify")[0], 0)

    def test_commit_needs_user_and_current_review(self):
        rid = self.stage(self.good())
        self.assertEqual(self.run_cmd("commit", rid)[0], 2)
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 2)  # 還沒產生核對表
        self.run_cmd("check", rid)
        changed = self.good()
        changed[0]["value_raw"] = "46"
        self.write(rid, changed)
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 2)  # 核對後又改了
        self.assertEqual(self.results(), [])
        self.assertTrue((self.p.inbox / "a.jpg").exists())

    def test_same_file_is_rejected(self):
        self.import_ok(self.good())
        (self.p.inbox / "copy.jpg").write_bytes(b"fake-image-1")
        self.assertIn("已匯入過", self.run_cmd("scan")[1])
        self.assertEqual(self.run_cmd("stage", "copy.jpg", "--date", "2024-03-10")[0], 2)

    def test_rephotographed_report_is_skipped(self):
        self.import_ok(self.good())
        self.import_ok(self.good(), content=b"another-photo", name="b.jpg")
        self.assertEqual(len(self.results()), 3)
        self.assertEqual(len(h.read_csv(self.p.reports, h.REPORT_FIELDS)), 2)  # 原始檔仍歸檔

    def test_conflict_blocks_until_decided(self):
        self.import_ok(self.good())
        rows = [row("ALT", "54", "U/L", "0-40", "H")]
        rid = self.stage(rows, content=b"x2", name="b.jpg")
        code, out = self.run_cmd("check", rid)
        self.assertEqual(code, 1)
        self.assertIn("結果不同", out)
        rows[0].update(review_status="accepted", review_note="使用者確認為同日第二次採檢")
        self.write(rid, rows)
        self.assertEqual(self.run_cmd("check", rid)[0], 0)
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        self.assertEqual(len(self.results()), 4)

    def test_other_facility_same_value_needs_decision(self):
        self.import_ok(self.good())
        rid = self.stage([row("ALT", "45", "U/L", "0-40", "H", facility="另一虛構診所")], content=b"x3", name="c.jpg")
        code, out = self.run_cmd("check", rid)
        self.assertEqual(code, 1)
        self.assertIn("可能與", out)

    def test_missing_value_is_unclear_not_filled(self):
        rows = [row("ALT", "", "U/L", "0-40")]
        rid = self.stage(rows)
        self.assertEqual(self.run_cmd("check", rid)[0], 1)
        rows[0].update(review_status="unclear")
        self.write(rid, rows)
        self.assertIn("必須在 review_note", self.run_cmd("check", rid)[1])
        rows[0].update(review_note="數值反光看不清")
        self.write(rid, rows)
        self.assertEqual(self.run_cmd("check", rid)[0], 0)
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        got = self.results()[0]
        self.assertEqual((got["value_raw"], got["value_num"], got["review_status"]), ("", "", "unclear"))

    def test_second_read_catches_misread_and_omission(self):
        rows = self.good()
        second = self.good()
        second[0]["value_raw"] = "4.5"
        second.append(row("AST", "30", "U/L", "0-40"))
        rid = self.stage(rows, second=second)
        code, out = self.run_cmd("check", rid)
        self.assertEqual(code, 1)
        self.assertIn("兩次判讀的數值不同", out)
        self.assertIn("第二次判讀多出", out)
        self.write(rid, rows, second=[])
        self.assertIn("尚未完成第二次判讀", self.run_cmd("check", rid)[1])

    def test_raw_columns_only_and_typo_column(self):
        rid = self.stage(self.good())
        path = self.p.staging / rid / "results.csv"
        path.write_text("source_page,raw_name,value_raw,unti_raw\n1,ALT,30,U/L\n", encoding="utf-8")
        self.assertIn("不認得的欄位：unti_raw", self.run_cmd("check", rid)[1])
        path.write_text("source_page,raw_name,value_raw,review_status,review_note\n1,ALT,30,unclear,測試\n", encoding="utf-8")
        self.assertIn("1 項", self.run_cmd("check", rid)[1])

    def test_flag_mismatch_and_bad_dates(self):
        rid = self.stage([row("ALT", "4.5", "U/L", "0-40", "H"), row("AST", "30", "U/L", "0-40", collected_date="113-03-10"),
                          row("BUN", "15", "mg/dL", "7-20", collected_date="2999-01-01")])
        out = self.run_cmd("check", rid)[1]
        self.assertIn("報告標記「H」", out)
        self.assertIn("採檢日期「113-03-10」無效", out)
        self.assertIn("採檢日期「2999-01-01」無效", out)

    def test_decimal_shift_is_warned(self):
        self.import_ok([row("Creatinine", "0.9", "mg/dL", "", specimen="血清")])
        rid = self.stage([row("Creatinine", "9.0", "mg/dL", "", specimen="血清", collected_date="2024-09-10")],
                         content=b"x4", name="d.jpg", date="2024-09-10")
        self.run_cmd("check", rid)
        self.assertIn("請確認小數點", (self.p.staging / rid / "review.md").read_text(encoding="utf-8"))

    def test_failed_write_rolls_back(self):
        rid = self.stage(self.good())
        self.run_cmd("check", rid)
        before = self.p.reports.read_bytes()
        real = h.write_csv

        def locked(path, fields, rows):
            if path == self.p.results:
                raise h.HealthError("檔案被占用")
            real(path, fields, rows)
        with mock.patch.object(h, "write_csv", locked):
            self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 2)
        self.assertEqual(self.p.reports.read_bytes(), before)
        self.assertEqual((self.p.inbox / "a.jpg").read_bytes(), b"fake-image-1")
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)  # 排除後可直接重試

    def test_multi_page_folder(self):
        folder = self.p.inbox / "2024-03-10_虛構醫院"
        folder.mkdir()
        for n in (1, 2, 10):
            (folder / f"{n}.jpg").write_bytes(f"page{n}".encode())
        code, _ = self.run_cmd("stage", folder.name, "--date", "2024-03-10", "--facility", "虛構醫院")
        self.assertEqual(code, 0)
        rid = "R20240310-01"
        names = [f["original_filename"] for f in h.read_csv(self.p.staging / rid / "files.csv", h.FILE_FIELDS)]
        self.assertEqual([Path(n).stem for n in names], ["1", "2", "10"])
        self.write(rid, [row("ALT", "30", "U/L", "0-40"), row("AST", "30", "U/L", "0-40", source_page="3")])
        self.run_cmd("check", rid)
        self.assertIn("第 2 個檔案沒有擷取到", (self.p.staging / rid / "review.md").read_text(encoding="utf-8"))
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        self.assertFalse(folder.exists())

    def test_fix_keeps_history(self):
        rid = self.import_ok(self.good())
        self.assertEqual(self.run_cmd("fix", f"{rid}-001", "--set", "value_raw=35", "--reason", "重看原圖")[0], 2)
        self.assertEqual(self.results()[0]["value_raw"], "45")
        self.assertEqual(self.run_cmd("fix", f"{rid}-001", "--set", "value_raw=35",
                                      "--set", "flag_reported=", "--reason", "原圖數值和標記均看錯")[0], 0)
        got = self.results()[0]
        self.assertEqual((got["value_num"], got["flag_computed"]), ("35", "N"))
        self.assertIn("「45」→「35」", got["review_note"])
        self.assertEqual(self.run_cmd("fix", f"{rid}-001", "--set", "value_num=1", "--reason", "x")[0], 2)
        self.assertEqual(self.run_cmd("fix", f"{rid}-001", "--set", "value_raw=", "--reason", "x")[0], 2)

    def test_recompute_after_catalog_update(self):
        self.import_ok(self.good())
        with open(self.p.catalog, "a", encoding="utf-8", newline="") as f:
            f.write("NEWITEM,新項目,其他,血液,,自訂新項目,\n")
        self.assertEqual(self.run_cmd("recompute")[0], 0)
        self.assertEqual(self.results()[2]["test_code"], "NEWITEM")

    def test_verify_detects_tampering(self):
        self.import_ok(self.good())
        path = self.tmp / h.read_csv(self.p.files, h.FILE_FIELDS)[0]["archive_path"]
        with self.assertRaises(PermissionError):
            path.write_bytes(b"changed")  # 歸檔後為唯讀
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
        path.write_bytes(b"changed")
        code, out = self.run_cmd("verify")
        self.assertEqual(code, 1)
        self.assertIn("內容被改動", out)

    def test_folder_with_several_reports_and_no_collected_date(self):
        folder = self.p.inbox / "虛構診所"
        folder.mkdir()
        for n in (1, 2, 3):
            (folder / f"{n}.jpg").write_bytes(f"photo{n}".encode())
        rows = [row("ALT", "30", "U/L", "0-40", collected_date="")]
        for n, day in enumerate(("2024-03-10", "2024-06-10", "2024-06-10"), 1):  # 第三張是第二份重拍
            code, out = self.run_cmd("stage", f"虛構診所/{n}.jpg", "--date", "unknown", "--report-date", day)
            self.assertEqual(code, 0, out)
            rid = out.split()[1].split("，")[0]
            self.assertTrue(rid.startswith("R" + day.replace("-", "")), rid)
            self.write(rid, rows)
            code, out = self.run_cmd("check", rid)
            self.assertEqual(code, 0, out)
            self.assertIn("重複 1 項" if n == 3 else "重複 0 項", out)
            self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        self.assertEqual([r["collected_date"] for r in self.results()], ["", ""])  # 不拿報告日期冒充採檢日期
        self.assertFalse(folder.exists())

    def test_one_report_from_several_files(self):
        folder = self.p.inbox / "虛構診所"
        folder.mkdir()
        for n in (1, 2, 3):
            (folder / f"{n}.jpg").write_bytes(f"photo{n}".encode())
        code, out = self.run_cmd("stage", "虛構診所/3.jpg", "虛構診所/1.jpg", "--date", "2024-03-10")
        self.assertEqual(code, 0, out)
        self.assertIn("共 2 個檔案", out)
        self.assertLess(out.index("虛構診所/3.jpg"), out.index("虛構診所/1.jpg"))  # 頁序照輸入順序
        self.write("R20240310-01", [row("ALT", "30", "U/L", "0-40")])
        self.assertEqual(self.run_cmd("check", "R20240310-01")[0], 0)
        self.assertEqual(self.run_cmd("commit", "R20240310-01", "--user-confirmed")[0], 0)
        self.assertEqual([f.name for f in folder.iterdir()], ["2.jpg"])  # 沒列入的檔案不動

    def test_no_date_at_all_needs_decision(self):
        rid = self.stage([row("ALT", "30", "U/L", "0-40", collected_date="")])
        self.assertIn("採檢日期與報告日期都沒有", self.run_cmd("check", rid)[1])

    def test_stage_stays_inside_inbox(self):
        self.assertEqual(self.run_cmd("stage", "../config", "--date", "2024-03-10")[0], 2)


    def test_review_fingerprint_and_cross_type_import(self):
        rows = [row("體重", "60", "kg", "50-70")]
        self.import_ok(rows)
        rid = self.stage(rows, name="b.jpg", content=b"second")
        self.assertEqual(self.run_cmd("check", rid)[0], 0)
        path = self.p.staging / rid / "report.csv"
        meta = h.read_csv(path, h.REPORT_FIELDS)
        meta[0]["doc_type"] = "inbody"
        h.write_csv(path, h.REPORT_FIELDS, meta)
        self.assertNotEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        self.assertEqual(self.run_cmd("check", rid)[0], 0)
        folder = path.parent
        changed = h.read_csv(folder / "results.csv", h.RESULT_FIELDS)
        changed[0]["method"] = "InBody 770"
        h.write_csv(folder / "results.csv", h.RESULT_FIELDS, changed)
        self.assertNotEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        self.assertEqual(self.run_cmd("check", rid)[0], 0)
        self.assertEqual(self.run_cmd("commit", rid, "--user-confirmed")[0], 0)
        self.assertEqual(len(self.results()), 2)

    def test_changed_method_requires_decision(self):
        self.import_ok([row("ALT", "30", "U/L", "0-40", method="A")])
        rid = self.stage([row("ALT", "30", "U/L", "0-40", method="B")], name="b.jpg", content=b"other")
        self.assertEqual(self.run_cmd("check", rid)[0], 1)

    def test_verify_missing_rows_and_legitimate_zero(self):
        self.import_ok(self.good())
        self.import_ok(self.good(), name="b.jpg", content=b"again")
        self.assertEqual(self.run_cmd("verify")[0], 0)
        h.write_csv(self.p.results, h.RESULT_FIELDS, [])
        code, msg = self.run_cmd("verify")
        self.assertNotEqual(code, 0)
        self.assertIn("筆數不符", msg)


class ReportTest(Base):
    def put(self, *rows):
        """直接寫入虛構的正式資料；每筆各屬一份報告。"""
        reports, files, results = [], [], []
        catalog = h.Catalog(self.p.catalog)
        for n, r in enumerate(rows, 1):
            rid = f"R2024{n:02d}01-01"
            r.update(report_id=rid, result_id=f"{rid}-001", review_status=r["review_status"] or "confirmed")
            h.derive(r, catalog)
            results.append(r)
            reports.append(dict.fromkeys(h.REPORT_FIELDS, "") | {"report_id": rid, "report_date": f"2024-{n:02d}-05", "facility": "虛構醫院"})
            files.append(dict(zip(h.FILE_FIELDS, (rid, "1", "a b.jpg", f"archive/2024/{rid}/01_a b.jpg", "x"))))
        for (path, fields), data in zip(self.p.tables(), (reports, files, results)):
            h.write_csv(path, fields, data)
        return report.collect(h, self.p)["items"]

    def alt(self, month, value, unit="U/L", ref="0-40", **kw):
        return row("ALT", value, unit, ref, collected_date=f"2024-{month:02d}-01", **kw)

    def test_change_between_comparable_results(self):
        points = self.put(self.alt(1, "50"), self.alt(2, "40", ref="0~40.0"))[0]["points"]
        self.assertIsNone(points[0]["change"])
        c = points[1]["change"]
        self.assertEqual((c["linked"], c["diff"], c["pct"]), (True, "-10", "-20.0%"))
        self.assertIn("未註明檢驗方法", c["caution"])

    def test_distance_and_annual_comparison(self):
        def series(values, methods=("A", "A", "A")):
            return self.put(*(row("ALT", v, "U/L", "10-40", collected_date=d, method=m)
                              for v, d, m in zip(values, ("2023-01-02", "2023-07-01", "2024-01-01"), methods)))[0]
        item = series(("65", "55", "45"))
        self.assertEqual(item["trend"]["annual"]["diff"], "-20")
        self.assertEqual(item["trend"]["run"], 3)
        self.assertEqual(item["points"][-1]["change"]["direction"], "更接近範圍")
        self.assertEqual(series(("6", "7", "5"))["trend"]["annual"]["direction"], "離範圍更遠")
        for item in (series(("65", "55", "45"), ("A", "B", "A")), series(("65", "<5", "45"))):
            self.assertNotIn("annual", item["trend"])
            self.assertFalse(item["points"][-1]["change"]["direction"])
        self.assertFalse(series(("65", "55", "5"))["trend"]["annual"]["direction"])
        self.assertNotIn("annual", self.put(self.alt(1, "51"), self.alt(2, "47"))[0]["trend"])

    def test_long_comparison_uses_matching_year_and_stops_at_method_change(self):
        def series(method):
            return self.put(*(row("ALT", v, "U/L", "10-40", collected_date=d, method=m)
                              for d, v, m in [("2020-12-31", "70", "A"), ("2021-01-02", "65", "A"),
                                              ("2023-01-03", "50", method), ("2024-01-02", "30", "A")]))[0]["trend"]
        trend = series("A")
        self.assertEqual(trend["triennial"]["prev_date"], "2021-01-02")
        self.assertEqual(trend["annual"]["group"], "recovered")
        self.assertEqual(trend["earliest"]["diff"], "-40")
        blocked = series("B")
        for key in ("annual", "triennial", "earliest"):
            self.assertNotIn(key, blocked)

    def test_numeric_history_without_status(self):
        import json
        import care
        self.put(self.alt(1, "25", ref=""), self.alt(2, "28", ref=""))
        data = report.collect(h, self.p)
        point = data["items"][0]["points"][-1]
        change = point["change"]
        self.assertTrue(change["linked"])
        self.assertEqual(change["diff"], "+3")
        self.assertFalse(change["comparable"])
        self.assertEqual(point["group"], "unknown")
        self.assertIn("可比較數值", report.render_summary(data, ""))
        html = care.visit_page(data, [])
        entry = json.JSONDecoder().raw_decode(html.split("const data=", 1)[1])[0]["items"][0]
        self.assertTrue(entry["numeric_only"])
        self.assertEqual([p["value"] for p in entry["history"]], ["28", "25"])

    def test_home_tasks_only_show_unfinished_in_due_order(self):
        tasks = [dict(kind="track", title="待安排", id="T0001", due="", done=""),
                 dict(kind="track", title="已完成", id="T0002", due="2024-01-01", done="2024-01-01"),
                 dict(kind="track", title="先看這筆", id="T0003", due="2024-03-01", done="", basis="私人依據"),
                 dict(kind="life")]
        self.assertEqual(report.home_tasks(tasks), [
            dict(id="T0003", title="先看這筆", due="2024-03-01"), dict(id="T0001", title="待安排", due="")])

    def test_different_basis_is_not_compared(self):
        for kw, reason in (({"unit": "IU/L"}, "單位"), ({"ref": "0-35"}, "參考區間"), ({"ref": ""}, "參考區間"),
                           ({"method": "IFCC"}, "檢驗方法")):
            c = self.put(self.alt(1, "50"), self.alt(2, "40", **kw))[0]["points"][1]["change"]
            self.assertEqual((c["linked"], c["diff"]), (False, ""), kw)
            self.assertIn(reason, c["reason"])

    def test_limits_text_and_zero_have_no_false_numbers(self):
        c = self.put(self.alt(1, "<5"), self.alt(2, "8"))[0]["points"][1]["change"]
        self.assertEqual((c["diff"], c["reason"]), ("", "含 < 或 >，不計算差值"))
        c = self.put(self.alt(1, "0"), self.alt(2, "8"))[0]["points"][1]["change"]
        self.assertEqual((c["diff"], c["pct"]), ("+8", ""))

    def test_unclear_is_listed_but_skipped_in_trend(self):
        points = self.put(self.alt(1, "50"), self.alt(2, "500", review_status="unclear", review_note="反光"),
                          self.alt(3, "45"))[0]["points"]
        self.assertTrue(points[1]["unclear"])
        self.assertIsNone(points[1]["change"])
        self.assertEqual(points[2]["change"]["prev_date"], "2024-01-01")

    def test_report_date_is_labelled(self):
        pt = self.put(row("ALT", "30", "U/L", "0-40", collected_date=""))[0]["points"][0]
        self.assertEqual((pt["date"], pt["date_kind"]), ("2024-01-05", "報告"))

    def test_outputs_escape_and_never_load_network(self):
        self.put(row("</script><b>X", "1", "U/L", "0-40"), self.alt(2, "50", flag="H"))
        self.assertEqual(self.run_cmd("build")[0], 0)
        page = (self.p.output / "dashboard.html").read_text(encoding="utf-8")
        self.assertEqual(page.count("</script>"), 1)
        self.assertIn("a%20b.jpg", page)
        self.assertNotRegex(page, r"(src|href)=[\"']https?:")
        self.assertIn("default-src 'none'", page)

    def test_summary_separates_facts_and_inference(self):
        self.put(self.alt(1, "50", flag="H"))
        self.run_cmd("build")
        path = self.p.output / "健康分析報告.md"
        text = path.read_text(encoding="utf-8")
        for title in ("# 一、客觀檢驗結果", "# 二、醫師意見與院所註記", "# 三、AI 推論"):
            self.assertIn(title, text)
        self.assertIn("尚未撰寫", text)
        (self.p.data / "ai_notes.md").write_text("依據報告：R000", encoding="utf-8")
        self.run_cmd("build")
        self.assertIn("尚未納入 R20240101-01", path.read_text(encoding="utf-8"))

    def test_plain_highlights(self):
        def groups(*values, **last):
            rows = [self.alt(n, v) for n, v in enumerate(values, 1)]
            rows[-1].update(last)
            self.put(*rows)
            hl = report.collect(h, self.p)["highlights"]
            return {k: hl[k] for k, _, _ in report.GROUPS if hl[k]}, hl["normal"]

        got, _ = groups("30", "50", "60")
        self.assertEqual(list(got), ["attention"])
        self.assertIn("連續 2 次偏高（從 2024-02-01", got["attention"][0]["lines"][0])
        self.assertIn("上一次（2024-02-01）是 50，這次是 60", "".join(got["attention"][0]["lines"]))
        got, _ = groups("60", "50", "30")  # 只恢復 1 次不能說是進步
        self.assertEqual(list(got), ["watch"])
        got, _ = groups("60", "50", "30", ref_raw="0-35")
        self.assertIn("參考區間不同", "".join(got["changed"][0]["lines"]))
        got, _ = groups("60", "50", "30", "31", "32")
        self.assertEqual(list(got), ["progress"])
        self.assertIn("最高曾到 60", "".join(got["progress"][0]["lines"]))
        got, _ = groups("60", "50", "30", "31", "32", method="IFCC")  # 方法不同不對照數值
        self.assertEqual(list(got), ["changed"])
        self.assertEqual(groups("30", "31"), ({}, 1))
        got, _ = groups("30", "90", review_status="unclear", review_note="反光")
        self.assertEqual(got, {})

    def test_inbody_separate_data_but_merged_highlights(self):
        self.put(row("體重", "96", "kg", "58~76", collected_date="2024-01-01"),
                 row("體重", "95", "kg", "57~78", collected_date="2024-02-01", method="InBody 770"))
        reports = h.read_csv(self.p.reports, h.REPORT_FIELDS)
        reports[1]["doc_type"] = "inbody"
        h.write_csv(self.p.reports, h.REPORT_FIELDS, reports)
        data = report.collect(h, self.p)
        self.assertEqual([(i["kind"], len(i["points"])) for i in data["items"]], [("lab", 1), ("inbody", 1)])
        tiles = data["highlights"]["attention"]
        self.assertEqual([(t["kind"], t["value"]) for t in tiles], [("inbody", "95")])
        self.assertEqual(data["highlights"]["merged"], [data["items"][0]["points"][0]["id"]])
        self.assertEqual(sum(len(t["ids"]) for t in data["highlights"]["topics"]), 1)
        self.assertIn("1 項需留意", report.one_page(data)[1][0])
        self.assertIn("對照：抽血與健檢（2024-01-01）是 96 kg（偏高）", "".join(tiles[0]["lines"]))
        ai = "依據報告：R20240101-01\n## 綜合建議\n\n- **甲**：乙\n  - 丁：戊\n\n## 其他\n- 丙"
        self.assertEqual(report.advice(ai, data["reports"]), {"todo": [{"title": "甲", "say": "乙", "more": ["丁：戊"]}], "missing": ["R20240201-01"]})

    def test_topics_summarise_by_body_part(self):
        self.put(self.alt(1, "60"), row("白血球計數", "5", "10^3/uL", "4~10", collected_date="2024-02-01"),
                 row("收縮壓", "150", "mmHg", "90~140", collected_date="2024-03-01"),
                 row("沒看過的項目", "1", "", "", collected_date="2024-03-01"))
        got = [(t["name"], t["group"], t["say"]) for t in report.collect(h, self.p)["highlights"]["topics"]]
        self.assertEqual(got, [("肝臟與腹部", "attention", "ALT偏高。"), ("心臟與血壓", "attention", "收縮壓偏高。"),
                               ("其他檢查", "unknown", "1 項無法判斷。"),
                              ("血液", "normal", "1 項在範圍內。")])

    def test_lamp_ignores_changed_reference_range(self):
        self.put(self.alt(1, "30"), self.alt(2, "31", ref="0-50"))
        topic = report.collect(h, self.p)["highlights"]["topics"][0]
        self.assertEqual((topic["group"], topic["say"]), ("normal", "1 項在範圍內。"))

    def test_attention_order_is_shared_and_covers_topics(self):
        import json
        import care
        today = dt.date(2024, 4, 1)
        rows = [self.alt(n, "60") for n in (1, 2)]
        rows += [row(name, "150", unit, "1~100", collected_date="2024-03-01")
                 for name, unit in (("體重", "kg"), ("腰圍", "cm"), ("體脂率", "%"), ("收縮壓", "mmHg"), ("三酸甘油酯", "mg/dL"))]
        rows.append(row("尿酸", "9", "mg/dL", "3~7", collected_date="2022-01-01"))
        self.put(*rows)
        data = report.collect(h, self.p, today=today)
        tiles = data["highlights"]["attention"]
        self.assertEqual((tiles[0]["name"], tiles[0]["run"]), ("ALT", 2))
        self.assertEqual(len({t["topic"] for t in tiles[:4]}), 4)
        self.assertEqual((tiles[-1]["name"], tiles[-1]["old"]), ("尿酸", True))
        entries = json.JSONDecoder().raw_decode(care.visit_page(data, []).split("const data=", 1)[1])[0]["items"]
        self.assertEqual([e["id"] for e in entries[:len(tiles)]], [t["id"] for t in tiles])
        self.assertIn("ALT", report.one_page(data)[1][1][0])

    def test_due_window_only_reads_written_deadlines(self):
        for text, want in (("請於113年12月下旬回診，空腹", ("2024-12-21", "2024-12-31")),
                           ("2025年2月回診", ("2025-02-01", "2025-02-28")), ("113年6月5日門診", ("2024-06-05", "2024-06-05")),
                           ("三個月內至眼科追蹤", ("2023-11-30", "2024-02-29")), ("12個月內追蹤", ("2023-11-30", "2024-11-30")),
                           ("112年1月曾追蹤", None), ("113年13月回診", None), ("定期門診追蹤", None)):
            self.assertEqual(report.due_window(text, "2023-11-30"), want, text)
        self.assertIsNone(report.due_window("三個月內追蹤", ""))

    def test_home_actions_priority_and_fallback(self):
        self.put(self.alt(1, "50"), self.alt(2, "80", review_status="unclear", review_note="反光"))
        reports = h.read_csv(self.p.reports, h.REPORT_FIELDS)
        reports[1]["notes"] = "請於113年4月下旬回診；定期門診追蹤"
        h.write_csv(self.p.reports, h.REPORT_FIELDS, reports)
        data = report.collect(h, self.p, today=dt.date(2024, 4, 20))
        track = dict(kind="track", id="T0001", title="預約", due="2024-05-01", done="")
        visit = dict(kind="visit", id="E0001", date="2024-04-15", title="虛構就診")
        todo = [dict(title=t, say="", more=[]) for t in "甲乙丙"]
        got = report.home_actions(data, [track], todo)
        self.assertEqual([a["title"] for a in got], ["預約", "甲", "乙"])
        got = report.home_actions(data, [track, visit], todo, stale="資料已變動")
        self.assertEqual([a["source"] for a in got], ["track", "report", "pending"])
        self.assertEqual(got[1]["when"], "2024-04-21 至 2024-04-30")
        self.assertIn("2024-04-15", got[1]["more"][0])
        visit["date"] = "2023-12-01"
        self.assertEqual(report.home_actions(data, [visit])[0]["more"], [])

    def test_health_check_items(self):
        items = {i["key"]: i["points"][0]["status"] for i in self.put(
            row("腰圍", "99", "公分 CM", "<90", collected_date="2024-01-01"),
            row("胸部 X 光", "正常", "", "", collected_date="2024-01-01"),
            row("聽力（音叉）", "疑異常", "", "", flag="紅字", collected_date="2024-01-01"))}
        self.assertEqual(items, {"WAIST": "H", "CXR": "N", "HEARING": "A"})

    def test_threshold_change_without_value_change(self):
        self.put(*(self.alt(n, "45", ref="0-40" if n < 3 else "0-50") for n in range(1, 6)))
        data = report.collect(h, self.p)
        hl = data["highlights"]
        self.assertFalse(hl["progress"] or hl["watch"])
        self.assertEqual(hl["changed"][0]["name"], "ALT")
        self.assertEqual([next(k for k, v in r["changes"].items() if v) for r in data["reports"]],
                         ["first", "ongoing", "unknown", "stable", "stable"])
        self.assertNotIn("有進步", report.render_summary(data, ""))

    def test_limits_specimens_and_normal_changes(self):
        self.put(self.alt(1, "10", specimen="血清"), self.alt(2, "20", specimen="血漿"),
                 self.alt(3, "<5", specimen="血漿"), self.alt(4, "8", specimen="血漿"),
                 self.alt(5, "50", specimen="血漿"), self.alt(6, "38", specimen="血漿"))
        data = report.collect(h, self.p)
        pts = data["items"][0]["points"]
        self.assertIn("檢體", pts[1]["change"]["reason"])
        self.assertTrue(all(not x["change"]["linked"] and not x["change"]["diff"] for x in pts[1:4]))
        self.assertTrue(data["reports"][4]["changes"]["new"])
        self.assertTrue(data["reports"][5]["changes"]["recovered"])

    def test_partial_unknown_and_source_dates(self):
        self.put(self.alt(1, "20"), row("AST", "23", "U/L", "", collected_date=""))
        data = report.collect(h, self.p)
        topic = data["highlights"]["topics"][0]
        self.assertEqual((topic["group"], topic["unknown_count"]), ("partial", 1))
        self.assertEqual(topic["say"], "1 項在範圍內；1 項無法判斷。")
        self.assertEqual(data["highlights"]["unknown"][0]["date_kind"], "報告")
        self.assertEqual(data["date_from"], "2024-01-01")
        self.assertEqual(data["date_to"], "2024-02-05")

    def test_status_is_separate_from_history_and_pending(self):
        self.put(self.alt(1, "45"), self.alt(2, "99", review_status="unclear", review_note="反光"),
                 row("AST", "23", "U/L", "", collected_date=""))
        data = report.collect(h, self.p)
        first, pending, other = data["reports"]
        self.assertEqual(first["flagged"], first["changes"]["first"])
        self.assertEqual(len(first["flagged"]), 1)
        self.assertEqual(len(pending["changes"]["pending"]), 1)
        self.assertFalse(pending["flagged"] or pending["changes"]["unknown"] or other["flagged"])
        topic = data["highlights"]["topics"][0]
        self.assertEqual((topic["first_date"], topic["date"], topic["date_kind"]),
                         ("2024-01-01", "2024-03-05", "報告"))
        self.assertIn(first["flagged"][0], topic["ids"])
        self.assertNotIn(pending["changes"]["pending"][0], topic["ids"])
        self.assertIn("最新一筆待確認", report.render_summary(data, ""))

    def test_only_pending_is_not_insufficient_data(self):
        self.put(self.alt(2, "80", review_status="unclear", review_note="待核對"))
        hl = report.collect(h, self.p)["highlights"]
        self.assertEqual(hl["topics"][0]["group"], "pending")
        self.assertEqual(hl["pending"][0]["label"], "待確認")
        self.assertFalse(hl["unknown"] or hl["attention"])

    def test_distance_only_for_precise_confirmed_results(self):
        pts = self.put(self.alt(1, "42.5"), self.alt(2, "2", ref="5-40"), self.alt(3, ">50"),
                       self.alt(4, "80", review_status="unclear", review_note="待核對"))[0]["points"]
        self.assertEqual([p["distance"] for p in pts], ["高於上限 2.5 U/L", "低於下限 3 U/L", "", ""])
        self.assertEqual(pts[1]["group"], "unknown")

    def test_commit_refreshes_dashboard(self):
        rid = self.stage([row("ALT", "30", "U/L", "0-40")])
        self.run_cmd("check", rid)
        self.run_cmd("commit", rid, "--user-confirmed")
        self.assertIn(rid, (self.p.output / "dashboard.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
