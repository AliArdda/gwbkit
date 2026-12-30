"""Read devices, UDT definitions and tags from a backup, folder or tag export.

Nothing is changed or sent anywhere. Everything is read in memory, except that the
database inside an 8.1 backup needs a private temporary copy, deleted straight after.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import zipfile
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

MAX_FILE_BYTES = 200 * 1024 * 1024
TYPES_FOLDER = "_types_"

DEVICE_RE = re.compile(
    r"(?:^|/)resources/([^/]+)/com\.inductiveautomation\.opcua/device/(.+)/(config|resource)\.json$"
)
TAGS_RE = re.compile(
    r"(?:^|/)resources/([^/]+)/ignition/(tag-definition|tag-type-definition)/([^/]+)/(?:(.+)/)?(?:tags|udts)\.json$"
)


SQLITE = b"SQLite format 3\x00"
# The 8.3 names of the Modbus settings 8.1 keeps in columns, by where 8.3 puts them.
MODBUS_81 = {
    "connectivity": ("hostname", "port", "communicationTimeout"),
    "advanced": ("reverseWordOrder", "zeroBasedAddressing", "maxRetryCount", "reconnectAfterConsecutiveTimeouts"),
    "requestOptimization": ("concurrentRequests", "maxHoldingRegistersPerRequest", "maxInputRegistersPerRequest",
                            "maxCoilsPerRequest", "maxDiscreteInputsPerRequest", "spanGaps"),
    "readRequests": ("readMultipleRegistersRequestAllowed", "readMultipleCoilsAllowed", "readMultipleDiscreteInputsAllowed"),
    "writeRequests": ("forceMultipleRegisterWritesEnabled", "writeMultipleCoilsRequestAllowed", "writeMultipleRegistersRequestAllowed"),
    "stringHandling": ("readRawStrings", "reverseByteOrder", "rightJustifyStrings"),
}
NUMBERS_81 = {"port", "communicationTimeout", "maxRetryCount", *MODBUS_81["requestOptimization"][:-1]}


class LoadError(Exception):
    """The input can't be read as something this tool understands."""


@dataclass
class Device:
    name: str
    driver: str = ""
    host: Optional[str] = None
    port: Optional[int] = None
    enabled: bool = True
    settings: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_modbus(self) -> bool:
        return "modbus" in self.driver.lower()


@dataclass
class Provider:
    name: str
    types: Dict[str, dict] = field(default_factory=dict)
    tags: List[Tuple[str, dict]] = field(default_factory=list)  # (parent folder, node)


@dataclass
class Backup:
    source: str
    devices: Dict[str, Device] = field(default_factory=dict)
    providers: Dict[str, Provider] = field(default_factory=dict)
    has_devices: bool = True  # False for tag exports, which carry no device list
    notes: List[str] = field(default_factory=list)

    def provider(self, name: str) -> Provider:
        return self.providers.setdefault(name, Provider(name))


def join(*parts: str) -> str:
    return "/".join(p for p in parts if p)


def load(path: str, mode: Optional[str] = None, base: str = "") -> Backup:
    """Load a .gwbk, a data folder, or a JSON tag export.

    mode is an optional 8.3 deployment mode, layered on top of "core".
    base is where a tag export belongs, such as "[default]Plant 1". Exports don't say, so it's [default] unless told.
    """
    p = Path(path)
    if not p.exists():
        raise LoadError(f"{path} does not exist")
    if p.is_dir():
        files = {f.relative_to(p).as_posix(): f for f in p.rglob("*.json")}
        return _load_resources(str(p), files, lambda n: files[n].read_bytes(), mode, _old_config(p))
    try:
        archive = zipfile.ZipFile(p) if zipfile.is_zipfile(p) else None
    except (zipfile.BadZipFile, NotImplementedError, OSError, ValueError) as e:
        raise LoadError(f"{path} is damaged: {e}") from e
    if archive:
        with archive as z:
            infos = {i.filename: i for i in z.infolist() if not i.is_dir()}

            def read(name: str) -> bytes:
                if infos[name].file_size > MAX_FILE_BYTES:
                    raise LoadError(f"{name} is too large to read")
                try:
                    return z.read(name)
                except (RuntimeError, zipfile.BadZipFile, zlib.error, EOFError, OSError, ValueError) as e:
                    raise LoadError(f"can't read {name}: {e}") from e

            old = next((n for n in infos if n.lower().endswith(".idb")), None)
            return _load_resources(str(p), infos, read, mode, (lambda: read(old)) if old else None)
    with open(p, "rb") as f:
        if f.read(16) == SQLITE:
            return _load_81(str(p), p.read_bytes())
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise LoadError(f"{path} is not a gateway backup or a JSON tag export") from e
    return _load_export(str(p), doc, base)


