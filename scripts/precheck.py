"""提交或推送前檢查會進版本紀錄的檔案，避免個人資料外流。有問題時結束代碼為 1。

自己要擋的字詞（姓名、藥名、院所等）寫在 config/blocklist.txt，一行一個正規表示式；該檔不進 Git。
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_PATH = re.compile(r"^(data|archive|inbox|output|demo|\.claude)/|^config/(local\.json|blocklist\.txt)$"
                          r"|^CLAUDE\.local\.md$|^(?!config/test_catalog\.csv$).*\.csv$"
                          r"|\.(jpe?g|png|heic|tiff?|bmp|webp|pdf|zip)$", re.I)
PATTERNS = {
    "電子郵件": re.compile(r"[\w.+-]+@(?!users\.noreply\.github\.com|example\.|anthropic\.com)[\w-]+\.[A-Za-z]{2,}"),
    "身分證字號": re.compile(r"(?<![A-Za-z0-9])[A-Z][12]\d{8}(?!\d)"),
    "手機號碼": re.compile(r"(?<!\d)09\d{2}-?\d{3}-?\d{3}(?!\d)"),
    "個人資料夾路徑": re.compile(r"[A-Za-z]:[\\/]Users[\\/]\w"),
}


def git(*args):
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=ROOT, check=True,
                          capture_output=True, encoding="utf-8").stdout


def main():
    patterns = dict(PATTERNS)
    block = ROOT / "config" / "blocklist.txt"
    if block.is_file():
        words = [x.strip() for x in block.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        if words:
            patterns["自訂字詞"] = re.compile("|".join(words), re.I)
    problems = []
    files = git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    for name in files:
        if PRIVATE_PATH.search(name):
            problems.append(f"{name}：不應進版本紀錄的檔案")
            continue
        path = ROOT / name
        if name.endswith(".ico") or not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
            problems += [f"{name}:{number}：{label}" for label, rx in patterns.items() if rx.search(line)]
    emails = git("log", "--all", "--format=%ae%n%ce").split() if git("rev-list", "--all").strip() else []
    allowed = {"noreply@" + host for host in ("github.com", "anthropic.com")}  # GitHub 網頁合併與助理提交
    emails = [e for e in emails if e not in allowed and not e.endswith("@users.noreply.github.com")]
    problems += [f"版本紀錄使用了非 noreply 信箱（{len(emails)} 筆）"] \
        if emails else []
    print("\n".join(problems) or f"檢查通過，共 {len(files)} 個檔案。")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
