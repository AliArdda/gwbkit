"""Pretend to be every Modbus device in a gateway, so its tags can be tested with no hardware.

Only addresses the tags use are served. The server speaks Modbus TCP and uses
nothing outside the standard library.
"""

from __future__ import annotations

import json
import math
import socketserver
import struct
import threading
import time
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .checks import DEVICE_REF, INTERNAL_SERVER
from .loader import Backup, Device, LoadError, walk
from .modbus import Address, device_settings, encode, parse
from .model import Member, describe_member, instances, sections
from .udt import expand, opc_tag

DEFAULT_UNIT = 0     # what Ignition 8.3.11 sends when a path has no unit ID
AREA_OF_FUNCTION = {1: "C", 2: "DI", 3: "HR", 4: "IR", 5: "C", 6: "HR", 15: "C", 16: "HR", 22: "HR"}


@dataclass
class Point:
    path: str
    address: Address
    member: Optional[Member] = None


@dataclass
class SimDevice:
    name: str
    port: int
    points: List[Point] = field(default_factory=list)
    zero_based: bool = False
    low_word_first: bool = False    # measured against Ignition 8.3.11: Reverse Word Order turns this on

    def wire(self, number: int) -> int:
        """The address sent over the network. HR1 is 0 unless the device is zero based."""
        return number if self.zero_based else number - 1


def plan(backup: Backup, first_port: int = 15020) -> Tuple[List[SimDevice], List[str]]:
    """Work out which devices to run and which addresses each one needs."""
    found, _ = instances(backup)
    tags = []
    for item in found:
        members = {m.path: m for _, group in sections(item.provider, item.type_path) for m in group}
        for t in expand(item.provider, item.full, item.node):
            tags.append((t, members.get(t.path[len(item.full) + 1:])))
    for p in backup.providers.values():
        for folder, root in p.tags:
            for path, node in walk(folder, root):
                if node.get("tagType") != "UdtInstance":
                    t = opc_tag(f"[{p.name}]{path}", node)
                    if t:
                        tags.append((t, describe_member(path, node)))

    devices: Dict[str, SimDevice] = {}
    notes: Dict[str, int] = {}
    for tag, member in tags:
        m = DEVICE_REF.match(tag.item)
        if not m or tag.server not in ("", INTERNAL_SERVER):
            continue
        name, address = m.group(1), parse(tag.item[m.end():])
        known = backup.devices.get(name)
        if known and not known.is_modbus:
            notes[f"{name} is {known.driver}, not Modbus"] = notes.get(f"{name} is {known.driver}, not Modbus", 0) + 1
            continue
        if address is None:
            notes["address isn't Modbus or has an unknown parameter"] = notes.get(
                "address isn't Modbus or has an unknown parameter", 0) + 1
            continue
        if name not in devices:
            devices[name] = _device(name, first_port + len(devices), known)
        d = devices[name]
        if d.wire(address.number) < 0 or d.wire(address.number) + address.count > 65536:
            notes[f"{name} has an address outside 0 to 65535"] = notes.get(f"{name} has an address outside 0 to 65535", 0) + 1
            continue
        d.points.append(Point(tag.path, address, member))
    return list(devices.values()), [f"{n} tags left out: {why}" for why, n in notes.items()]


def _device(name: str, port: int, known: Optional[Device]) -> SimDevice:
    advanced = (known.settings.get("advanced") if known else None) or {}
    return SimDevice(name, port, zero_based=advanced.get("zeroBasedAddressing") is True,
                     low_word_first=advanced.get("reverseWordOrder") is True)


def make_value(p: Point, t: float) -> Any:
    """A believable value: numbers wander inside their normal range, alarms stay quiet."""
    r = zlib.crc32(p.path.encode()) / 0xFFFFFFFF
    m = p.member
    if p.address.is_bit or p.address.bit is not None:
        return (not m.alarm_when) if m and m.alarm_when is not None else r > 0.3
    if p.address.kind == "S":
        return "SIM"
    low, high = (m.low, m.high) if m and m.scaled else (0.0, 100.0)
    bottom = m.low_limit if m and m.low_limit is not None else low + (high - low) * 0.1
    top = m.high_limit if m and m.high_limit is not None else high - (high - low) * 0.1
    if top <= bottom:
        bottom, top = low, high
    middle = bottom + (top - bottom) * (0.3 + 0.4 * r)
    value = middle + (top - bottom) * 0.08 * math.sin(t / (4 + 10 * r) + 6 * r)
    return value if p.address.kind in ("F", "D") else round(value)


