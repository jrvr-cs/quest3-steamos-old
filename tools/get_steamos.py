import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from common import ROOT

BASE = "https://steamdeck-images.steamos.cloud/vr"
BUILD = f"{BASE}/20261217.6101148/deckard-20261217.6101148-0.5.12"
SHA256 = "f03ef918f226eb76ad99222542c5321daeceb7dc01e397ed92b0aa97801d3503"
SPACE = 25 * 2**30


def seven_zip():
    for place in (shutil.which("7z"), shutil.which("7zz"), "C:/Program Files/7-Zip/7z.exe", "C:/Program Files (x86)/7-Zip/7z.exe"):
        if place and Path(place).is_file():
            return str(place)
    sys.exit("7-Zip was not found")


def main():
    out = ROOT / "steamos"
    out.mkdir(exist_ok=True)
    disk, index, bundle = out / "disk.img", out / "rootfs.img.caibx", out / "bundle.raucb"
    if disk.exists():
        sys.exit(f"{disk} exists already. Delete it, disk.img.changes and disk.img.more to start again.")
    if shutil.disk_usage(out).free < SPACE:
        sys.exit("25 GB of free space are needed")
    try:
        import zstandard
    except ImportError:
        if input("The Python package 'zstandard' is needed. Install it for this user now? [y/N] ").strip().lower() not in ("y", "yes"):
            sys.exit("Nothing was downloaded.")
        subprocess.run([sys.executable, "-m", "pip", "install", "--user", "zstandard"], check=True)
    if not index.exists():
        print("Downloading Valve's SteamOS 0.5.12 index ...")
        with urllib.request.urlopen(BUILD + ".raucb", timeout=60) as source, open(bundle, "wb") as target:
            shutil.copyfileobj(source, target)
        subprocess.run([seven_zip(), "e", "-y", f"-o{out}", str(bundle), index.name, "-r"], check=False, stdout=subprocess.DEVNULL)
        if not index.exists():
            sys.exit("7-Zip could not read Valve's bundle. A newer 7-Zip may be needed.")
        bundle.unlink()
    partial = out / "disk.partial"
    done = subprocess.run([sys.executable, str(ROOT / "tools" / "steamos_fetch.py"), "--raw", "--caibx", str(index), "--out", str(partial),
                           "--store", BUILD + ".castr", "--store", f"{BASE}/chunks.castr", "--sha256", SHA256])
    if done.returncode:
        sys.exit("SteamOS was not downloaded completely")
    os.replace(partial, disk)
    print(f"SteamOS is ready: {disk}")


if __name__ == "__main__":
    main()
