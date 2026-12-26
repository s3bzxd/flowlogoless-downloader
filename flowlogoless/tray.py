"""The icon next to the Windows clock: keeps downloads going while the window is closed."""
from __future__ import annotations

from .config import APP_TITLE
import base64
import io
import os
import threading
import time

TIP_LIMIT = 127  # Windows cuts tray tooltips here (counted in UTF-16 units)


def _clip(text: str, limit: int) -> str:
    if len(text.encode("utf-16-le")) // 2 <= limit:
        return text
    while text and len(text.encode("utf-16-le")) // 2 > limit - 1:
        text = text[:-1]
    return text.rstrip() + "…"


def _clock(s: float) -> str:
    h, rem = divmod(int(s), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def summary(stats: dict, conv: float | None, done: int, failed: int) -> tuple[str, float | None]:
    """(tooltip text, overall percent or None) from the jobs' latest progress."""
    running = [j for j in stats.values() if j["state"] == "running"]
    waiting = sum(j["state"] == "waiting" for j in stats.values())
    paused = [j for j in stats.values() if j["state"] == "paused"]
    active = running or paused
    pct = sum(j["pct"] for j in active) / len(active) if active else conv
    lines = []
    if running:
        lines.append(" · ".join(b for b in (f"{len(running)} downloading", f"{waiting} waiting" if waiting else "",
                                            f"{len(paused)} paused" if paused else "") if b))
        speed = sum(j.get("speed") or 0 for j in running)
        eta = max((j.get("eta") or 0 for j in running), default=0)
        lines.append(" · ".join(b for b in (f"{int(pct)}%", f"{speed / 1048576:.1f} MB/s" if speed else "",
                                            f"{_clock(eta)} left" if eta else "") if b))
    elif paused:
        lines.append(f"{len(paused)} paused at {int(pct)}%")
    if conv is not None:
        lines.append(f"Converting {int(conv)}%")
    if done or failed:
        lines.append(" · ".join(b for b in (f"{done} done" if done else "", f"{failed} failed" if failed else "") if b))
    if not lines:
        lines.append("Idle")
    if len(running) == 1:  # the name goes last, so it is what gets cut if space runs out
        lines.append(running[0]["title"])
    elif not running:
        lines.insert(0, APP_TITLE)
    return _clip("\n".join(lines), TIP_LIMIT), pct


class Tray:
    def __init__(self, api, logo_png: str):
        self._api = api
        self._logo = logo_png
        self._icon = None

    def start(self) -> bool:
        """True when the icon is showing. Without it, closing the window must quit as usual."""
        if os.name != "nt":
            return False
        try:
            import pystray
            from PIL import Image
            self._base = Image.open(io.BytesIO(base64.b64decode(self._logo))).convert("RGBA").resize((64, 64))
            api, item = self._api, pystray.MenuItem
            menu = pystray.Menu(
                item("Open", lambda: api.show_window(), default=True),  # also a left click
                item("Pause all", lambda: api.pause_all()),
                item("Resume all", lambda: api.resume_all()),
                item("Open download folder", lambda: api.open_folder()),
                pystray.Menu.SEPARATOR,
                item("Quit", lambda: api.quit()))
            self._icon = pystray.Icon("flowlogoless", self._base, APP_TITLE, menu)
            self._icon.run_detached()
        except Exception as e:  # noqa: BLE001
            self._api.log("WARN", f"No tray icon: {e}")
            self._icon = None
            return False
        threading.Thread(target=self._refresh, daemon=True).start()
        return True

    def _picture(self, pct: float):
        """The logo with a progress bar along the bottom."""
        from PIL import ImageDraw
        img = self._base.copy()
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 50, 63, 63), fill=(10, 12, 18, 255))
        draw.rectangle((2, 52, 2 + int(59 * min(pct, 100) / 100), 61), fill=(61, 220, 132, 255))
        return img

    def _refresh(self) -> None:
        last_tip, last_step = None, None
        while self._icon:
            try:
                tip, pct = summary(*self._api._progress())
                step = None if pct is None else int(pct / 5)
                if tip != last_tip:
                    self._icon.title = last_tip = tip
                if step != last_step:
                    self._icon.icon = self._base if pct is None else self._picture(pct)
                    last_step = step
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1)

    def notify(self, text: str) -> None:
        if self._icon:
            try:
                self._icon.notify(_clip(text, 250), APP_TITLE)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        icon, self._icon = self._icon, None
        if icon:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001
                pass