class Memory:
    """The registers and bits of one device. Written values stay until the simulator stops."""

    def __init__(self, device: SimDevice, strict: bool = False, clock: Callable[[], float] = time.monotonic):
        self.device, self.strict, self.clock = device, strict, clock
        self.lock = threading.Lock()
        self.written: Dict[Tuple[int, str, int], int] = {}
        self.where: Dict[Tuple[int, str, int], List[Tuple[Point, int]]] = {}
        self.units: Set[int] = set()
        for p in device.points:
            unit = DEFAULT_UNIT if p.address.unit is None else p.address.unit
            self.units.add(unit)
            for i in range(p.address.count):
                self.where.setdefault((unit, p.address.area, device.wire(p.address.number) + i), []).append((p, i))

    def read(self, unit: int, area: str, start: int, count: int) -> Optional[List[int]]:
        """None means the address doesn't exist, which only happens in strict mode."""
        t = self.clock()
        out = []
        with self.lock:
            for n in range(start, start + count):
                key = (unit, area, n)
                points = self.where.get(key)
                if points is None and self.strict:
                    return None
                out.append(self.written[key] if key in self.written else self._value(points, t))
        return out

    def _value(self, points: Optional[List[Tuple[Point, int]]], t: float) -> int:
        if not points:
            return 0
        first, i = points[0]
        if first.address.is_bit:
            return int(bool(make_value(first, t)))
        if first.address.bit is not None:
            return sum(1 << p.address.bit for p, _ in points
                       if p.address.bit is not None and p.address.bit < 16 and make_value(p, t))
        return encode(first.address, make_value(first, t), self.device.low_word_first)[i]

    def write(self, unit: int, area: str, start: int, values: List[int]) -> bool:
        keys = [(unit, area, start + i) for i in range(len(values))]
        if self.strict and any(k not in self.where for k in keys):
            return False
        with self.lock:
            self.written.update(zip(keys, values))
        return True


def answer(memory: Memory, unit: int, pdu: bytes) -> Optional[bytes]:
    """The reply to one request, or None to stay silent like a unit that isn't there."""
    if unit not in memory.units:
        return None
    if not pdu:
        return None
    fn = pdu[0]

    def error(code: int) -> bytes:
        return bytes([fn | 0x80, code])

    area = AREA_OF_FUNCTION.get(fn)
    if area is None:
        return error(1)
    try:
        if fn in (1, 2, 3, 4):
            start, count = struct.unpack(">HH", pdu[1:5])
            if not 1 <= count <= (2000 if fn < 3 else 125):
                return error(3)
            values = memory.read(unit, area, start, count) if start + count <= 65536 else None
            if values is None:
                return error(2)
            if fn < 3:
                body = bytearray((count + 7) // 8)
                for i, v in enumerate(values):
                    body[i // 8] |= v << (i % 8)
            else:
                body = struct.pack(f">{count}H", *values)
            return bytes([fn, len(body)]) + bytes(body)
        if fn in (5, 6):
            start, value = struct.unpack(">HH", pdu[1:5])
            if fn == 5 and value not in (0, 0xFF00):
                return error(3)
            ok = memory.write(unit, area, start, [int(value == 0xFF00) if fn == 5 else value])
            return pdu[:5] if ok else error(2)
        if fn == 22:
            start, keep, add = struct.unpack(">HHH", pdu[1:7])
            now = memory.read(unit, area, start, 1)
            if now is None:
                return error(2)
            memory.write(unit, area, start, [(now[0] & keep) | (add & ~keep & 0xFFFF)])
            return pdu[:7]
        start, count, size = struct.unpack(">HHB", pdu[1:6])
        data = pdu[6:6 + size]
        need = (count + 7) // 8 if fn == 15 else count * 2
        if not 1 <= count <= (1968 if fn == 15 else 123) or len(data) != need or size != need:
            return error(3)
        if start + count > 65536:
            return error(2)
        values = [data[i // 8] >> (i % 8) & 1 for i in range(count)] if fn == 15 else list(struct.unpack(f">{count}H", data))
        return pdu[:5] if memory.write(unit, area, start, values) else error(2)
    except struct.error:
        return error(3)


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(300)
        try:
            while True:
                head = self.rfile.read(7)
                if len(head) < 7:
                    return
                tid, protocol, length, unit = struct.unpack(">HHHB", head)
                if protocol != 0 or not 2 <= length <= 254:
                    return
                pdu = self.rfile.read(length - 1)
                if len(pdu) < length - 1:
                    return
                reply = answer(self.server.memory, unit, pdu)  # type: ignore[attr-defined]
                if reply is not None:
                    self.wfile.write(struct.pack(">HHHB", tid, 0, len(reply) + 1, unit) + reply)
        except OSError:
            return


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start(devices: List[SimDevice], host: str = "127.0.0.1", strict: bool = False) -> List[_Server]:
    """Start one server per device in the background."""
    servers: List[_Server] = []
    try:
        for d in devices:
            s = _Server((host, d.port), _Handler)
            s.memory = Memory(d, strict)  # type: ignore[attr-defined]
            servers.append(s)
    except OSError as e:
        for s in servers:
            s.server_close()
        raise LoadError(f"can't open port {d.port}: {e.strerror}. Try another --port") from e
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    return servers


def write_devices(backup: Backup, devices: List[SimDevice], out: str, host: str) -> None:
    """Device files for a TEST gateway, pointed at the simulator instead of real hardware."""
    base = Path(out) / "config/resources/core/com.inductiveautomation.opcua/device"
    for d in devices:
        known = backup.devices.get(d.name)
        config = {"profile": {"type": known.driver if known else "ModbusTcp"},
                  "settings": device_settings(known.settings if known else {}, host, d.port)}
        folder = base / d.name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
        (folder / "resource.json").write_text(json.dumps({
            "scope": "A", "version": 1, "restricted": False, "overridable": True, "files": ["config.json"],
            "description": "Points at the gwbkit simulator", "attributes": {"enabled": True, "uuid": str(uuid.uuid4())}}, indent=2), encoding="utf-8")
