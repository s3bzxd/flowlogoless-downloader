from __future__ import annotations

from .config import SPEED_URL
from .helpers import clean_error
import os
import socket
import threading
import time
import urllib.request


class SpeedTestMixin:
    """Part of Api (see engine.py)."""

    # ---- speed test --------------------------------------------------------
    def speed_test(self) -> bool:
        if self._speed_busy:
            return False
        self._speed_busy = True
        self._speed_cancel.clear()
        self._bg(self._speed_test)
        return True

    def speed_cancel(self) -> bool:
        self._speed_cancel.set()
        return True

    def _measure(self, phase: str, seconds: float, workers: int) -> float:
        """Run several transfers at once for a few seconds. Returns megabits per second."""
        total, errors, lock = [0], [], threading.Lock()
        stop = threading.Event()
        blob = os.urandom(1_000_000) if phase == "up" else None

        def add(n: int) -> None:
            with lock:
                total[0] += n

        def work() -> None:
            while not stop.is_set() and not self._speed_cancel.is_set():
                try:
                    url = f"{SPEED_URL}/__up" if blob else f"{SPEED_URL}/__down?bytes=25000000"
                    req = urllib.request.Request(url, data=blob, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        if blob:
                            r.read()
                            add(len(blob))
                        else:
                            while not stop.is_set() and not self._speed_cancel.is_set():
                                chunk = r.read(65536)
                                if not chunk:
                                    break
                                add(len(chunk))
                except Exception as e:  # noqa: BLE001
                    errors.append(e)
                    stop.wait(0.5)

        start = time.monotonic()
        for _ in range(workers):
            self._bg(work)
        mbps = 0.0
        while time.monotonic() - start < seconds and not self._speed_cancel.is_set():
            time.sleep(0.25)
            with lock:
                got = total[0]
            mbps = got * 8 / 1_000_000 / (time.monotonic() - start)
            self._emit("speed", {"state": "running", "phase": phase, "mbps": round(mbps, 1),
                                 "pct": min(100, int((time.monotonic() - start) / seconds * 100))})
        stop.set()
        if not total[0] and not self._speed_cancel.is_set():
            raise OSError(clean_error(errors[-1]) if errors else "no data received")
        return round(mbps, 1)

    def _speed_test(self) -> None:
        try:
            self._emit("speed", {"state": "running", "phase": "ping", "pct": 0})
            host = urllib.parse.urlparse(SPEED_URL)
            times = []
            for _ in range(5):
                t = time.monotonic()
                with socket.create_connection((host.hostname, host.port or 443), timeout=5):
                    times.append((time.monotonic() - t) * 1000)
            ping = round(sorted(times)[len(times) // 2])
            self._emit("speed", {"state": "running", "phase": "ping", "ping": ping, "pct": 100})
            down = self._measure("down", 8, 8)
            up = None if self._speed_cancel.is_set() else self._measure("up", 6, 4)
            if self._speed_cancel.is_set():
                self._emit("speed", {"state": "cancelled"})
                return
            self.log("INFO", f"Speed test: {down} Mbps down, {up} Mbps up, {ping} ms ping")
            self._emit("speed", {"state": "done", "ping": ping, "down": down, "up": up})
        except Exception as e:  # noqa: BLE001
            self.log("ERROR", f"Speed test failed: {clean_error(e)}")
            self._emit("speed", {"state": "error", "text": f"Speed test failed: {clean_error(e)}"})
        finally:
            self._speed_busy = False
