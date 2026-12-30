"""Turn a Studio 5000 L5X export into an Ignition tag import (UDT definitions and instances)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .loader import LoadError

ATOMIC = {
    "BOOL": "Boolean", "BIT": "Boolean", "SINT": "Int1", "INT": "Int2", "DINT": "Int4", "LINT": "Int8",
    "USINT": "Int2", "UINT": "Int4", "UDINT": "Int8", "ULINT": "Int8", "REAL": "Float4", "LREAL": "Float8",
}
# Members of the built in structures people actually put on screens.
BUILTIN = {
    "TIMER": [("PRE", "DINT"), ("ACC", "DINT"), ("EN", "BOOL"), ("TT", "BOOL"), ("DN", "BOOL")],
    "COUNTER": [("PRE", "DINT"), ("ACC", "DINT"), ("CU", "BOOL"), ("CD", "BOOL"), ("DN", "BOOL")],
}
UNIT_IN_DOC = re.compile(r"\[([^\]\d][^\]]{0,11})\]\s*$")


class Converter:
    def __init__(self, device: str, arrays: int = 0):
        self.device = device
        self.arrays = arrays
        self.structs: Dict[str, List[dict]] = {}
        self.docs: Dict[str, str] = {}
        self.strings = {"STRING"}
        self.used: Dict[str, None] = {}
        self.skipped: Dict[str, int] = {}

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1

    # reading ---------------------------------------------------------------

    def read(self, controller: ET.Element) -> None:
        for t in controller.iterfind("DataTypes/DataType"):
            name = t.get("Name", "")
            if t.get("Family") == "StringFamily":
                self.strings.add(name)
                continue
            self.docs[name] = _doc(t)
            self.structs[name] = [
                {"name": m.get("Name"), "type": m.get("DataType"), "dim": m.get("Dimension", "0"),
                 "access": m.get("ExternalAccess", "Read/Write"), "doc": _doc(m)}
                for m in t.iterfind("Members/Member") if m.get("Hidden") != "true" and m.get("Name")]
        for t in controller.iterfind("AddOnInstructionDefinitions/AddOnInstructionDefinition"):
            name = t.get("Name", "")
            self.docs[name] = _doc(t)
            self.structs[name] = [
                {"name": m.get("Name"), "type": m.get("DataType"), "dim": m.get("Dimensions", "0"),
                 "access": m.get("ExternalAccess", "Read/Write"), "doc": _doc(m)}
                for m in t.iterfind("Parameters/Parameter")
                if m.get("Usage") != "InOut" and m.get("Name") not in (None, "", "EnableIn", "EnableOut")]
        for name, members in BUILTIN.items():
            self.structs.setdefault(name, [{"name": n, "type": t, "dim": "0", "access": "Read/Write", "doc": ""}
                                           for n, t in members])

    # writing ---------------------------------------------------------------

    def atomic(self, name: str, dtype: str, path: Any, doc: str, access: str) -> dict:
        tag = {"name": name, "tagType": "AtomicTag", "valueSource": "opc", "dataType": dtype,
               "opcServer": "Ignition OPC UA Server", "opcItemPath": path}
        if doc:
            unit = UNIT_IN_DOC.search(doc)
            if unit:
                tag["engUnit"] = unit.group(1).strip()
                doc = doc[:unit.start()].strip()
            if doc:
                tag["documentation"] = doc
        if access == "Read Only":
            tag["readOnly"] = True
        return tag

    def members(self, struct: str) -> List[dict]:
        out = []
        for m in self.structs[struct]:
            if not m["type"]:
                self.skip("alias members")
                continue
            for name, suffix in self.elements(m):
                full = "{Tag}." + suffix
                if m["access"] == "None":
                    self.skip("External Access is None")
                elif m["type"] in ATOMIC or m["type"] in self.strings:
                    out.append(self.atomic(name, ATOMIC.get(m["type"], "String"),
                                           _bound(f"ns=1;s=[{{Device}}]{full}"), m["doc"], m["access"]))
                elif m["type"] in self.structs:
                    self.use(m["type"])
                    out.append({"name": name, "tagType": "UdtInstance", "typeId": m["type"], "parameters": {
                        "Device": {"dataType": "String", "value": _bound("{Device}")},
                        "Tag": {"dataType": "String", "value": _bound(full)}}})
                else:
                    self.skip(f"type {m['type']} isn't supported")
        return out

    def elements(self, m: dict) -> List[Tuple[str, str]]:
        """(Ignition name, Logix name) for a member or tag, expanding small arrays if asked to."""
        dims = [int(d) for d in re.split(r"[ ,]+", m["dim"].strip()) if d.isdigit() and d != "0"]
        if not dims:
            return [(m["name"], m["name"])]
        if m["type"] in ("BOOL", "BIT"):
            self.skip("BOOL arrays are addressed differently by the driver")
        elif len(dims) > 1 or dims[0] > self.arrays:
            self.skip(f"arrays longer than --arrays {self.arrays}")
        else:
            return [(f"{m['name']}_{i}", f"{m['name']}[{i}]") for i in range(dims[0])]
        return []

    def use(self, struct: str) -> None:
        self.used.setdefault(struct)

    def tags(self, parent: ET.Element, prefix: str = "") -> List[dict]:
        out = []
        for t in parent.iterfind("Tags/Tag"):
            if t.get("TagType") == "Alias" or not t.get("DataType"):
                self.skip("alias tags")
                continue
            if not t.get("Name"):
                continue
            if t.get("ExternalAccess") == "None":
                self.skip("External Access is None")
                continue
            m = {"name": t.get("Name"), "type": t.get("DataType"), "dim": t.get("Dimensions", "0")}
            known = m["type"] in ATOMIC or m["type"] in self.strings or m["type"] in self.structs
            if not known:
                self.skip(f"type {m['type']} isn't supported")
                continue
            for name, logix in self.elements(m):
                if m["type"] in self.structs:
                    self.use(m["type"])
                    out.append({"name": name, "tagType": "UdtInstance", "typeId": m["type"], "parameters": {
                        "Device": {"dataType": "String", "value": self.device},
                        "Tag": {"dataType": "String", "value": prefix + logix}}})
                else:
                    out.append(self.atomic(name, ATOMIC.get(m["type"], "String"),
                                           f"ns=1;s=[{self.device}]{prefix}{logix}", _doc(t),
                                           t.get("ExternalAccess", "")))
        return out

    def types(self) -> List[dict]:
        done: Dict[str, dict] = {}
        while len(done) < len(self.used):
            for name in list(self.used):
                if name not in done:
                    done[name] = node = {
                        "name": name, "tagType": "UdtType",
                        "parameters": {"Device": {"dataType": "String", "value": self.device},
                                       "Tag": {"dataType": "String", "value": ""}},
                        "tags": self.members(name)}
                    if self.docs.get(name):
                        node["documentation"] = self.docs[name]
        return list(done.values())


def _bound(text: str) -> dict:
    return {"bindType": "parameter", "binding": text}


def _doc(node: ET.Element) -> str:
    d = node.find("Description")
    if d is None:
        return ""
    # Projects with several languages nest the text one level down.
    raw = d.text or ""
    if not raw.strip():
        raw = next((x.text for x in d.iter() if x.text and x.text.strip()), "")
    return " ".join(raw.split())


def convert(path: str, device: str = "", arrays: int = 0) -> Tuple[dict, Dict[str, int]]:
    """Return (tag import JSON, {reason: how many things were left out})."""
    data = Path(path).read_bytes()
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise LoadError(f"{path} has a DOCTYPE, which an L5X never does")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError) as e:
        raise LoadError(f"{path} is not valid XML: {e}") from e
    controller: Optional[ET.Element] = root.find("Controller")
    if root.tag != "RSLogix5000Content" or controller is None:
        if root.tag == "RSLogix5000Content":
            raise LoadError(f"{path} only holds {root.get('TargetType') or 'a part'} with no tags or data types in it. "
                            "Export the whole controller instead")
        raise LoadError(f"{path} is not an L5X export")
    c = Converter(device or controller.get("Name") or "PLC", arrays)
    c.read(controller)
    tags = c.tags(controller)
    for p in controller.iterfind("Programs/Program"):
        inner = c.tags(p, f"Program:{p.get('Name')}.")
        if inner:
            tags.append({"name": p.get("Name"), "tagType": "Folder", "tags": inner})
    if not c.used:  # a library export, or nothing uses the types: still give the UDTs
        for name in c.structs:
            if name not in BUILTIN:
                c.use(name)
    types = c.types()
    return {"name": "", "tagType": "Provider",
            "tags": [{"name": "_types_", "tagType": "Folder", "tags": types}] + tags}, c.skipped
