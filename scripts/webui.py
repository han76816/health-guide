"""健康中樞本機服務。只公開指定畫面與已登錄原檔，不提供目錄或指令介面。"""
import hashlib
import hmac
import json
import secrets
import socket
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import care
import health as h
import report
import vault

HOST = "127.0.0.1"
PORT = 8791
ROOT = Path(__file__).resolve().parents[1]
HTML = "text/html; charset=utf-8"
TEXT = "text/plain; charset=utf-8"
JSON = "application/json; charset=utf-8"
TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".png": "image/png", ".webp": "image/webp", ".tif": "image/tiff",
         ".tiff": "image/tiff", ".bmp": "image/bmp", **dict.fromkeys(h.TEXT_EXT, TEXT)}
LOCKED = "請從桌面「健康中樞」捷徑重新開啟網站。"
START = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<title>開啟健康中樞</title><p>正在開啟本機健康中樞…</p>
<script>
const ticket=location.hash.slice(1);
history.replaceState(null,"","/start");
fetch("/unlock",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({ticket})})
.then(r=>{if(!r.ok)throw Error(); location.replace("/hub/");})
.catch(()=>document.querySelector("p").textContent="請從桌面「健康中樞」捷徑重新開啟。");
</script></html>"""


def personal_input(fields):
    allowed = {"track": {"title", "basis", "due", "report"},
               "event": {"title", "kind", "date", "until", "report"},
               "complete": {"id", "date"}}
    if not isinstance(fields, dict) or any(
            not isinstance(v, str) or len(v) > 500 or any(ord(c) < 32 for c in v)
            for v in fields.values()):
        raise h.HealthError("請核對欄位內容，每欄限單行 500 字。")
    cmd = fields.get("cmd")
    if cmd not in allowed or set(fields) != allowed[cmd] | {"cmd"}:
        raise h.HealthError("只接受追蹤與個人紀錄的指定欄位。")
    if cmd == "event" and fields["kind"] not in care.KINDS:
        raise h.HealthError("請選擇紀錄類型。")
    return SimpleNamespace(**{k: v.strip() for k, v in fields.items()})


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = False  # 停站前等候進行中的寫入結束

    def __init__(self, root=ROOT, port=PORT):
        self.paths = h.Paths(root)
        self.ticket = secrets.token_urlsafe(32)
        self.session = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        self.key = secrets.token_bytes(32)
        self.guard = threading.Lock()
        self.stopping = False
        super().__init__((HOST, port), Handler)
        self.authority = f"{HOST}:{self.server_port}"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(8)
        return sock, address

    def sign(self, content):
        return hmac.digest(self.key, content.encode(), "sha256").hex()

    def source_url(self, relative):
        return "file/" + self.sign("file:" + relative)

    def original(self, route):
        p = self.paths
        for row in h.read_csv(p.files, h.FILE_FIELDS):
            name = row["archive_path"]
            if route != self.source_url(name):
                continue
            parts = name.split("/")
            if (parts[0] != "archive" or any(s in {"", ".", ".."} for s in parts)
                    or ":" in name or "\\" in name):
                break
            path = p.root.joinpath(*parts)
            if (path.resolve() != path or not path.is_file() or path.suffix.lower() not in TYPES):
                break
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise h.HealthError("原始檔與登錄指紋不符，已停止開啟。請先核對備份。")
            return raw, TYPES[path.suffix.lower()]
        raise h.HealthError("找不到已登錄的原始檔，請重新整理並核對。")

    def page(self, route):
        p = self.paths
        if route.startswith("file/"):
            return self.original(route)
        pages = report.pages(h, p, source_url=self.source_url)
        if route == "visit.html":
            return pages[p.output / "visit.html"], HTML
        if route == quote("健康分析報告.md"):
            return pages[p.output / "健康分析報告.md"], TEXT
        site = Path(__file__).with_name("site.html").read_text(encoding="utf-8")
        page = pages[p.output / "dashboard.html"].replace(
            "default-src 'none';", "default-src 'none'; connect-src 'self';", 1)
        return page.replace("<!--SITE-->", site.replace("__CSRF__", self.csrf), 1), HTML

    def personal(self, route, body):
        p = self.paths
        if any(not path.is_file() for path, _ in p.tables()):
            raise h.HealthError("正式資料表不完整，請先核對備份。")
        args = personal_input(body.get("fields"))
        rows, entry = care.prepare_record(h, p, args)
        # 版本、日期、完整輸入和實際將寫入的內容均綁在本次核對上。
        stamp = self.sign(json.dumps([care.version(h, p), vars(args), entry], sort_keys=True))
        if route == "preview":
            return {"entry": entry, "stamp": stamp}
        if body.get("confirmed") is not True or body.get("stamp") != stamp:
            raise h.HealthError("資料或核對內容已變動，請重新核對。")
        h.save_events(p, rows)
        try:
            report.build(h, p)
        except Exception:
            return {"saved": True, "warning": "資料已儲存，離線檔更新失敗。請勿重送，請執行 build 更新。"}
        return {"saved": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # 不記錄瀏覽內容、網址或憑證

    def reply(self, status, body, mime=TEXT, cookie=None):
        if isinstance(body, dict):
            mime = JSON
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; object-src 'none'")
        if cookie:
            self.send_header("Set-Cookie", f"health_session={cookie}; HttpOnly; SameSite=Strict; Path=/hub/")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        cookie = SimpleCookie(self.headers.get("Cookie", "")).get("health_session")
        return cookie and secrets.compare_digest(cookie.value.encode(), self.server.session.encode())

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def dispatch(self, post):
        s = self.server
        origin = self.headers.get_all("Origin", [])
        if (self.headers.get_all("Host") != [s.authority] or
                self.headers.get("Sec-Fetch-Site", "none") not in {"none", "same-origin"} or
                ((post or origin) and origin != [f"http://{s.authority}"])):
            return self.reply(403, "僅供本機健康中樞使用。")
        try:
            if post:
                return self.submit()
            if self.path == "/api/site":
                return self.reply(200, {"app": "Health-Agent", "instance": hashlib.sha256(s.ticket.encode()).hexdigest()})
            if self.path == "/start":
                return self.reply(200, START, HTML)
            if self.path == "/":
                self.send_response(302)
                self.send_header("Location", "/hub/")
                self.end_headers()
                return
            if not self.path.startswith("/hub/") or not self.authorized():
                return self.reply(403, LOCKED)
            route = self.path[5:]
            if route not in {"", "dashboard.html", "visit.html", quote("健康分析報告.md")} and not route.startswith("file/"):
                return self.reply(404, "沒有這個頁面。")
            with s.guard, vault.writer(h, s.paths):
                content, mime = s.page(route)
            self.reply(200, content, mime)
        except h.HealthError as exc:
            message = str(exc)
            self.reply(409, {"error": message} if post else message + " 請稍後重新整理。")
        except (ConnectionError, TimeoutError):
            pass
        except Exception:
            message = "本機處理失敗。請重新整理並核對紀錄，避免重複送出。"
            self.reply(500, {"error": message} if post else message)

    def submit(self):
        s = self.server
        if self.path not in {"/unlock", "/hub/preview", "/hub/save", "/hub/stop"}:
            return self.reply(404, {"error": "未提供這項操作。"})
        if self.path != "/unlock" and (not self.authorized() or self.headers.get("X-Health-Token") != s.csrf):
            return self.reply(403, {"error": LOCKED})
        try:
            size = int(self.headers["Content-Length"])
            if (not 0 < size <= 16384 or self.headers.get_content_type() != "application/json"
                    or self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length")) != 1):
                raise ValueError
            body = json.loads(self.rfile.read(size).decode())
            if not isinstance(body, dict):
                raise ValueError
        except (TypeError, ValueError, RecursionError):
            return self.reply(400, {"error": "請核對送出的格式與長度。"})
        if self.path == "/unlock":
            if body.get("ticket") != s.ticket:
                return self.reply(403, LOCKED)
            return self.reply(200, {"ok": True}, cookie=s.session)
        with s.guard:
            if s.stopping:
                return self.reply(409, {"error": "網站正在關閉。"})
            if self.path == "/hub/stop":
                if body.get("confirmed") is not True:
                    return self.reply(400, {"error": "請先確認停站。"})
                s.stopping = True
                s.shutdown()
                return self.reply(200, {"stopped": True}, cookie="closed")
            with vault.writer(h, s.paths):
                result = s.personal(self.path[5:], body)
        self.reply(200, result)
