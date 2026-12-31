"""Bounded communication with the optional, independently installed detector."""

import json
import os
import queue
import subprocess
import threading
from collections import deque
from pathlib import Path

MODEL = "MegaDetector v5a.0.1"
DIGEST = "fe3e90e4b1955821ab7c1f88b446dc0c8cb25e109fdd1872916a55305294a5ef"
WEIGHTS = "https://github.com/agentmorris/MegaDetector/releases/download/v5.0/md_v5a.0.1.pt"
BASE = (
    Path(
        os.environ.get("OUTDOOR_VISION_APP_DATA")
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "OutdoorVisionCV"
    )
    / "detector"
)


class DetectorError(RuntimeError):
    pass


class Worker:
    def __init__(self, folder=None):
        self.process = None
        if folder is None:
            try:
                name = (BASE / "active.txt").read_text().strip()
                if not name or Path(name).name != name or name == "..":
                    raise ValueError()
                folder = BASE / name
            except (OSError, ValueError):
                raise DetectorError(
                    "Run setup_auto_annotation.bat once to install MegaDetector."
                ) from None
        self.messages = queue.Queue(2)
        self.logs = deque(maxlen=5)
        try:
            self.process = subprocess.Popen(
                [
                    folder / "env/Scripts/python.exe",
                    "-I",
                    "-u",
                    Path(__file__).with_name("megadetector_worker.py"),
                    folder / "md.pt",
                    DIGEST,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            threading.Thread(target=self._read, daemon=True).start()
            threading.Thread(target=self._log, daemon=True).start()
            ready = self._receive()
            self.device = ready["device"]
            if not ready.get("cuda"):
                raise DetectorError("CUDA unavailable")
        except Exception:
            self.close()
            raise

    def _log(self):
        for line in iter(lambda: self.process.stderr.readline(2048), b""):
            self.logs.append(line.decode(errors="replace"))

    def _read(self):
        while True:
            data = self.process.stdout.readline(1048577)
            try:
                self.messages.put_nowait(data)
            except queue.Full:
                self.process.kill()
                return
            if not data or len(data) > 1048576:
                return

    def _receive(self):
        try:
            data = self.messages.get(timeout=120)
            if not data or len(data) > 1048576:
                raise DetectorError("Detector stopped. " + "".join(self.logs)[-600:])
            result = json.loads(data)
            if result.get("fatal"):
                raise DetectorError(result["fatal"])
            if result.get("version") != 1 or result.get("model") != DIGEST:
                raise DetectorError("Detector protocol or model mismatch.")
            return result
        except queue.Empty:
            raise DetectorError("Detector timed out. Resume to retry.") from None
        except (ValueError, AttributeError) as exc:
            raise DetectorError("Invalid detector response.") from exc

    def detect(self, batch, image, attempt, path, sha, threshold):
        ids = [batch, image, attempt]
        data = (
            json.dumps(dict(version=1, ids=ids, path=str(path), sha=sha, threshold=threshold)).encode()
            + b"\n"
        )
        if len(data) > 65536:
            raise ValueError("Path too long")
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except OSError as exc:
            raise DetectorError("Detector disconnected.") from exc
        reply = self._receive()
        if reply.get("ids") != ids or reply.get("device") != self.device:
            raise DetectorError("Unexpected detector result.")
        if "error" in reply:
            raise ValueError(reply["error"])
        if (
            not isinstance(reply.get("detections"), list)
            or len(reply.get("dimensions", [])) != 5
            or any(not isinstance(row, list) or len(row) != 6 for row in reply["detections"])
        ):
            raise DetectorError("Invalid detector payload.")
        return reply

    def close(self):
        if self.process:
            try:
                self.process.stdin.close()
                self.process.wait(timeout=4)
            except (subprocess.TimeoutExpired, OSError):
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
            self.process.stderr.close()
