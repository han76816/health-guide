"""只啟用隨機本機埠與隔離的虛構資料，不存取正式健康中樞。"""
import datetime as dt
import http.client
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_health import Base, h, row
import care
import desktop
import vault
import webui


class WebsiteTest(Base):
    def setUp(self):
        super().setUp()
        self.site = webui.Server(self.tmp, 0)
        thread = threading.Thread(target=self.site.serve_forever, args=(0.03,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.site.server_close)
        self.addCleanup(self.site.shutdown)
        self.origin = "http://" + self.site.authority
        self.headers = {"Content-Type": "application/json", "Origin": self.origin}
        status, headers, _ = self.request("/unlock", {"ticket": self.site.ticket})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.headers.update({"Cookie": headers["Set-Cookie"].split(";")[0], "X-Health-Token": self.site.csrf})
        self.task = dict(cmd="track", title="虛構追蹤", basis="自行安排", report="", due="")
        self.event = dict(cmd="event", kind="life", title="虛構</script>紀錄", date="2024-05-01", until="", report="")

    def request(self, path="/hub/", body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.site.server_port, timeout=10)
        try:
            conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body),
                         self.headers if headers is None else headers)
            with conn.getresponse() as reply:
                return reply.status, reply.headers, reply.read()
        finally:
            conn.close()

    def checked(self, fields):
        status, _, raw = self.request("/hub/preview", {"fields": fields})
        self.assertEqual(status, 200, raw)
        return dict(fields=fields, stamp=json.loads(raw)["stamp"], confirmed=True)

    def test_boundary_and_instance(self):
        self.assertEqual(self.site.server_address[0], "127.0.0.1")
        self.assertEqual(self.request(headers={})[0], 403)
        self.assertEqual(self.request("/unlock", {"ticket": "wrong"})[0], 403)
        for headers in ({"Host": "other.invalid"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Origin": "https://other.invalid"}, {"Cookie": ""}):
            self.assertEqual(self.request(headers=self.headers | headers)[0], 403)
        for name in ("Origin", "Cookie", "X-Health-Token"):
            headers = {k: v for k, v in self.headers.items() if k != name}
            self.assertEqual(self.request("/hub/preview", {"fields": self.task}, headers)[0], 403)
        for path in ("data/events.csv", "archive/", "../CLAUDE.md", "file/../../config/test_catalog.csv"):
            self.assertNotEqual(self.request("/hub/" + path)[0], 200)
        for cmd in ("commit", "fix", "sleep-lights", "import-json", "stage", "recompute"):
            self.assertEqual(self.request("/hub/" + cmd, {"confirmed": True})[0], 404)
            self.assertEqual(self.request("/hub/preview", {"fields": self.task | {"cmd": cmd}})[0], 409)
        self.assertFalse((self.p.data / "events.csv").exists())
        path = self.tmp / "session"
        path.write_text("wrong")
        with self.assertRaises(RuntimeError):
            desktop.existing_ticket(self.site.server_port, path)
        path.write_text(self.site.ticket)
        self.assertEqual(desktop.existing_ticket(self.site.server_port, path), self.site.ticket)
        self.assertEqual(self.request("/hub/stop", {})[0], 400)
        self.assertEqual(self.request("/hub/stop", {"confirmed": True})[0], 200)

    def test_live_pages_and_registered_original_only(self):
        self.import_ok([row("ALT", "25", "U/L", "0-40")])
        path = self.p.output / "dashboard.html"
        offline = path.read_bytes()
        self.assertNotIn(b"X-Health-Token", offline)
        self.assertNotIn(b"connect-src 'self'", offline)
        status, headers, page = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn(b"X-Health-Token", page)
        self.assertNotIn(b"../archive/", page)
        self.assertNotIn(self.site.ticket.encode(), page)
        record, = h.read_csv(self.p.files, h.FILE_FIELDS)
        route = "/hub/" + self.site.source_url(record["archive_path"])
        self.assertIn(route[5:].encode(), page)
        self.assertEqual(self.request(route)[2], b"fake-image-1")
        self.assertEqual(self.request(route, headers={})[0], 403)
        with patch.object(webui, "hashlib") as mocked:
            mocked.sha256.return_value.hexdigest.return_value = "mismatch"
            self.assertEqual(self.request(route)[0], 409)
        self.assertEqual(self.request("/hub/visit.html")[0], 200)
        self.assertEqual(path.read_bytes(), offline)
        self.assertEqual(self.run_cmd("track", "虛構變更", "--basis", "自行安排")[0], 0)
        self.assertIn("虛構變更", self.request()[2].decode())

    def test_confirmation_version_and_race(self):
        checked = self.checked(self.task)
        self.assertFalse((self.p.data / "events.csv").exists())
        for altered in ({"confirmed": False}, {"stamp": ""}, {"fields": self.task | {"title": "變動"}}):
            self.assertEqual(self.request("/hub/save", checked | altered)[0], 409)
        self.assertEqual(care.history(h, self.p), [])
        pending = self.checked(self.event)
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda _: self.request("/hub/save", checked)[0], range(2)))
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(self.request("/hub/save", pending)[0], 409)
        self.assertEqual(len(care.history(h, self.p)), 1)
        self.assertEqual(len(list(self.p.backups.iterdir())), 1)
        complete = self.checked(dict(cmd="complete", id="T0001", date=dt.date.today().isoformat()))
        self.assertEqual(self.request("/hub/save", complete)[0], 200)
        self.assertEqual(self.request("/hub/save", complete)[0], 409)
        self.assertTrue(care.history(h, self.p)[0]["done"])

    def test_invalid_data_busy_and_failed_write(self):
        for bad in ({"date": "2999-01-01"}, {"kind": "track"}, {"report": "missing"},
                    {"until": "2020-03-01"}, {"extra": "unknown"}, {"title": ""}):
            self.assertEqual(self.request("/hub/preview", {"fields": self.event | bad})[0], 409)
        proposal = self.checked(self.event)
        with vault.writer(h, self.p):
            self.assertEqual(self.request("/hub/save", proposal)[0], 409)
        with patch.object(h.os, "replace", side_effect=PermissionError):
            self.assertEqual(self.request("/hub/save", proposal)[0], 409)
        self.assertEqual(care.history(h, self.p), [])
        with patch.object(webui.report, "build", side_effect=OSError):
            status, _, response = self.request("/hub/save", proposal)
        self.assertEqual(status, 200)
        self.assertIn("warning", json.loads(response))
        self.assertEqual(self.request("/hub/save", proposal)[0], 409)
        self.assertEqual(len(care.history(h, self.p)), 1)
        self.assertNotIn(self.event["title"], self.request()[2].decode())
