"""An MCP server, so an AI assistant can answer questions about backups and design screens.

Speaks JSON-RPC over stdin and stdout. It can only open files inside the folder
it was started with. On its own it is read only. With --design the folder is a
workspace, and the only thing it can write is that workspace's screens. Nothing
here connects to a gateway.
"""

from __future__ import annotations

import base64
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple, Type

from . import __version__
from .checks import run
from .diff import compare
from .loader import Backup, LoadError, load
from .model import instances, sections
from .udt import expand, params_of

VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LIMIT = 200


def _cut(rows: List[Any]) -> dict:
    out: Dict[str, Any] = {"total": len(rows), "items": rows[:LIMIT]}
    if len(rows) > LIMIT:
        out["note"] = f"Only the first {LIMIT} are shown. Narrow the search to see others."
    return out


class Tools:
    def __init__(self, root: str):
        self.root = Path(root).resolve()
        self.cache: Dict[Tuple[str, float], Backup] = {}

    def open(self, name: str) -> Backup:
        path = (self.root / name).resolve()
        if path != self.root and self.root not in path.parents:
            raise LoadError("that file is outside the folder this server was started with")
        key = (str(path), path.stat().st_mtime if path.exists() else 0)
        if key not in self.cache:
            self.cache = {key: load(str(path))} if len(self.cache) > 4 else {**self.cache, key: load(str(path))}
        return self.cache[key]

    def list_files(self) -> dict:
        """List the backups and JSON files that can be opened."""
        return _cut([{"file": f.relative_to(self.root).as_posix(), "bytes": f.stat().st_size}
                     for f in sorted(self.root.rglob("*"))
                     if f.suffix.lower() in (".gwbk", ".json") and f.is_file() and not f.is_symlink()])

    def check(self, file: str) -> dict:
        """Find configuration mistakes: duplicate devices, bad UDT parameters, leftover overrides and more."""
        b = self.open(file)
        return {**_cut([f.as_dict() for f in run(b)]), "notes": b.notes}

    def list_devices(self, file: str) -> dict:
        """List the device connections with driver, address and whether each is enabled."""
        return _cut([{"name": d.name, "driver": d.driver, "host": d.host, "port": d.port, "enabled": d.enabled}
                     for d in self.open(file).devices.values()])

    def list_instances(self, file: str, search: str = "") -> dict:
        """List UDT instances with their type and parameters. search matches the path or the type."""
        found, missing = instances(self.open(file))
        s = search.lower()
        out = _cut([{"path": i.full, "udt": i.type_path, "parameters": params_of(i.node)} for i in found
                    if s in i.full.lower() or s in i.type_path.lower()])
        return {**out, "definition_missing": missing[:LIMIT]}

    def describe_udt(self, file: str, udt: str) -> dict:
        """Show one UDT: its members, units, ranges, alarm limits and descriptions."""
        for p in self.open(file).providers.values():
            if udt in p.types:
                return {"udt": udt, "parameters": params_of(p.types[udt]),
                        "members": [asdict(m) for _, g in sections(p, udt) for m in g]}
        raise LoadError(f'no UDT called "{udt}"')

    def find_address(self, file: str, search: str) -> dict:
        """Find which tags read an address or device, with parameters filled in, e.g. "HR100" or "Line1"."""
        s = search.lower()
        return _cut([{"tag": t.path, "address": t.item} for i in instances(self.open(file))[0]
                     for t in expand(i.provider, i.full, i.node) if s in t.item.lower() or s in t.path.lower()])

    def compare(self, old: str, new: str) -> dict:
        """List what changed between two backups or tag exports."""
        return _cut([asdict(c) for c in compare(self.open(old), self.open(new))])


SCHEMAS = {
    "list_files": ({}, []),
    "check": ({"file": "File to open, relative to the server's folder"}, ["file"]),
    "list_devices": ({"file": "File to open"}, ["file"]),
    "list_instances": ({"file": "File to open", "search": "Part of a path or UDT name"}, ["file"]),
    "describe_udt": ({"file": "File to open", "udt": "Full UDT name, with its folder"}, ["file", "udt"]),
    "find_address": ({"file": "File to open", "search": "Part of an address, device or tag path"}, ["file", "search"]),
    "compare": ({"old": "The earlier file", "new": "The later file"}, ["old", "new"]),
}


