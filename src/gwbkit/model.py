"""A simple description of each UDT and instance, shared by pages, docs and the simulator."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .loader import Backup, Provider, children, join, walk
from .udt import MAX_DEPTH, chain, find_type, merge

NUMERIC = {"Int1", "Int2", "Int4", "Int8", "Float4", "Float8"}
TEXT = {"String", "Text", "DateTime"}


# Input registers and discrete inputs, with or without a unit and parameters: 1.DI5, {Unit}.IRF{Base+1}
INPUT = re.compile(r"\](?:[^\].]*\.)?(DI|IR(?:BCD_32|BCD|UI_64|I_64|UI|US|I|F|D|S)?)(?=[\d{])", re.I)


@dataclass
class Member:
    path: str            # relative to the UDT instance
    name: str
    kind: str            # number, bool or text
    data_type: str
    units: str = ""
    low: Optional[float] = None
    high: Optional[float] = None
    low_limit: Optional[float] = None
    high_limit: Optional[float] = None
    alarm_when: Optional[bool] = None   # for booleans: the value that is abnormal
    has_alarm: bool = False
    priority: int = 0    # of its most serious alarm: 1 low, 2 medium, 3 high, 4 critical
    history: bool = False
    fmt: str = ""
    doc: str = ""
    read_only: str = ""  # why it can't be written, if that's certain from the file

    @property
    def scaled(self) -> bool:
        return self.low is not None and self.high is not None and self.high > self.low


@dataclass
class Item:
    """One UDT instance in the tag tree."""
    provider: Provider
    path: str            # without the provider
    type_path: str
    node: dict

    @property
    def full(self) -> str:
        return f"[{self.provider.name}]{self.path}"

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


def instances(backup: Backup) -> Tuple[List[Item], List[str]]:
    """All instances with a known definition, and the paths of those without one."""
    found, orphans = [], []
    for p in backup.providers.values():
        for folder, root in p.tags:
            for path, node in walk(folder, root):
                if node.get("tagType") != "UdtInstance":
                    continue
                t = find_type(p, node.get("typeId"))
                if t is None:
                    orphans.append(f"[{p.name}]{path}")
                else:
                    found.append(Item(p, path, t, node))
    return found, orphans


def _number(v: Any) -> Optional[float]:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _text(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def describe_member(path: str, n: dict) -> Optional[Member]:
    dtype = n.get("dataType", "Int4")
    if n.get("enabled") is False or not isinstance(dtype, str):
        return None
    kind = "number" if dtype in NUMERIC else "bool" if dtype == "Boolean" else "text" if dtype in TEXT else ""
    if not kind:
        return None
    m = Member(path, str(n.get("name", "")), kind, dtype, units=_text(n.get("engUnit")),
               low=_number(n.get("engLow")), high=_number(n.get("engHigh")),
               history=n.get("historyEnabled") is True, doc=_text(n.get("documentation") or n.get("tooltip")))
    path_text = n.get("opcItemPath")
    path_text = path_text.get("binding") if isinstance(path_text, dict) else path_text
    found = INPUT.search(path_text) if isinstance(path_text, str) else None
    if n.get("readOnly") is True:
        m.read_only = "the tag is set to read only"
    elif found:
        m.read_only = f"it's a Modbus {'discrete input' if found[1].upper() == 'DI' else 'input register'}"
    elif n.get("valueSource") in ("expr", "db"):
        m.read_only = "its value comes from an expression or a query"
    if m.high is not None and m.low is None:
        m.low = 0
    m.fmt = _text(n.get("formatString")) or ("#,##0" if dtype.startswith("Int") else "#,##0.0")
    for a in n.get("alarms") or []:
        if not isinstance(a, dict) or a.get("enabled") is False:
            continue
        m.has_alarm = True
        level = a.get("priority", "Low")
        m.priority = max(m.priority, {"medium": 2, "high": 3, "critical": 4}.get(level.lower(), 1) if isinstance(level, str) else 1)
        mode, point = a.get("mode", "Equality"), _number(a.get("setpointA"))
        if kind == "bool":
            if mode in ("WhenTrue", "WhenFalse"):
                m.alarm_when = mode == "WhenTrue"
            elif mode == "Equality" and not isinstance(a.get("setpointA"), dict):
                m.alarm_when = bool(point or 0)
        elif point is not None and mode == "AboveValue":
            m.high_limit = point if m.high_limit is None else min(point, m.high_limit)
        elif point is not None and mode == "BelowValue":
            m.low_limit = point if m.low_limit is None else max(point, m.low_limit)
    return m


def sections(provider: Provider, type_path: str, prefix: str = "", title: str = "",
             depth: int = 0) -> List[Tuple[str, List[Member]]]:
    """The members of a UDT, grouped by folder or nested UDT."""
    nodes: List[dict] = []
    for d in chain(provider, type_path):
        nodes = merge(nodes, children(d))
    return _sections(provider, nodes, prefix, title, depth)


def _sections(provider, nodes, prefix, title, depth) -> List[Tuple[str, List[Member]]]:
    own: List[Member] = []
    rest: List[Tuple[str, List[Member]]] = []
    for n in nodes:
        name = str(n.get("name", ""))
        path = join(prefix, name)
        sub = f"{title} / {name}" if title else name
        if n.get("tagType") == "UdtInstance":
            t = find_type(provider, n.get("typeId"))
            if t and depth < MAX_DEPTH and depth < 6:
                rest += sections(provider, t, path, sub, depth + 1)
        elif children(n):
            rest += _sections(provider, children(n), path, sub, depth)
        elif n.get("tagType", "AtomicTag") == "AtomicTag":
            m = describe_member(path, n)
            if m:
                own.append(m)
    return ([(title, own)] if own else []) + rest


def key_members(members: List[Member]) -> List[Member]:
    """The few members worth showing on a small tile: alarmed first, then scaled, then the rest."""
    def rank(m: Member) -> Tuple[int, int]:
        return (0 if m.has_alarm else 1 if m.scaled else 2 if m.units or m.history else 3, m.path.count("/"))

    numbers = sorted((m for m in members if m.kind == "number"), key=rank)[:3]
    bools = sorted((m for m in members if m.kind == "bool"), key=rank)[:3]
    keep = {id(m) for m in numbers + bools}
    return [m for m in members if id(m) in keep]
