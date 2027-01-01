"""離線完整備份、驗證、另存還原與單一寫入鎖。"""
import datetime as dt
import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path

import care


@contextmanager
def writer(h, p):
    # 鎖定常駐的空檔案，程序結束即釋放，不需要刪除鎖檔。
    with (p.root / ".health.lock").open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise h.HealthError("已有另一個作業在進行，請稍後再試。") from exc
        yield


def register(sub, h):
    snap = sub.add_parser("snapshot", help="在指定的本機資料夾建立完整備份")
    snap.add_argument("--destination", help="預設放在 data/backups")
    snap.set_defaults(fn=lambda p, args: snapshot(h, p, args.destination))
    check = sub.add_parser("check-backup", help="檢查完整備份，可另外還原到新資料夾")
    check.add_argument("folder")
    check.add_argument("--restore-to", help="必須是不存在的新資料夾")
    check.set_defaults(fn=lambda p, args: check_backup(h, p, args.folder, args.restore_to))


def local(h, name):
    path = Path(name).resolve()
    if str(path).startswith(("//", "\\\\")):
        raise h.HealthError("請使用本機磁碟。")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise h.HealthError("僅可使用本機硬碟或隨身碟。")
    return path


def payload(h, p):
    # 只信任程式列出的資料檔。還原時不拿清單中的路徑組合檔名。
    paths = [q for q, _ in p.tables()] + [p.catalog]
    paths += [q for q in (p.data / "ai_notes.md", *p.personal()) if q.is_file()]
    paths += [q for q in p.done.glob("*/*") if q.is_file() and q.suffix in (".md", ".csv")]
    paths += [q for q in p.archive.rglob("*") if q.is_file()]
    for q in paths:
        if not q.is_file() or q.resolve() != q:
            raise h.HealthError("備份所需檔案缺少或為外部連結，請先核對。")
    return {q.relative_to(p.root).as_posix(): q for q in paths}


def checksums(h, p):
    return {key: h.sha256(path) for key, path in payload(h, p).items()}


def duplicate(h, source, target):
    files = payload(h, source)
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise h.HealthError("目標已存在，請選擇全新的資料夾。") from exc
    for key, q in files.items():
        dest = target / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(q, dest)


def snapshot(h, p, destination):
    parent = local(h, destination or p.backups)
    if parent.is_relative_to(p.root) and not parent.is_relative_to(p.backups):
        raise h.HealthError("專案內的備份只可放在 data/backups。")
    if h.cmd_verify(p, None):
        raise h.HealthError("資料尚未通過驗證，未建立備份。")
    now = dt.datetime.now()
    target = parent / now.strftime("health-%Y%m%d-%H%M%S-%f")
    manifest = checksums(h, p)
    duplicate(h, p, target)
    if manifest != checksums(h, h.Paths(target)):
        raise h.HealthError("複製後內容不一致，不可使用這份備份。")
    (target / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    status = p.data / "backup_status.csv"
    fields = ["created", "version", "other_drive"]
    prev = h.read_csv(status, fields) if status.is_file() else []
    stamp = now.strftime("%Y-%m-%d %H:%M")
    other = stamp if target.anchor.lower() != p.root.anchor.lower() else (prev[-1]["other_drive"] if prev else "")
    h.write_csv(status, fields, [dict(created=stamp, version=care.version(h, p), other_drive=other)])
    print(f"已建立並核對 {len(manifest)} 個檔案。備份位置 {target}")
    h.refresh(p)


def check_backup(h, p, folder, restore_to):
    base = local(h, folder)
    src = h.Paths(base)
    try:
        expected = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise h.HealthError("無法讀取備份清單。") from exc
    if not expected or checksums(h, src) != expected:
        raise h.HealthError("備份內容與清單不符，停止還原。")
    if h.cmd_verify(src, None):
        raise h.HealthError("備份資料未通過完整性檢查。")
    print(f"備份清單核對通過，共 {len(expected)} 個檔案。")
    if restore_to:
        target = local(h, restore_to)
        if target.is_relative_to(p.root) or target.is_relative_to(base):
            raise h.HealthError("請在專案與備份以外選擇全新的資料夾。")
        duplicate(h, src, target)
        restored = h.Paths(target)
        if checksums(h, restored) != expected or h.cmd_verify(restored, None):
            raise h.HealthError("還原副本未通過核對，不可使用。")
        print(f"已還原並驗證獨立資料副本 {target}。原專案未變動。")


def status(h, p):
    path = p.data / "backup_status.csv"
    if not path.exists():
        return "尚無完整備份紀錄。日常寫入前的備份只包含資料表等檔案。"
    rows = h.read_csv(path, ["created", "version", "other_drive"])
    if not rows:
        return "未找到備份紀錄。"
    row = rows[-1]
    changed = "，之後資料已更新" if row["version"] != care.version(h, p) else ""
    return f"上次建立並核對完整備份 {row['created']}{changed}。其他磁碟的備份紀錄 {row['other_drive'] or '尚無'}。"
