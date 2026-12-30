"""Process symbols, drawn with plain paths so Perspective, the preview and people can all edit them.

Every symbol lists its shapes, its natural size and the ports pipes connect to.
Colours are roles, filled in from the theme:

    body   what lights up when the equipment runs or opens
    shell  the part that never changes
    inset  a recessed area, such as the empty part of a tank
    line   outlines
    none   no paint
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

Port = Tuple[float, float, str]     # x and y as a fraction of the size, and the direction it faces


@dataclass
class Symbol:
    size: Tuple[int, int]
    shapes: List[dict]
    ports: Dict[str, Port]
    about: str
    words: Tuple[str, ...] = ()
    level: Optional[Tuple[float, float, float, float]] = None   # x, y, width and height of the level window
    text: str = "below"
    over: List[dict] = field(default_factory=list)      # drawn over the level, such as an agitator


def named(name: str, shape: dict) -> dict:
    """Shapes keep these names in the Designer, where people see them in the SVG's element list."""
    return {**shape, "name": name}


def path(d: str, fill: str = "none", stroke: str = "line", width: float = 2) -> dict:
    return {"type": "path", "d": d, "fill": fill, "stroke": stroke, "w": width}


def rect(x, y, w, h, fill: str = "shell", stroke: str = "line", rx: float = 0, width: float = 2) -> dict:
    return {"type": "rect", "x": x, "y": y, "width": w, "height": h, "rx": rx, "fill": fill, "stroke": stroke, "w": width}


def circle(cx, cy, r, fill: str = "body", stroke: str = "line", width: float = 2) -> dict:
    return {"type": "circle", "cx": cx, "cy": cy, "r": r, "fill": fill, "stroke": stroke, "w": width}


SIDES: Dict[str, Port] = {"left": (0, .5, "left"), "right": (1, .5, "right"), "top": (.5, 0, "up"), "bottom": (.5, 1, "down")}
IN_LINE = dict(SIDES)
TANK_PORTS: Dict[str, Port] = {**SIDES, "left_high": (0, 2 / 7, "left"), "left_low": (0, 5 / 7, "left"),
                               "right_high": (1, 2 / 7, "right"), "right_low": (1, 5 / 7, "right")}
