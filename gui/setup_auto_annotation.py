"""Explicit online installer. Activate only after the isolated GPU smoke test."""

import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.request
import venv
from pathlib import Path

from detector_client import BASE, DIGEST, WEIGHTS, Worker


def activate(folder):
    worker = Worker(folder)
    try:
        print("Verified MegaDetector on", worker.device)
    finally:
        worker.close()
    pointer = folder / "active.tmp"
    pointer.write_text(folder.name)
    pointer.replace(folder.parent / "active.txt")


def install():
    if sys.version_info[:2] != (3, 10) or struct.calcsize("P") != 8:
        raise RuntimeError("Install 64-bit Python 3.10 for detector setup.")
    BASE.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="md5a-", dir=BASE))
    print("Installing into", folder)
    venv.create(folder / "env", with_pip=True)
    python = folder / "env/Scripts/python.exe"
    subprocess.run(
        [
            python,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-index",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            Path(__file__).with_name("detector.lock"),
        ],
        check=True,
    )
    weights = folder / "md.pt"
    with urllib.request.urlopen(WEIGHTS, timeout=120) as source, weights.open("xb") as out:
        shutil.copyfileobj(source, out)
    if hashlib.sha256(weights.read_bytes()).hexdigest() != DIGEST:
        raise RuntimeError("Invalid MegaDetector download.")
    activate(folder)


if __name__ == "__main__":
    install()
