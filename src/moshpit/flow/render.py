"""Render an HTML mockup to a PNG with headless Chrome. file:// only, the network is blocked."""

import glob
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

DESKTOP = (1440, 900)
PHONE = (390, 844)
TIMEOUT_S = 30


class RenderError(Exception):
    pass


def find_chrome() -> str | None:
    """MOSHPIT_CHROME, then Chrome or Chromium on PATH, then a Playwright chromium."""
    env = os.environ.get("MOSHPIT_CHROME")
    if env and Path(env).exists():
        return env
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    pw = sorted(glob.glob(str(Path.home() / ".cache/ms-playwright/chromium-*/chrome-linux*/chrome")))
    return pw[-1] if pw else None


def render_png(html: Path, png: Path, size: tuple[int, int] = DESKTOP) -> None:
    chrome = find_chrome()
    if not chrome:
        raise RenderError("no Chrome or Chromium found (set MOSHPIT_CHROME)")
    png.parent.mkdir(parents=True, exist_ok=True)
    png.unlink(missing_ok=True)  # a failed render must not leave an old picture
    with tempfile.TemporaryDirectory(prefix="moshpit-chrome-") as profile:
        cmd = [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
               "--disable-extensions", "--host-resolver-rules=MAP * ~NOTFOUND",  # no network at all
               f"--user-data-dir={profile}", f"--window-size={size[0]},{size[1]}",
               "--virtual-time-budget=2000", f"--screenshot={png}", html.resolve().as_uri()]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise RenderError(f"Chrome timed out after {TIMEOUT_S}s")
    if not png.exists() or png.stat().st_size == 0:
        raise RenderError(f"Chrome made no screenshot: {r.stderr.strip()[-200:]}")