SYMBOLS: Dict[str, Symbol] = {
    "tank": Symbol((120, 140), [named("shell", path("M3 20 Q60 -13 117 20 V137 H3 Z", "shell")), named("roof seam", path("M3 20 H117", width=1.5))],
                   TANK_PORTS, "Upright tank with its level and limits", ("tank", "tk", "storage"), (14, 30, 90, 98)),
    "mixer": Symbol((120, 160), [
        named("motor", rect(47, 2, 26, 20, "body", rx=2)), named("legs", path("M18 146 V158 M102 146 V158", width=3)),
        named("shell", path("M3 40 Q3 22 60 22 Q117 22 117 40 V136 Q117 154 60 154 Q3 154 3 136 Z", "shell"))],
        {**{k: v for k, v in SIDES.items() if k != "top"}, "left_high": (0, .25, "left"), "left_low": (0, .75, "left"),
         "right_high": (1, .25, "right"), "right_low": (1, .75, "right")},
        "Tank with an agitator. The motor shows the running state", ("mixer", "blend", "agitat", "reactor"), (14, 42, 90, 94),
        over=[named("shaft", path("M60 22 V122", width=2.5)), named("impeller", path("M42 117 L78 127 M42 127 L78 117", width=3))]),
    "silo": Symbol((100, 160), [path("M3 12 Q3 3 50 3 Q97 3 97 12 V108 L60 157 H40 L3 108 Z", "shell")],
                   {"top": SIDES["top"], "bottom": SIDES["bottom"], "left": (0, .25, "left")},
                   "Silo or hopper with a cone bottom", ("silo", "hopper", "bin"), (32, 18, 36, 86), "right"),
    "vessel": Symbol((180, 80), [path("M24 3 H156 Q177 3 177 40 Q177 77 156 77 H24 Q3 77 3 40 Q3 3 24 3 Z", "shell")],
                     dict(SIDES), "Horizontal pressure vessel or receiver", ("vessel", "receiver", "accumulator", "drum"),
                     (36, 16, 108, 48)),
    "pump": Symbol((60, 60), [path("M14 52 L6 58 H54 L46 52", "shell"), circle(30, 30, 26, "body"),
                              path("M20 14 L52 30 L20 46 Z", "shell")],
                   {"left": SIDES["left"], "right": SIDES["right"], "top": SIDES["top"]}, "Centrifugal pump", ("pump", "pmp")),
    "motor": Symbol((60, 60), [circle(30, 30, 26, "body"), path("M19 40 V20 L30 33 L41 20 V40", width=3)],
                    dict(SIDES), "Motor or drive", ("motor", "drive", "vfd")),
    "fan": Symbol((60, 60), [circle(30, 30, 26, "body"), path(
        "M30 30 Q20 10 34 8 Q40 18 30 30 Q50 20 52 34 Q42 40 30 30 Q40 50 26 52 Q20 42 30 30 Q10 40 8 26 Q18 20 30 30 Z", "shell")],
        dict(SIDES), "Fan or blower", ("fan", "blower", "exhaust")),
    "compressor": Symbol((80, 60), [circle(40, 30, 26, "body"), path("M22 12 L62 20 M22 48 L62 40")],
                         dict(IN_LINE), "Compressor", ("compressor", "comp")),
    "valve": Symbol((60, 40), [path("M4 6 L30 20 L4 34 Z M56 6 L30 20 L56 34 Z", "body")],
                    dict(IN_LINE), "On/off valve. The body lights up when open", ("valve", "xv", "divert")),
    "control_valve": Symbol((60, 60), [path("M30 40 V22"), path("M14 22 Q14 5 30 5 Q46 5 46 22 Z", "shell"),
                                       path("M4 26 L30 40 L4 54 Z M56 26 L30 40 L56 54 Z", "body")],
                            {"left": (0, 2 / 3, "left"), "right": (1, 2 / 3, "right"), "top": SIDES["top"]},
                            "Control valve with an actuator", ("control valve", "fcv", "tcv", "pcv", "lcv", "modulat")),
    "exchanger": Symbol((100, 100), [circle(50, 50, 45, "body"), path("M5 50 H24 L36 26 L52 74 L66 26 L76 50 H95", width=3)],
                        dict(SIDES), "Heat exchanger. Left to right is one side, top to bottom the other",
                        ("exchanger", "hx", "heat ex", "pasteuriz", "cooler", "heater", "condenser")),
    "boiler": Symbol((120, 120), [rect(4, 4, 112, 112, "shell", rx=5), rect(18, 18, 84, 34, "inset", rx=2), path(
        "M60 106 Q38 100 42 80 Q50 86 50 76 Q54 64 64 60 Q62 72 72 78 Q82 98 60 106 Z", "body")],
        dict(SIDES), "Boiler or fired heater", ("boiler", "burner", "furnace", "oxidizer")),
    "chiller": Symbol((140, 100), [rect(4, 4, 132, 92, "shell", rx=5), circle(42, 50, 26, "body"),
                                   path("M42 30 V70 M25 40 L59 60 M59 40 L25 60", width=2.5),
                                   path("M84 29 H122 M84 43 H122 M84 57 H122 M84 71 H122")],
                      dict(SIDES), "Chiller or refrigeration unit", ("chiller", "refrig", "glycol")),
    "cooling_tower": Symbol((120, 110), [path("M4 106 L20 30 H100 L116 106 Z", "shell"), rect(38, 14, 44, 16, "body"),
                                         path("M60 14 V6 M40 6 H80", width=3), path("M22 62 H98 M18 80 H102")],
                            {"left": (0, 10 / 11, "left"), "right": (1, 10 / 11, "right"), "top": SIDES["top"]}, "Cooling tower", ("cooling tower", "tower")),
    "filter": Symbol((80, 100), [rect(4, 4, 72, 92, "shell", rx=5), path(
        "M40 6 V94 M14 20 L40 33 L66 20 M14 45 L40 58 L66 45 M14 70 L40 83 L66 70")],
                     dict(IN_LINE), "Filter or strainer", ("filter", "strainer", "separator", "membrane")),
    "conveyor": Symbol((180, 40), [rect(4, 6, 172, 28, "body", rx=14), circle(18, 20, 8, "shell"), circle(162, 20, 8, "shell"),
                                   path("M74 13 L82 20 L74 27 M98 13 L106 20 L98 27", width=2.5)],
                       dict(IN_LINE), "Conveyor", ("conveyor", "infeed", "outfeed", "belt")),
    "machine": Symbol((140, 100), [rect(4, 4, 132, 92, "body", rx=5), rect(16, 17, 66, 42, "inset", rx=2),
                                   path("M96 24 H122 M96 38 H122 M96 52 H122 M16 76 H122")],
                      dict(SIDES), "Any packaged machine: filler, packer, labeler, skid",
                      ("machine", "filler", "packer", "label", "capper", "robot", "station", "press")),
    "instrument": Symbol((40, 40), [circle(20, 20, 18, "shell"), path("M2 20 H38")],
                         dict(SIDES), "Instrument bubble. Give it a tag to show its value",
                         ("transmitter", "sensor", "meter", "instrument", "analyzer")),
    "arrow": Symbol((60, 40), [path("M4 6 H40 L56 20 L40 34 H4 Z", "shell")], dict(IN_LINE),
                    "Off page connector for where a line comes from or goes to. Use goto to link it"),
}