class Design:
    """The tools for designing screens in a workspace."""

    schemas: Dict[str, Tuple[Dict[str, str], List[str]]] = {
        "design_guide": ({}, []),
        "find_tags": ({"search": "Words to look for in the path, UDT or description. Leave out to list all equipment"}, []),
        "describe_equipment": ({"path": "Full path of a UDT instance, such as [default]Area/Pump 1"}, ["path"]),
        "list_screens": ({}, []),
        "read_screen": ({"name": "Screen name"}, ["name"]),
        "save_screen": ({"screen": "The whole screen, as an object"}, ["screen"]),
        "delete_screen": ({"name": "Screen name"}, ["name"]),
        "look_at_screen": ({"name": "Screen name"}, ["name"]),
        "list_pictures": ({}, []),
    }

    def __init__(self, root: str):
        from .workspace import Workspace
        self.ws = Workspace(root)

    def design_guide(self) -> str:
        """How to write a screen: every item, symbol and rule. Read this before writing one."""
        from .screens import guide
        return guide()

    def find_tags(self, search: str = "") -> dict:
        """Find equipment and tags by words in their path, UDT or description."""
        _, index = self.ws.tags()
        if not index.known:
            return {"note": "This workspace has no tag file, so screens can be drawn but tag paths can't be checked."}
        words = search.lower().split()
        hit = lambda *text: all(any(w in t.lower() for t in text) for w in words)  # noqa: E731
        equipment = [{"path": i.full, "udt": i.type_path} for i in index.items.values() if hit(i.full, i.type_path)]
        tags = [{"path": p, "type": m.kind, "units": m.units, "about": m.doc} for p, m in index.members.items()
                if words and hit(p, m.doc)]
        return {"equipment": _cut(equipment), **({"tags": _cut(tags[:60])} if words else {})}

    def describe_equipment(self, path: str) -> dict:
        """The members of one piece of equipment: type, units, range, limits and description."""
        _, index = self.ws.tags()
        if path not in index.items:
            raise LoadError(f'no equipment at "{path}". {index.near(path)}')
        keep = ("path", "kind", "units", "low", "high", "low_limit", "high_limit", "has_alarm", "history", "doc", "read_only")
        return {"udt": index.items[path].type_path,
                "members": [{k: v for k, v in asdict(m).items() if k in keep and v not in (None, "", False)} for m in index.of(path)]}

    def list_screens(self) -> dict:
        """The screens in this workspace."""
        return _cut(self.ws.names())

    def read_screen(self, name: str) -> Any:
        """A saved screen, to change it and save it again."""
        return self.ws.read(name)

    def save_screen(self, screen: dict) -> dict:
        """Check a screen and save it under its title. Nothing is saved while it has errors; each comes with a fix."""
        name, issues, layout = self.ws.save(screen)
        return {"saved": name or False, "issues": issues, "layout": layout}

    def delete_screen(self, name: str) -> dict:
        """Delete a screen."""
        self.ws.read(name)
        self.ws.delete(name)
        return {"deleted": name}

    def look_at_screen(self, name: str) -> bytes:
        """A picture of a saved screen with made up values. Always look before saying a screen is done."""
        return self.ws.picture(name)

    def list_pictures(self) -> dict:
        """Pictures the person added, such as a P&ID or an old screen. Open them with your file reading tool."""
        from .workspace import PICTURES
        return _cut([str(f) for f in sorted((self.ws.root / "pictures").iterdir()) if f.suffix.lower() in PICTURES])


Tools.schemas = SCHEMAS     # type: ignore[attr-defined]


def tool_list(kind: Type[Any] = Tools) -> List[dict]:
    writes = ("save_screen", "delete_screen")
    return [{"name": n, "description": (getattr(kind, n).__doc__ or "").strip(),
             "inputSchema": {"type": "object", "required": need, "additionalProperties": False,
                             "properties": {k: {"type": "object" if k == "screen" else "string", "description": d}
                                            for k, d in props.items()}},
             "annotations": {"readOnlyHint": n not in writes, "destructiveHint": n == "delete_screen", "openWorldHint": False}}
            for n, (props, need) in kind.schemas.items()]


def handle(tools: Any, msg: Any) -> Any:
    """The reply to one message, or None when it doesn't need one."""
    if not isinstance(msg, dict) or "method" not in msg:
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "not a request"}}
    if "id" not in msg:
        return None

    def reply(**kw: Any) -> dict:
        return {"jsonrpc": "2.0", "id": msg["id"], **kw}

    method = msg["method"]
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return reply(result={"protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                             "capabilities": {"tools": {}}, "serverInfo": {"name": "gwbkit", "version": __version__}})
    if method == "ping":
        return reply(result={})
    if method == "tools/list":
        return reply(result={"tools": tool_list(type(tools))})
    if method != "tools/call":
        return reply(error={"code": -32601, "message": f"unknown method {method}"})
    name, args = params.get("name"), params.get("arguments") or {}
    if name not in tools.schemas:
        return reply(error={"code": -32602, "message": f"unknown tool {name}"})
    props, need = tools.schemas[name]
    if not isinstance(args, dict) or set(args) - set(props) or set(need) - set(args) or any(
            not isinstance(v, dict if k == "screen" else str) for k, v in args.items()):
        return reply(error={"code": -32602, "message": f"{name} needs {need or 'no arguments'}"})
    call: Callable[..., Any] = getattr(tools, name)
    try:
        out = call(**args)
    except (LoadError, OSError) as e:
        return reply(result={"content": [{"type": "text", "text": str(e)}], "isError": True})
    if isinstance(out, bytes):
        content = {"type": "image", "data": base64.b64encode(out).decode(), "mimeType": "image/png"}
    else:
        content = {"type": "text", "text": out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)}
    return reply(result={"content": [content], "isError": False})


def serve(root: str, design: bool = False) -> None:
    if design:
        from . import ai
        from .workspace import Workspace
        if ai.off(Workspace(root)):
            raise LoadError(ai.OFF)
    tools = Design(root) if design else Tools(root)
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            out = handle(tools, json.loads(line))
        except json.JSONDecodeError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "not valid JSON"}}
        if out is not None:
            print(json.dumps(out), flush=True)
