"""桌面入口。重複開啟時核對目前執行個體，絕不把通行碼送給占用埠的其他網站。"""
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import webbrowser

import webui


def existing_ticket(port, path):
    conn = http.client.HTTPConnection(webui.HOST, port, timeout=3)
    try:
        conn.request("GET", "/api/site")
        reply = conn.getresponse()
        if reply.status == 200:
            info = json.loads(reply.read(1024))
            ticket = path.read_text(encoding="ascii")
            if info == {"app": "Health-Agent", "instance": hashlib.sha256(ticket.encode()).hexdigest()}:
                return ticket
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    raise RuntimeError(f"無法確認本機連接埠 {port} 上的網站。請稍後重試，或確認是否已被占用。")


def launch(port=webui.PORT, root=webui.ROOT, *, open_browser=True):
    folder = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local")) / "Health-Agent"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    instance = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]
    path = folder / f"{instance}-{port}.session"

    def show(ticket):
        if not open_browser:
            return
        address = f"http://{webui.HOST}:{port}/start#{ticket}"
        if os.name == "nt":
            os.startfile(address)
        else:
            webbrowser.open(address)

    try:
        server = webui.Server(root, port)
    except OSError:
        show(existing_ticket(port, path))
        return
    with server:
        path.write_text(server.ticket, encoding="ascii")
        show(server.ticket)
        server.serve_forever(poll_interval=0.15)


if __name__ == "__main__":
    try:
        launch()
    except Exception as exc:
        if os.name != "nt":
            raise
        ctypes.windll.user32.MessageBoxW(None, f"無法開啟健康中樞。\n{exc}", "健康中樞", 0x10)