PARTS = {
    "silo": ("shell",),
    "vessel": ("shell",),
    "pump": ("base", "casing", "direction"),
    "motor": ("casing", "letter"),
    "fan": ("casing", "blades"),
    "compressor": ("casing", "rotor"),
    "valve": ("body",),
    "control_valve": ("stem", "actuator", "body"),
    "exchanger": ("shell", "tubes"),
    "boiler": ("shell", "drum", "flame"),
    "chiller": ("shell", "fan", "fan blades", "coil"),
    "cooling_tower": ("shell", "fan housing", "fan", "fill"),
    "filter": ("shell", "element"),
    "conveyor": ("belt", "left roller", "right roller", "direction"),
    "machine": ("body", "window", "panel"),
    "instrument": ("bubble", "line"),
    "arrow": ("outline",),
}
for _kind, _names in PARTS.items():
    SYMBOLS[_kind].shapes = [named(n, shape) for n, shape in zip(_names, SYMBOLS[_kind].shapes)]


# Two letter codes people use on drawings, only trusted when a number follows: P-101, TK12, LT_3.
CODES = {"p": "pump", "tk": "tank", "t": "tank", "v": "valve", "hx": "exchanger", "e": "exchanger", "ag": "mixer", "mx": "mixer",
         "cv": "control_valve", "fv": "control_valve", "tv": "control_valve", "lv": "control_valve", "pv": "control_valve",
         "sv": "valve", "hv": "valve", "lt": "instrument", "tt": "instrument", "pt": "instrument", "ft": "instrument",
         "at": "instrument", "lit": "instrument", "fit": "instrument", "pit": "instrument", "tit": "instrument",
         "m": "motor", "bl": "fan", "fn": "fan", "ct": "cooling_tower", "ch": "chiller", "bf": "filter"}


def _read(text: str) -> str:
    text = " " + re.sub(r"[^a-z0-9]+|(?<=[a-z])(?=[0-9])", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).lower()).strip() + " "
    # The last word names the thing: a tank farm pump is a pump, and a pump motor is a motor.
    hits = [(m.end(), len(w), k) for k, s in SYMBOLS.items() for w in s.words
            for m in re.finditer(f" {w}" + ("(?=s? )" if len(w) < 5 else ""), text)]
    if hits:
        return max(hits)[2]
    code = re.match(r" (?:\d+ )?([a-z]{1,3}) ?\d", text)
    return CODES.get(code[1], "") if code else ""


def guess(name: str, type_name: str = "") -> str:
    """The symbol that best fits some equipment, from its own name and then its UDT."""
    return _read(name) or _read(type_name.replace("/", " ")) or "machine"