def _old_config(folder: Path) -> Optional[Callable[[], bytes]]:
    """The config database of an 8.1 data folder, if there is one."""
    for f in (folder / "db" / "config.idb", folder / "data" / "db" / "config.idb"):
        if f.is_file():
            return f.read_bytes
    return None


def _load_81(source: str, data: bytes) -> Backup:
    """Ignition 8.0 and 8.1 keep devices and tags in a SQLite database."""
    backup = Backup(source)
    handle, temp = tempfile.mkstemp(suffix=".idb")
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(data)
        with closing(sqlite3.connect(temp)) as db:
            db.row_factory = sqlite3.Row
            tables = {r[0] for r in db.execute("select name from sqlite_master where type = 'table'")}
            if "TAGCONFIG" not in tables:
                raise LoadError("this backup is from before Ignition 8.0, which kept tags differently. "
                                "Export the tags to JSON from an 8.x Designer and use that file")
            _devices_81(backup, db, tables)
            _tags_81(backup, db)
    except sqlite3.Error as e:
        raise LoadError(f"can't read the config database in {source}: {e}") from e
    finally:
        os.unlink(temp)
    return backup


def _devices_81(backup: Backup, db, tables) -> None:
    if "DEVICESETTINGS" not in tables:
        return
    details: Dict[Any, dict] = {}
    for table in sorted(t for t in tables if re.fullmatch(r"\w+", t) and t != "DEVICESETTINGS"):
        names = {c[1].upper() for c in db.execute(f'pragma table_info("{table}")')}
        if {"DEVICESETTINGSID", "HOSTNAME"} <= names:
            for row in db.execute(f'select * from "{table}"'):
                details[row["DEVICESETTINGSID"]] = {k.upper(): row[k] for k in row.keys()}
    for row in db.execute("select * from DEVICESETTINGS"):
        found = details.get(row["DEVICESETTINGS_ID"], {})
        port = found.get("PORT")
        d = Device(str(row["NAME"]), str(row["TYPE"] or ""), found.get("HOSTNAME") or None,
                   port if isinstance(port, int) else None, bool(row["ENABLED"]))
        if d.is_modbus and found:
            found["ZEROBASEDADDRESSING"] = found.get("ZEROBASEDADDRESSING2", found.get("ZEROBASEDADDRESSING"))   # the 2 replaced the first
            found["REVERSEBYTEORDER"] = found.get("REVERSESTRINGBYTEORDER")
            d.settings = {group: {k: found[k.upper()] if k == "hostname" or k in NUMBERS_81 else bool(found[k.upper()])
                                  for k in keys if k.upper() in found}
                          for group, keys in MODBUS_81.items()}
        backup.devices[d.name] = d


def _tags_81(backup: Backup, db) -> None:
    names = {r["TAGPROVIDERSETTINGS_ID"]: str(r["NAME"]) for r in db.execute("select * from TAGPROVIDERSETTINGS")}
    nodes: Dict[Any, dict] = {}
    rows = []
    for row in db.execute("select ID, PROVIDERID, FOLDERID, CFG, NAME from TAGCONFIG order by rowid"):
        if row["PROVIDERID"] not in names:      # the System provider
            continue
        try:
            node = json.loads(row["CFG"] or "{}")
        except json.JSONDecodeError:
            node = None
        if not isinstance(node, dict):
            backup.notes.append(f"Skipped, not valid JSON: tag {row['NAME']}")
            continue
        node = _tidy(node)
        node.setdefault("name", row["NAME"])
        nodes[(row["PROVIDERID"], row["ID"])] = node
        rows.append((row["PROVIDERID"], row["FOLDERID"], node))
    for pid, parent, node in rows:
        provider = backup.provider(names[pid])
        above = nodes.get((pid, parent))
        if above is not None:
            above.setdefault("tags", []).append(node)
        elif parent == TYPES_FOLDER:
            node["_type"] = True
        elif not parent:
            provider.tags.append(("", node))
    for pid, _, node in rows:       # once every node has its children
        if node.pop("_type", False):
            _add_types(backup.provider(names[pid]), [node], "")


