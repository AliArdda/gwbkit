"""Take a picture of a page with whatever Chrome, Edge or Chromium is installed."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from .loader import LoadError

NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge")
PLACES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
)


def browser() -> Optional[str]:
    if os.environ.get("GWBKIT_BROWSER"):
        return os.environ["GWBKIT_BROWSER"]
    for n in NAMES:
        hit = shutil.which(n)
        if hit:
            return hit
    return next((p for p in map(os.path.expandvars, PLACES) if os.path.isfile(p)), None)


def take(html: str, page: str, width: int, height: int) -> bytes:
    """A PNG of one page of a preview."""
    exe = browser()
    if not exe:
        raise LoadError("no Chrome, Edge or Chromium found. Install one, or set GWBKIT_BROWSER to its path")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if _py310() else tempfile.TemporaryDirectory() as folder:
        source, out = Path(folder) / "p.html", Path(folder) / "p.png"
        source.write_text(html, encoding="utf-8")
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars", "--mute-audio",
               f"--user-data-dir={Path(folder) / 'profile'}", f"--window-size={width},{height}", "--virtual-time-budget=1500",
               f"--screenshot={out}", f"{source.as_uri()}?bare#{page}"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            cmd.insert(1, "--no-sandbox")       # Chrome won't start as root otherwise, which is common in containers
        try:
            run = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
        except subprocess.TimeoutExpired as e:
            raise LoadError("the browser took too long to draw the screen") from e
        if not out.exists():
            raise LoadError("the browser couldn't draw the screen: " + run.stderr.decode(errors="replace").strip()[-300:])
        return out.read_bytes()


def _py310() -> bool:
    import sys
    return sys.version_info >= (3, 10)
