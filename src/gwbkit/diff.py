"""Compare two backups or tag exports by meaning instead of by file."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List

from .loader import Backup, children, join

SECRET = re.compile(r"password|secret|token|credential|private.?key", re.I)


@dataclass
class Change:
    area: str      # device, UDT or tag
    kind: str      # added, removed or changed
    path: str
    setting: str = ""
    before: Any = None
    after: Any = None


def _flat(node: Any, prefix: str = "") -> Dict[str, Any]:
    if isinstance(node, dict) and node:
        out: Dict[str, Any] = {}
        for k, v in node.items():
            out.update(_flat(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return {prefix: node}


def _props(node: dict) -> Dict[str, Any]:
    plain = {k: v for k, v in node.items() if k not in ("tags", "name", "alarms")}
    out = _flat(plain) if plain else {}
    for n, a in enumerate(node.get("alarms") or []):
        if isinstance(a, dict):
            out.update(_flat({k: v for k, v in a.items() if k != "name"}, f"alarm {a.get('name', n)}"))
    return out


def _tree(path: str, node: dict, out: Dict[str, Dict[str, Any]]) -> None:
    path = join(path, str(node.get("name", "")))
    # A folder can be written in more than one file, so merge.
    out.setdefault(path, {}).update(_props(node))
    for c in children(node):
        _tree(path, c, out)


def _index(b: Backup) -> Dict[str, Dict[str, Dict[str, Any]]]:
    devices = {d.name: {"driver": d.driver, "enabled": d.enabled, **_flat(d.settings)} for d in b.devices.values()}
    udts: Dict[str, Dict[str, Any]] = {}
    tags: Dict[str, Dict[str, Any]] = {}
    for p in b.providers.values():
        for path, node in p.types.items():
            _tree(f"[{p.name}]" + path.rpartition("/")[0], node, udts)
        for folder, node in p.tags:
            _tree(f"[{p.name}]" + folder, node, tags)
    clean = lambda d: {k.replace("]/", "]", 1): v for k, v in d.items()}  # noqa: E731
    return {"device": devices, "UDT": clean(udts), "tag": clean(tags)}


def compare(old: Backup, new: Backup) -> List[Change]:
    changes: List[Change] = []
    a, b = _index(old), _index(new)
    areas = ["UDT", "tag"]
    if old.has_devices and new.has_devices:
        areas.insert(0, "device")
    for area in areas:
        x, y = a[area], b[area]
        for kind, here, there in (("removed", x, y), ("added", y, x)):
            gone = sorted(set(here) - set(there))
            top = set(gone)
            for path in gone:
                # Report the top of an added or removed branch, not every tag below it.
                parent = path.rpartition("/")[0]
                if area == "device" or not parent or parent not in top:
                    below = sum(p.startswith(path + "/") for p in gone) if area != "device" else 0
                    changes.append(Change(area, kind, path, f"and {below} tags below it" if below else ""))
        for path in sorted(set(x) & set(y)):
            for key in sorted(set(x[path]) | set(y[path])):
                before, after = x[path].get(key), y[path].get(key)
                if before != after:
                    if SECRET.search(key):
                        before = after = "(hidden)"
                    changes.append(Change(area, "changed", path, key, before, after))
    return changes


def _show(v: Any) -> str:
    text = "not set" if v is None else v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "..."


def as_text(changes: List[Change]) -> str:
    lines: List[str] = []
    last = None
    for c in changes:
        if c.area != last:
            lines += ([""] if lines else []) + [{"device": "DEVICES", "UDT": "UDT DEFINITIONS", "tag": "TAGS"}[c.area]]
            last = c.area
        if c.kind == "changed":
            lines.append(f"  ~ {c.path}  {c.setting}: {_show(c.before)} -> {_show(c.after)}")
        else:
            lines.append(f"  {'+' if c.kind == 'added' else '-'} {c.path}" + (f"  ({c.setting})" if c.setting else ""))
    counts = {k: sum(c.kind == k for c in changes) for k in ("added", "removed", "changed")}
    lines += [""] * bool(lines) + [f"{counts['added']} added, {counts['removed']} removed, {counts['changed']} settings changed"]
    return "\n".join(lines)
