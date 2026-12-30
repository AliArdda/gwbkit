"""Ignition's Modbus address syntax, such as 3.HRF1024 or HRS10:20."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import List, Optional

ADDRESS = re.compile(r"^(?:(\d+)\.)?(HR|IR|DI|C)(BCD_32|BCD|UI_64|I_64|UI|US|I|F|D|S)?(\d+)(?::(\d+))?(?:\.(\d+))?$", re.I)
REGISTERS = {"": 1, "US": 1, "BCD": 1, "BCD_32": 2, "F": 2, "I": 2, "UI": 2, "D": 4, "I_64": 4, "UI_64": 4}
FORMATS = {"F": ">f", "D": ">d", "I": ">i", "UI": ">I", "I_64": ">q", "UI_64": ">Q", "": ">h", "US": ">H"}
AREAS = {"HR": "holding register", "IR": "input register", "C": "coil", "DI": "discrete input"}


@dataclass(frozen=True)
class Address:
    unit: Optional[int]      # None when the path doesn't name one
    area: str                # HR, IR, C or DI
    kind: str                # "" for a plain signed 16 bit register or a single bit
    number: int
    count: int               # registers, or 1 for a bit
    bit: Optional[int] = None

    @property
    def is_bit(self) -> bool:
        return self.area in ("C", "DI")


def parse(text: str) -> Optional[Address]:
    m = ADDRESS.match(text.strip())
    if not m:
        return None
    unit, area, kind, number, length, bit = m.groups()
    area, kind = area.upper(), (kind or "").upper()
    if area in ("C", "DI") and (kind or length or bit):
        return None
    if (kind == "S") != bool(length):
        return None
    count = (int(length) + 1) // 2 if length else REGISTERS[kind]
    return Address(int(unit) if unit else None, area, kind, int(number), count, int(bit) if bit else None)


def encode(a: Address, value, low_word_first: bool = False) -> List[int]:
    """The registers that hold a value."""
    if a.kind == "S":
        raw = str(value).encode("latin-1", "replace")[:a.count * 2].ljust(a.count * 2, b"\0")
        return [int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw), 2)]
    if a.kind.startswith("BCD"):
        digits = a.count * 4
        raw = bytes.fromhex(str(max(0, min(int(value), 10 ** digits - 1))).zfill(digits))
    else:
        fmt = FORMATS[a.kind]
        if a.kind not in ("F", "D"):
            bits = struct.calcsize(fmt) * 8
            low, high = (-(1 << bits - 1), (1 << bits - 1) - 1) if fmt[1].islower() else (0, (1 << bits) - 1)
            value = max(low, min(high, int(value)))
        raw = struct.pack(fmt, value)
    words = [int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw), 2)]
    return words[::-1] if low_word_first else words


# The driver refuses to load a device that's missing any of these groups.
DEVICE_SETTINGS = {
    "advanced": {"maxRetryCount": 1, "reconnectAfterConsecutiveTimeouts": True, "reverseWordOrder": False,
                 "zeroBasedAddressing": False},
    "connectivity": {"communicationTimeout": 2000, "hostname": "", "port": 502},
    "readRequests": {"readMultipleCoilsAllowed": True, "readMultipleDiscreteInputsAllowed": True,
                     "readMultipleRegistersRequestAllowed": True},
    "requestOptimization": {"concurrentRequests": 1, "maxCoilsPerRequest": 2000, "maxDiscreteInputsPerRequest": 2000,
                            "maxHoldingRegistersPerRequest": 125, "maxHoldingRegistersPerWriteRequest": 123,
                            "maxInputRegistersPerRequest": 125, "spanGaps": True},
    "stringHandling": {"readRawStrings": False, "reverseByteOrder": False, "rightJustifyStrings": False},
    "writeRequests": {"forceMultipleRegisterWritesEnabled": False, "writeMultipleCoilsRequestAllowed": True,
                      "writeMultipleRegistersRequestAllowed": True},
}


def device_settings(known: dict, host: str, port: int) -> dict:
    """Complete driver settings: the defaults, then whatever is known, then this address."""
    out = {group: {**values, **(known.get(group) if isinstance(known.get(group), dict) else {})}
           for group, values in DEVICE_SETTINGS.items()}
    out["connectivity"].update(hostname=host, port=port)
    return out
