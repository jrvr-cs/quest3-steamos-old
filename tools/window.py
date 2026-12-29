import importlib.util
import subprocess
import sys

from common import ROOT

if importlib.util.find_spec("PIL") is None:
    if input("The Python package 'pillow' is needed. Install it for this user now? [y/N] ").strip().lower() not in ("y", "yes"):
        sys.exit("Nothing was installed.")
    subprocess.run([sys.executable, "-m", "pip", "install", "--user", "pillow"], check=True)
sys.exit(subprocess.run([sys.executable, str(ROOT / "tools" / "q3s_remote.py")]).returncode)
