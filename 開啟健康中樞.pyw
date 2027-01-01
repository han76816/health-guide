"""使用 Windows Python 啟動器開啟本機網站。"""
import runpy
import sys
from pathlib import Path

scripts = Path(__file__).resolve().parent / "scripts"
sys.path.insert(0, str(scripts))
runpy.run_path(str(scripts / "desktop.py"), run_name="__main__")
