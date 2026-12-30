"""Design screens by asking, using the Claude Code that's already on this computer and signed in.

Claude only gets the workspace's design tools and permission to read files in
the workspace. It can't run commands, edit other files or reach the internet.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from .loader import LoadError
from .workspace import PICTURES, Workspace, server_config

STEPS = {
    "design_guide": "Reading the design guide", "find_tags": "Looking for tags", "describe_equipment": "Reading equipment details",
    "list_screens": "Checking what exists", "read_screen": "Opening a screen", "save_screen": "Drawing", "delete_screen": "Deleting a screen",
    "look_at_screen": "Looking at the result", "list_pictures": "Checking for pictures", "Read": "Reading the picture",
}
OFF = 'AI is switched off here (GWBKIT_NO_AI, or "ai": false in gwbkit.json). Everything else still works'
MAX_PICTURE = 20 * 1024 * 1024


def off(ws: Optional[Workspace] = None) -> bool:
    """Whether AI is switched off, for this computer (GWBKIT_NO_AI=1) or for this workspace ("ai": false)."""
    return os.environ.get("GWBKIT_NO_AI", "").strip().lower() not in ("", "0", "false", "no") or (
        ws is not None and ws.config.get("ai", True) is not True)


def available(ws: Optional[Workspace] = None) -> Optional[str]:
    return None if off(ws) else shutil.which(os.environ.get("GWBKIT_CLAUDE", "claude"))


def add_picture(ws: Workspace, source: str = "", name: str = "", data: bytes = b"") -> str:
    """Copy a picture into the workspace and return its name there."""
    if source:
        p = Path(source)
        if not p.is_file():
            raise LoadError(f"{source} does not exist")
        name, data = p.name, p.read_bytes()
    suffix = Path(name).suffix.lower()
    if suffix not in PICTURES:
        raise LoadError(f"{name} is not a picture this can read. Use {', '.join(PICTURES)}")
    if len(data) > MAX_PICTURE:
        raise LoadError(f"{name} is over 20 MB")
    stem = "".join(c if c.isalnum() or c in "-_" else "-" for c in Path(name).stem)[:60] or "picture"
    target = ws.root / "pictures" / (stem + suffix)
    n = 2
    while target.exists() and target.read_bytes() != data:
        target = ws.root / "pictures" / f"{stem}-{n}{suffix}"
        n += 1
    target.write_bytes(data)
    return target.name


def design(ws: Workspace, prompt: str, pictures: List[str] = (), session: str = "", model: str = "",  # type: ignore[assignment]
           started: Optional[Callable[[subprocess.Popen], Any]] = None) -> Iterator[Dict[str, Any]]:
    """Run one request. Yields {"type": "step", "text"} as it works, then one {"type": "done", "text", "error", "session"}."""
    if off(ws):
        raise LoadError(OFF)
    exe = available(ws)
    if not exe:
        raise LoadError("Claude Code isn't installed. Get it from https://code.claude.com, sign in once with `claude`, and try "
                        "again. The studio still works without it: you can add equipment and edit screens by hand")
    names = [add_picture(ws, p) for p in pictures]
    if names:
        prompt += "\n\nWork from " + " and ".join(f"pictures/{n}" for n in names) + ". Read it before anything else."
    handle, config = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(server_config(ws.root), f)
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--mcp-config", config, "--strict-mcp-config",
               "--tools", "Read", "--allowedTools", "mcp__gwbkit", "--permission-mode", "dontAsk", "--setting-sources", "user"]
        if session:
            cmd += ["--resume", session]
        if model:
            cmd += ["--model", model]
        from .workspace import INSTRUCTIONS
        # The rules go in with the request, so nothing long or user written is ever part of the command line.
        text = prompt if session else f"{INSTRUCTIONS}\n\n# What the person wants\n\n{prompt}"
        yield from _run(cmd, text, ws.root, started)
    finally:
        os.unlink(config)


def _run(cmd: List[str], text: str, cwd: Path, started) -> Iterator[Dict[str, Any]]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).parents[1]), os.environ.get("PYTHONPATH", "")]))}
    begin = time.monotonic()
    errors: List[str] = []
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(cwd),
                            env=env, encoding="utf-8", errors="replace")
    if started:
        started(proc)
    assert proc.stdin and proc.stdout and proc.stderr
    drain = threading.Thread(target=lambda: errors.extend(proc.stderr), daemon=True)  # type: ignore[arg-type]
    drain.start()
    done = None
    try:
        try:
            proc.stdin.write(text)
            proc.stdin.close()
        except OSError:
            pass            # it stopped early, and the reason is on stderr
        last = ""
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "assistant":
                for block in (msg.get("message") or {}).get("content") or []:
                    step = ""
                    if block.get("type") == "tool_use":
                        name = str(block.get("name", "")).rsplit("__", 1)[-1]
                        step = STEPS.get(name, "")
                        title = ((block.get("input") or {}).get("screen") or {})
                        if name == "save_screen" and isinstance(title, dict) and title.get("title"):
                            step = f"Drawing {title['title']}"
                        elif name == "find_tags" and (block.get("input") or {}).get("search"):
                            step = f"Looking for {block['input']['search']}"
                    if step and step != last:
                        last = step
                        yield {"type": "step", "text": step}
            elif msg.get("type") == "result":
                done = {"type": "done", "text": str(msg.get("result") or "").strip() or "Claude stopped without an answer.",
                        "error": bool(msg.get("is_error")), "session": msg.get("session_id", ""),
                        "seconds": round(time.monotonic() - begin)}
        proc.wait()
        drain.join(2)
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.stdout.close()
    yield done or {"type": "done", "error": True, "session": "", "seconds": round(time.monotonic() - begin),
                   "text": "".join(errors).strip()[-500:] or "Stopped."}