def _load_resources(source: str, names, read, mode: Optional[str], old: Optional[Callable[[], bytes]] = None) -> Backup:
    backup = Backup(source)
    collections = ["core"] + ([mode] if mode and mode != "core" else [])
    found: Dict[Tuple[str, ...], str] = {}
    seen_modes = set()
    for name in sorted(names):
        m = DEVICE_RE.search(name)
        t = None if m else TAGS_RE.search(name)
        if not (m or t):
            continue
        collection = (m or t).group(1)
        seen_modes.add(collection)
        if collection not in collections:
            continue
        key = ("device",) + m.group(2, 3) if m else (
            "tags", t.group(2), t.group(3), t.group(4) or "", name.rsplit("/", 1)[1])
        old = found.get(key)
        if old is None or collection != "core":
            found[key] = name

    if not seen_modes:
        if old:
            if mode:
                raise LoadError("deployment modes are new in Ignition 8.3, and this is from 8.1 or older")
            return _load_81(source, old())
        raise LoadError("no Ignition devices or tags found")
    if mode and mode not in seen_modes:
        raise LoadError(f'deployment mode "{mode}" not found. Available: {", ".join(sorted(seen_modes))}')
    skipped = sorted(seen_modes - set(collections))
    if skipped:
        backup.notes.append(f"Not checked, use --mode to include one: {', '.join(skipped)}")

    disabled = set()
    for key, name in found.items():
        try:
            doc = json.loads(read(name).decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            backup.notes.append(f"Skipped, not valid JSON: {name}")
            continue
        if key[0] == "device":
            if not isinstance(doc, dict):
                continue
            if key[2] == "resource":
                if (doc.get("attributes") or {}).get("enabled") is False:
                    disabled.add(key[1])
            else:
                backup.devices[key[1]] = _device(key[1], doc)
        else:
            _, kind, provider, folder, _ = key
            if provider == "System":
                continue
            nodes = [_tidy(n) for n in (doc if isinstance(doc, list) else [doc])]
            if kind == "tag-type-definition":
                _add_types(backup.provider(provider), nodes, folder)
            else:
                backup.provider(provider).tags += [(folder, n) for n in nodes if isinstance(n, dict)]
    for name in disabled & set(backup.devices):
        backup.devices[name].enabled = False
    return backup


def _device(name: str, doc: dict) -> Device:
    settings = {k: v for k, v in _dict(doc.get("settings")).items() if isinstance(v, (dict, str, int, float, bool))}
    for group in MODBUS_81:
        if group in settings:
            settings[group] = _dict(settings[group])
    port = _find(settings, "port")
    host = _find(settings, "hostname")
    return Device(
        name=name,
        driver=str(_dict(doc.get("profile")).get("type", "")),
        host=host if isinstance(host, str) else None,
        port=port if isinstance(port, int) else None,
        settings=settings,
    )


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _tidy(node: Any) -> Any:
    """Drop structural parts of the wrong type, so a hand edited or damaged file can't trip anything later."""
    if isinstance(node, dict):
        for key, kind in (("tags", list), ("alarms", list), ("parameters", dict)):
            if key in node and not isinstance(node[key], kind):
                del node[key]
        for key in ("tags", "alarms"):
            if key in node:
                node[key] = [_tidy(x) for x in node[key] if isinstance(x, dict)]
    return node


def _find(node: Any, key: str) -> Any:
    if isinstance(node, dict):
        if key in node:
            return node[key]
        for v in node.values():
            hit = _find(v, key)
            if hit is not None:
                return hit
    return None


def _load_export(source: str, doc: Any, base: str = "") -> Backup:
    m = re.fullmatch(r"(?:\[([^\]]+)\])?(.*)", base.strip())
    folder = m[2].strip("/") if m else ""
    if isinstance(doc, dict) and "tags" not in doc and "tagType" not in doc:
        raise LoadError(f"{source} is JSON but not a tag export")
    backup = Backup(source, has_devices=False)
    backup.notes.append("Tag export: it has no device list, so device checks were skipped")
    roots = [_tidy(n) for n in (doc if isinstance(doc, list) else [doc])]
    provider = backup.provider(m[1] if m and m[1] else "default")
    for root in roots:
        if not isinstance(root, dict):
            continue
        is_wrapper = root.get("tagType") == "Provider" or "tagType" not in root
        for node in children(root) if is_wrapper else [root]:
            if node.get("name") == TYPES_FOLDER:
                _add_types(provider, children(node), "")
            elif node.get("tagType") == "UdtType":
                _add_types(provider, [node], "")
            else:
                provider.tags.append((folder, node))
    return backup


def _add_types(provider: Provider, nodes, folder: str) -> None:
    for n in nodes:
        if not isinstance(n, dict):
            continue
        path = join(folder, str(n.get("name", "")))
        if n.get("tagType") == "UdtType":
            provider.types[path] = n
        elif n.get("tagType") == "Folder":
            _add_types(provider, children(n), path)


def children(node: dict) -> List[dict]:
    tags = node.get("tags")
    return [t for t in tags if isinstance(t, dict)] if isinstance(tags, list) else []


def walk(folder: str, node: dict) -> Iterator[Tuple[str, dict]]:
    """Yield (path, node) for a node and everything below it, without entering UDT instances."""
    path = join(folder, str(node.get("name", "")))
    yield path, node
    if node.get("tagType") != "UdtInstance":
        for child in children(node):
            yield from walk(path, child)
