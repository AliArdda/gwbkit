"""Compile a short description of a screen into a Perspective view.

A screen is JSON. It names the equipment, the tags and how the pipes run. This
module works out positions, symbols, bindings and pipe routes, and explains
anything that's wrong in words a person or an AI can act on.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .layout import GRID, Router, assign_cells, place_beside, snap
from .loader import Backup, children
from .model import Item, Member, describe_member, instances, key_members, sections
from .pages import (BESIDE, BIG, PRIORITY, Project, alarm_icon, alarm_status, alarm_table, bool_bad, cls, comp, component_name, embed, expr, flag_priority,
                    flex, full_name, is_state, label, limit_flag, on_off, prop, safe, slug, state_words, tag, view)
from .udt import chain, find_type, members_of, merge
from .symbols import SYMBOLS, guess

WIDGETS = {
    "text": ("A line of text", (200, 30)),
    "panel": ("A titled background box to group things. Needs at and size", (400, 300)),
    "value": ("One number, state or text from a tag, with its range bar when it has one", (280, 50)),
    "tile": ("The generated summary tile for a UDT instance", (290, 200)),
    "trend": ("A chart. Give tags, a list of tag paths that have history, and optionally hours, how far back (default 1). At most two different units", (520, 200)),
    "alarms": ("The live alarm list", (700, 260)),
    "button": ("Goes to another page. Give goto, a screen name or a page path", (160, 40)),
    "command": ("Writes a fixed value after a confirmation. Needs controls: true", (160, 40)),
    "setpoint": ("Lets the operator type a number, checked against low and high. Needs controls: true", (280, 40)),
}
STRIP = {"trend", "alarms", "tile", "panel", "text", "value", "button", "command", "setpoint"}
TOP_KEYS = {"title", "about", "width", "height", "controls", "items", "pipes"}
ITEM_KEYS = {"id", "kind", "label", "tag", "at", "cell", "size", "level", "state", "values", "alarm", "text", "goto",
             "tags", "hours", "value", "low", "high", "units", "text_side"}
PIPE_KEYS = {"from", "to", "flow", "style", "label"}
ROW = 20


@dataclass
class Issue:
    level: str      # error or warning
    where: str
    message: str
    fix: str = ""


class TagIndex:
    """Every tag a screen can use, with suggestions for near misses."""

    def __init__(self, backup: Optional[Backup]):
        self.items: Dict[str, Item] = {}
        self.members: Dict[str, Member] = {}
        self.groups: Dict[str, List[Tuple[str, List[Member]]]] = {}
        self.known = backup is not None
        if backup is None:
            return
        from .loader import walk
        cache: Dict[Tuple[str, str], List[Tuple[str, List[Member]]]] = {}
        for i in instances(backup)[0]:
            key = (i.provider.name, i.type_path)
            if key not in cache:
                cache[key] = sections(i.provider, i.type_path)
            self.items[i.full] = i
            self.groups[i.full] = cache[key]
            for _, g in cache[key]:
                for m in g:
                    self.members[f"{i.full}/{m.path}"] = m
            self._nested(i, cache, 0)
        for p in backup.providers.values():
            for folder, root in p.tags:
                for path, node in walk(folder, root):
                    if node.get("tagType", "AtomicTag") == "AtomicTag" and not node.get("tags"):
                        m = describe_member(path, node)
                        if m:
                            self.members[f"[{p.name}]{path}"] = m

    def _nested(self, outer: Item, cache: Dict[Tuple[str, str], Any], depth: int) -> None:
        """UDTs inside a UDT can be used on a screen just like top level ones."""
        nodes: List[dict] = []
        for d in chain(outer.provider, outer.type_path):
            nodes = merge(nodes, children(d))
        for path, node in members_of({"tags": nodes}):
            t = find_type(outer.provider, node.get("typeId")) if node.get("tagType") == "UdtInstance" else None
            if t is None or depth > 4:
                continue
            i = Item(outer.provider, f"{outer.path}/{path}", t, node)
            key = (i.provider.name, t)
            if key not in cache:
                cache[key] = sections(i.provider, t)
            self.items[i.full] = i
            self.groups[i.full] = cache[key]
            self._nested(i, cache, depth + 1)

    def of(self, full: str) -> List[Member]:
        return [m for _, g in self.groups.get(full, []) for m in g]

    def near(self, path: str) -> str:
        pool = list(self.items) + list(self.members)
        tail = path.rsplit("/", 1)[-1].lower()
        hits = difflib.get_close_matches(path, pool, 3, 0.6) or [p for p in pool if p.lower().endswith(tail)][:3]
        return "Did you mean " + " or ".join(f'"{h}"' for h in hits) + "?" if hits else "Search the tags to find the right path."


@dataclass
class Placed:
    spec: dict
    id: str
    kind: str
    size: Tuple[int, int]                       # of the symbol or widget
    label: str = ""
    item: Optional[Item] = None
    level: Optional[Tuple[str, Member]] = None
    state: Optional[str] = None
    words: Tuple[str, str] = ("Running", "Stopped")
    alarm: Optional[str] = None
    readings: List[Tuple[str, Member]] = field(default_factory=list)
    side: str = "below"
    x: int = 0                                  # top left of the symbol
    y: int = 0

    @property
    def name(self) -> str:
        """What the Designer calls it: the equipment's name, or what kind of thing it is."""
        return component_name(self.label or (self.item.name if self.item else ""), self.kind.replace("_", " ").title())

    @property
    def symbol(self) -> bool:
        return self.kind in SYMBOLS

    @property
    def anchor(self) -> int:
        """How far down the symbol its in line ports are, so rows line up by pipe and not by outline."""
        ports = SYMBOLS[self.kind].ports if self.symbol else {}
        return snap(ports["left"][1] * self.size[1]) if "left" in ports else self.size[1] // 2

    @property
    def text_w(self) -> int:
        """Wide enough for the longest reading name beside its value."""
        longest = max((len(m.name) for _, m in self.readings), default=0)
        return max(150, min(230, snap(longest * 6.2 + 102)))

    @property
    def text_height(self) -> int:
        return ROW * (bool(self.label) + bool(self.state) + len(self.readings)) if self.symbol else 0

    def text_box(self) -> Optional[Tuple[int, int, int, int]]:
        if not self.text_height:
            return None
        w, h = self.size
        if self.side == "right":
            # Tucked under the line that leaves on the right, clear of the one that leaves at the bottom.
            top = self.anchor + 10 if "right" in SYMBOLS[self.kind].ports else (h - self.text_height) // 2
            return self.x + w + 6, self.y + top, self.text_w, self.text_height
        return self.x + (w - self.text_w) // 2, self.y + h + 4, self.text_w, self.text_height

    def box(self) -> Tuple[int, int, int, int]:
        t = self.text_box()
        x, y, r, b = self.x, self.y, self.x + self.size[0], self.y + self.size[1]
        if t:
            x, y, r, b = min(x, t[0]), min(y, t[1]), max(r, t[0] + t[2]), max(b, t[1] + t[3])
        return x, y, r - x, b - y


def guide() -> str:
    """How to write a screen, for people and for AI assistants."""
    symbols = "\n".join(f"- {k}: {s.about}. Ports: {', '.join(s.ports)}" for k, s in SYMBOLS.items())
    widgets = "\n".join(f"- {k}: {about}" for k, (about, _) in WIDGETS.items())
    return f"""# Writing a screen

A screen is JSON: {{"title", "items", "pipes"}}. Say what the equipment is and how it connects. Positions, symbols,
bindings and pipe routes are worked out for you.

Example:
{{"title": "Blending", "items": [
  {{"id": "a", "kind": "tank", "tag": "[default]Plant/Blending/Tank A"}},
  {{"id": "p", "kind": "pump", "tag": "[default]Plant/Blending/Pump 1"}},
  {{"id": "out", "kind": "arrow", "label": "To filling", "goto": "Filling"}}],
 "pipes": [{{"from": "a", "to": "p"}}, {{"from": "p", "to": "out"}}]}}

## Items
Every item needs a unique id and a kind. Optional:
- tag: a UDT instance path. Level, running state, alarms and up to 3 readings are then picked for you, and clicking opens its faceplate.
- level, state: override that pick with a member name such as "Level" or a full tag path. Use false for none.
- values: list of member names or full paths to show as readings, 4 at most. Use [] for none.
- label: the name shown. Defaults to the tag's name.
- cell: [column, row], to override the automatic place. Fractions are fine. Items on the same row get straight pipes.
- at: [x, y] in pixels of the top left corner. Only when cell isn't enough.
- size: [width, height] in pixels.
- goto: a screen title or page path to open on click.

## Symbols
{symbols}

## Widgets
{widgets}
Widgets without at go in a strip under the drawing.

## Pipes
- from, to: an item id, or id.port to force a port. Leave the port out unless it matters: the shortest clean run is picked.
- flow: an item id whose running state shows flow, or a full tag path. Defaults to a pump, valve or fan at either end.
- style: "main" (default), "minor" for utilities, "signal" for a dashed instrument line.
- label: short text on the line.

## Rules that make a good screen
- Aim for a drawing under 1650 pixels wide and 900 tall, which fits a 1920 by 1080 monitor beside the menu.
- One screen is one process unit, about 5 to 15 items. Split bigger areas and link them with arrows.
- List items in flow order. Put the main line on one row and side streams above or below it.
- Show only readings an operator acts on. Everything else is one click away in the faceplate.
- Colour means abnormal. Never ask for colours; there is no option for them.
- Only use tags that exist. Search for them; never guess a path.
- command and setpoint write to real equipment. Only use them when the person asked for controls, with "controls": true.
"""


# Reading the description ----------------------------------------------------

class Compiler:
    def __init__(self, spec: Any, index: TagIndex, project: Project, titles: Dict[str, str]):
        self.spec = spec if isinstance(spec, dict) else {}
        self.index, self.pr, self.titles = index, project, titles
        self.issues: List[Issue] = []
        self.items: Dict[str, Placed] = {}
        self.pipes: List[dict] = []
        self.size = (0, 0)
        self.spread = 1.0
        if not isinstance(spec, dict):
            self.error("screen", "A screen must be a JSON object")

    def error(self, where: str, message: str, fix: str = "") -> None:
        self.issues.append(Issue("error", where, message, fix))

    def warn(self, where: str, message: str, fix: str = "") -> None:
        self.issues.append(Issue("warning", where, message, fix))

    @property
    def ok(self) -> bool:
        return not any(i.level == "error" for i in self.issues)

    def pair(self, spec: dict, key: str, where: str, low: float) -> Optional[Tuple[float, float]]:
        v = spec.get(key)
        if v is None:
            return None
        if isinstance(v, (list, tuple)) and len(v) == 2 and all(
                isinstance(n, (int, float)) and not isinstance(n, bool) and low <= n <= 6000 for n in v):
            return v[0], v[1]
        self.error(where, f"{key} must be two numbers from {low:g} to 6000")
        return None

    def unknown(self, spec: dict, allowed: set, where: str) -> None:
        for k in spec:
            if k not in allowed:
                near = difflib.get_close_matches(str(k), allowed, 1)
                self.warn(where, f'"{k}" is not a setting and was ignored', f'Did you mean "{near[0]}"?' if near else "")

    def find(self, ref: Any, item: Optional[Item], where: str, what: str) -> Optional[Tuple[str, Member]]:
        """A full tag path and its description, from a member name or a path."""
        if not isinstance(ref, str) or not ref:
            self.error(where, f"{what} must be a member name or a tag path")
            return None
        if ref.startswith("["):
            full = ref
        elif item is not None:
            full = f"{item.full}/{ref}"
        else:
            self.error(where, f'{what} "{ref}" needs a tag on this item, or a full path such as "[default]Area/{ref}"')
            return None
        m = self.index.members.get(full)
        if m:
            return full, m
        if not self.index.known:
            return full, Member(ref, ref.rsplit("/", 1)[-1], "bool" if what in ("state", "flow") else "number", "Float4", fmt="#,##0.0")
        if item is not None and not ref.startswith("["):
            names = [m.path for m in self.index.of(item.full)]
            near = difflib.get_close_matches(ref, names, 3, 0.4) or names[:8]
            self.error(where, f'{item.type_path} has no member "{ref}"', "It has: " + ", ".join(near))
        else:
            self.error(where, f'Tag "{ref}" was not found', self.index.near(ref))
        return None

    def read(self) -> None:
        s = self.spec
        self.unknown(s, TOP_KEYS, "screen")
        if not isinstance(s.get("title"), str) or not s["title"].strip():
            self.error("screen", "title is missing")
        items = s.get("items")
        if not isinstance(items, list) or not items:
            self.error("screen", "items must be a list with at least one item")
            return
        if len(items) > 120:
            self.error("screen", f"{len(items)} items is too many for one screen", "Split it into several screens, about 5 to 15 items each.")
            return
        for n, i in enumerate(items):
            if isinstance(i, dict):
                self.read_item(i, n)
            else:
                self.error(f"items[{n}]", "An item must be a JSON object")
        pipes = s.get("pipes") or []
        if not isinstance(pipes, list):
            self.error("screen", "pipes must be a list")
            pipes = []
        for n, p in enumerate(pipes):
            if isinstance(p, dict):
                self.read_pipe(p, f"pipes[{n}]")
            else:
                self.error(f"pipes[{n}]", "A pipe must be a JSON object")

    def read_item(self, i: dict, n: int) -> None:
        key = i.get("id")
        where = f'item "{key}"' if key else f"items[{n}]"
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][\w-]*", key):
            self.error(where, "id must start with a letter and use only letters, digits, _ and -")
            return
        if key in self.items:
            self.error(where, "That id is used twice")
            return
        self.unknown(i, ITEM_KEYS, where)
        full = i.get("tag")
        item = None
        kind = i.get("kind")
        if isinstance(full, str) and full:
            item = self.index.items.get(full)
            if item is None and full not in self.index.members and self.index.known:
                self.error(where, f'Tag "{full}" was not found', self.index.near(full))
        elif full is not None and full != "":
            self.error(where, "tag must be text")
            full = None
        if kind in (None, "auto"):
            kind = guess(str(i.get("label") or full or key), item.type_path if item else "")
        if not isinstance(kind, str) or (kind not in SYMBOLS and kind not in WIDGETS):
            near = difflib.get_close_matches(str(kind), list(SYMBOLS) + list(WIDGETS), 1, 0.4)
            self.error(where, f'"{kind}" is not a kind of item', f'Did you mean "{near[0]}"?' if near else
                       "Use machine for equipment that has no symbol of its own.")
            return
        size = self.pair(i, "size", where, 10)
        natural = SYMBOLS[kind].size if kind in SYMBOLS else WIDGETS[kind][1]
        w, h = size or natural
        if kind in SYMBOLS:         # keep port positions on the grid
            w, h = _fit(kind, w, h)
        text = i.get("label")
        if text is None:
            text = "" if kind in ("arrow", "panel") else (item.name if item else str(full).rsplit("/", 1)[-1] if full else "")
        p = Placed(i, key, kind, (int(w), int(h)), str(text), item)
        self.items[key] = p
        self.pair(i, "at", where, 0)
        self.pair(i, "cell", where, 0)
        if kind in SYMBOLS:
            self.wire(p, full if isinstance(full, str) else None, where)
        else:
            self.read_widget(p, where)

    def wire(self, p: Placed, full: Optional[str], where: str) -> None:
        """Pick or look up the level, state, alarm and readings of a symbol."""
        i, item = p.spec, p.item
        members = self.index.of(item.full) if item else []
        shape = SYMBOLS[p.kind]
        if i.get("level") not in (None, False):
            p.level = self.find(i["level"], item, where, "level")
            if p.level and (p.level[1].kind != "number" or not p.level[1].scaled) and self.index.known:
                self.error(where, "The level tag needs an engineering range (engLow and engHigh)", "Show it in values instead.")
                p.level = None
            if shape.level is None:
                self.warn(where, f"{p.kind} has no level window, so the level is shown as a reading")
                if p.level:
                    p.readings.append(p.level)
                p.level = None
        elif i.get("level") is None and shape.level and item:
            m = next((m for m in members if m.kind == "number" and m.scaled and "level" in m.name.lower()), None)
            p.level = (f"{item.full}/{m.path}", m) if m else None
        if i.get("state") not in (None, False):
            hit = self.find(i["state"], item, where, "state")
            if hit and hit[1].kind != "bool":
                self.error(where, f"state needs an on/off tag, and {hit[0]} is a number or text")
            elif hit:
                p.state = hit[0]
                p.words = state_words(hit[1].name)
        elif i.get("state") is None and item and any(s["fill"] == "body" for s in shape.shapes):     # a tank doesn't run
            m = min((m for m in members if is_state(m, "valve" in p.kind)), key=lambda m: m.path.count("/"), default=None)
            p.state = f"{item.full}/{m.path}" if m else None
            if m:
                p.words = state_words(m.name)
                if "/" in m.path:       # say whose state it is, such as Feed Pump running
                    p.words = tuple(f"{m.path.split('/')[-2]} {w.lower()}" for w in p.words)
        if item and i.get("alarm") is not False and any(m.has_alarm for m in members):
            p.alarm = item.full
        values = i.get("values")
        if values is None:
            if item:
                shown = [m for m in key_members([m for m in members if m.kind == "number"])]
                p.readings += [(f"{item.full}/{m.path}", m) for m in shown]
                if p.level and p.level not in p.readings:
                    p.readings = [p.level] + p.readings[:2]
            elif full and full in self.index.members:
                p.readings.append((full, self.index.members[full]))
        elif isinstance(values, list):
            if len(values) > 4:
                self.warn(where, "Only the first 4 values are shown", "The rest are in the faceplate, one click away.")
            for v in values[:4]:
                hit = self.find(v, item, where, "value")
                if hit and hit not in p.readings:
                    p.readings.append(hit)
        else:
            self.error(where, "values must be a list")
        p.readings = [r for r in p.readings if r[0] != p.state]       # already there, in words
        p.side = "right" if i.get("text_side") == "right" or shape.text == "right" else "below"

    def read_widget(self, p: Placed, where: str) -> None:
        i = p.spec
        if p.kind == "text" and not (i.get("text") or i.get("label")):
            self.error(where, "text is missing")
        if p.kind == "panel" and not (i.get("at") and i.get("size")):
            self.error(where, "A panel needs at and size")
        if p.kind == "tile" and p.item is None:
            self.error(where, "A tile needs the tag of a UDT instance")
        if p.kind == "value":
            hit = self.find(i.get("tag"), None, where, "tag")
            p.readings = [hit] if hit else []
            if hit:
                p.label = str(i.get("label") or hit[1].name)
        if p.kind == "trend":
            tags = i.get("tags")
            if not isinstance(tags, list) or not tags:
                self.error(where, "A trend needs tags, a list of full tag paths")
            else:
                p.readings = [h for h in (self.find(t, None, where, "tag") for t in tags[:10]) if h]
                if len({h[1].units for h in p.readings}) > 2:
                    self.error(where, "A trend can only show two different units", "Split it into two trends.")
                hours = i.get("hours", 1)
                if not isinstance(hours, (int, float)) or isinstance(hours, bool) or not 0 < hours <= 720:
                    self.error(where, "hours must be a number up to 720")
                if p.size[0] < 260 or p.size[1] < 110:
                    self.error(where, "A trend needs at least 260 by 110 pixels to be readable", "Make it bigger, or leave size out.")
                dry = [h[1].name for h in p.readings if not h[1].history]
                if dry and self.index.known:
                    self.warn(where, f"No history is turned on for {', '.join(dry)}", "Those pens will be empty until history is enabled on the tags.")
        if p.kind == "button" and not i.get("goto"):
            self.error(where, "A button needs goto")
        if p.kind in ("command", "setpoint"):
            if self.spec.get("controls") is not True:
                self.error(where, f"A {p.kind} writes to equipment", 'Only add it if the person asked for controls, with "controls": true on the screen.')
            hit = self.find(i.get("tag"), None, where, "tag")
            p.readings = [hit] if hit else []
            p.label = str(i.get("label") or (hit[1].name if hit else p.kind))
            if hit and hit[1].read_only:
                self.error(where, f"{hit[0]} can't be written: {hit[1].read_only}",
                           "Use the tag the PLC reads its command or setpoint from. If there isn't one, say so instead of guessing.")
            if p.kind == "command" and not isinstance(i.get("value"), (bool, int, float, str)):
                self.error(where, "A command needs value, what to write")
            if p.kind == "setpoint":
                m = hit[1] if hit else None
                low = i.get("low", m.low if m and m.scaled else None)
                high = i.get("high", m.high if m and m.scaled else None)
                if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (low, high)) or low >= high:
                    self.error(where, "A setpoint needs low and high, the range an operator may enter")
                else:
                    i = p.spec = {**i, "low": low, "high": high}

    def read_pipe(self, p: dict, where: str) -> None:
        self.unknown(p, PIPE_KEYS, where)
        ends = []
        for key in ("from", "to"):
            name, _, port = str(p.get(key) or "").partition(".")
            item = self.items.get(name)
            if item is None:
                near = difflib.get_close_matches(name, self.items, 1, 0.4)
                self.error(where, f'{key} "{name}" is not the id of an item', f'Did you mean "{near[0]}"?' if near else "")
                return
            if not item.symbol:
                self.error(where, f'"{name}" is a {item.kind}, and pipes only connect symbols')
                return
            if port and port not in SYMBOLS[item.kind].ports:
                self.error(where, f'{item.kind} has no port "{port}"', "It has: " + ", ".join(SYMBOLS[item.kind].ports))
                return
            ends.append((item, port))
            if port == "bottom":
                item.side = "right"     # make room for the pipe
        if ends[0][0] is ends[1][0]:
            self.error(where, "A pipe can't connect an item to itself")
            return
        style = p.get("style", "main")
        if style not in ("main", "minor", "signal"):
            self.error(where, f'style "{style}" doesn\'t exist', "Use main, minor or signal.")
            return
        flow = p.get("flow")
        tag_path = None
        if isinstance(flow, str) and flow in self.items:
            tag_path = self.items[flow].state
            if tag_path is None:
                self.warn(where, f'"{flow}" has no running state, so the pipe never shows flow')
        elif flow not in (None, False, ""):
            hit = self.find(flow, None, where, "flow")
            tag_path = hit[0] if hit else None
        elif flow is None and style != "signal":
            movers = ("pump", "fan", "compressor", "valve", "control_valve", "conveyor")
            tag_path = next((e.state for e, _ in ends if e.kind in movers and e.state), None)
        self.pipes.append({"from": ends[0], "to": ends[1], "flow": tag_path, "style": style,
                           "label": str(p.get("label") or ""), "where": where})

    # Positions -----------------------------------------------------------------

    def place(self) -> None:
        for p in self.items.values():       # four lines need all four sides, so the text moves out of the way
            busy = sum(p in (e[0] for e in (pipe["from"], pipe["to"])) for pipe in self.pipes)
            if p.symbol and busy > 3 and "bottom" in SYMBOLS[p.kind].ports and p.spec.get("text_side") != "below":
                p.side = "right"
        pairs = [((p["from"][0].id, p["to"][0].id), p["style"]) for p in self.pipes]
        main = [ends for ends, style in pairs if style == "main"]
        linked = {i for ends, _ in pairs for i in ends}
        free = [p for p in self.items.values() if not p.spec.get("at") and (p.symbol or p.spec.get("cell"))]
        strip = [p for p in self.items.values() if not p.spec.get("at") and p not in free]
        fixed = {p.id: (float(p.spec["cell"][0]), float(p.spec["cell"][1])) for p in free if p.spec.get("cell")}
        ids = [p.id for p in free]
        grid = [i for i in ids if i in linked or i in fixed]
        first = [i for i in grid if i in fixed or any(i in ends for ends in main)]
        cells = assign_cells(first, [e for e in main if e[0] in first and e[1] in first], fixed)
        cells = place_beside(cells, grid, [ends for ends, _ in pairs if ends[0] in grid and ends[1] in grid])
        # Equipment with no pipes goes in rows below the process.
        base = max((r for _, r in cells.values()), default=-1) + 1
        rest = [i for i in ids if i not in cells]
        across = max(4, int(max((c for c, _ in cells.values()), default=0)) + 1)
        for n, i in enumerate(rest):
            cells[i] = (n % across, base + n // across)

        margin = 30
        bottom = margin
        if cells:
            left: Dict[float, float] = {}
            right: Dict[float, float] = {}
            up = down = 0.0
            for i, (c, _) in cells.items():
                p = self.items[i]
                x, y, w, h = p.box()
                left[c] = max(left.get(c, 0), p.size[0] / 2 - (x - p.x))
                right[c] = max(right.get(c, 0), x - p.x + w - p.size[0] / 2)
                up = max(up, p.anchor - (y - p.y))
                down = max(down, y - p.y + h - p.anchor)
            centre: Dict[float, float] = {}
            columns = sorted(left)
            for k, c in enumerate(columns):
                centre[c] = margin + left[c] if not k else centre[columns[k - 1]] + right[columns[k - 1]] + 60 * self.spread + left[c]
            pitch = up + down + 40 * self.spread
            for i, (c, r) in cells.items():
                p = self.items[i]
                p.x, p.y = snap(centre[c] - p.size[0] / 2), snap(margin + up + r * pitch - p.anchor)
        for p in self.items.values():
            if p.spec.get("at"):
                p.x, p.y = (snap(v) if p.symbol else int(v) for v in p.spec["at"])
        if self.items:
            done = [p for p in self.items.values() if p not in strip]
            bottom = max((p.box()[1] + p.box()[3] for p in done), default=0) + margin
            wide = max([1100] + [p.box()[0] + p.box()[2] for p in done])
            x = margin
            tall = 0
            for p in strip:
                if x > margin and x + p.size[0] > wide:
                    x, bottom, tall = margin, bottom + tall + 16, 0
                p.x, p.y = x, bottom
                x += p.size[0] + 16
                tall = max(tall, p.size[1])
        boxes = [p.box() for p in self.items.values()]
        need = (max(x + w for x, _, w, _ in boxes) + margin, max(y + h for _, y, _, h in boxes) + margin)
        for key, k in (("width", 0), ("height", 1)):
            v = self.spec.get(key)
            if v is None:
                continue
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 200 <= v <= 6000:
                self.error("screen", f"{key} must be a number from 200 to 6000")
            else:
                if v < need[k] - margin:
                    self.warn("screen", f"{key} {v:g} is too small for the items, so {need[k]} is used")
                need = (max(int(v), need[0]), need[1]) if k == 0 else (need[0], max(int(v), need[1]))
        self.size = need
        for p in self.items.values():
            if min(p.box()[:2]) < 0:
                self.error(f'item "{p.id}"', "Its text runs off the left or top edge", "Move it at least 40 pixels right or down.")
        self.overlaps()

    def overlaps(self) -> None:
        things = [p for p in self.items.values() if p.kind != "panel"]
        for n, a in enumerate(things):
            for b in things[n + 1:]:
                ax, ay, aw, ah = a.box()
                bx, by, bw, bh = b.box()
                if min(ax + aw, bx + bw) - max(ax, bx) > 2 and min(ay + ah, by + bh) - max(ay, by) > 2:
                    self.error(f'item "{a.id}"', f'It overlaps "{b.id}"',
                               f"{a.id} fills x {ax} to {ax + aw}, y {ay} to {ay + ah}. {b.id} fills x {bx} to {bx + bw}, y {by} to {by + bh}. "
                               "Move one, or remove at and cell to have them placed for you.")

    def run_pipes(self) -> None:
        blocks = []
        for p in self.items.values():
            if p.kind == "panel":
                continue
            blocks.append((p.x, p.y, *p.size))
            if p.text_box():
                blocks.append(p.text_box())
        router = self.router = Router(self.size[0], self.size[1], blocks)
        taken: Dict[Tuple[int, int], set] = {}
        rank = {"main": 0, "minor": 1, "signal": 2}

        def open_ports(end: Tuple[Placed, str], leaving: bool, style: str) -> List[Tuple[int, int, str]]:
            """Ports to try. A main line may share one with another main line going the same way; nothing else shares."""
            every = self.ports(*end, leaving, style)
            role = (style == "main", leaving) if style == "main" else (style, object())
            return every if end[1] else [p for p in every if taken.get(p[:2], {role}) == {role}] or every

        for pipe in sorted(self.pipes, key=lambda p: rank[p["style"]]):
            a, b = pipe["from"], pipe["to"]
            found = router.route(open_ports(a, True, pipe["style"]), open_ports(b, False, pipe["style"]), (a[0].id, b[0].id if pipe["style"] == "main" else pipe["where"]))
            if found:
                pipe["points"], pipe["crossings"] = found
                for point, leaving in ((pipe["points"][0], True), (pipe["points"][-1], False)):
                    taken.setdefault(point, set()).add((True, leaving) if pipe["style"] == "main" else (pipe["style"], object()))
            else:
                self.error(pipe["where"], f"There's no clear way from {a[0].id} to {b[0].id}",
                           "Leave more space around them, or remove at and cell to have them placed for you.")

    @staticmethod
    def ports(p: Placed, name: str, leaving: bool, style: str = "main") -> List[Tuple[int, int, str]]:
        shape = SYMBOLS[p.kind]
        names = [name] if name else list(shape.ports)
        if not name and style == "main" and p.kind not in ("tank", "mixer", "silo", "vessel", "machine", "exchanger", "motor", "instrument", "boiler", "chiller"):
            # In line equipment has a direction: in on the left, out on the right.
            names = [n for n in names if n == ("right" if leaving else "left")] or names
        if not name and p.side == "below" and p.text_height:
            names = [n for n in names if n != "bottom"] or names
        if not name and p.side == "right":
            names = [n for n in names if not n.startswith("right_")] or names
        return [(snap(p.x + shape.ports[n][0] * p.size[0]), snap(p.y + shape.ports[n][1] * p.size[1]), shape.ports[n][2]) for n in names]

    # Perspective ----------------------------------------------------------------

    def goto(self, target: Any, where: str) -> str:
        t = str(target)
        url = t if t.startswith("/") else self.titles.get(t.lower())
        if url is None:
            self.warn(where, f'goto "{t}" is not a screen yet, so the link will not work until it is made')
            url = f"/screen/{slug(t)}"
        return url

    def build(self) -> Tuple[str, dict]:
        colours = self.pr.colours
        custom: Dict[str, dict] = {}
        panels = [p for p in self.items.values() if p.kind == "panel"]
        rest = [p for p in self.items.values() if p.kind != "panel"]
        body = [self.widget(p) for p in panels] + ([self.pipe_layer(colours, custom)] if self.pipes else [])
        body += [self.pipe_label(pipe) for pipe in self.pipes if pipe["label"]]
        ids = [p.id for p in panels] + [""] * (len(body) - len(panels)) + [p.id for p in rest]
        body += [self.equipment(p) if p.symbol else self.widget(p) for p in rest]
        w, h = self.size
        canvas = comp("ia.container.coord", "Drawing", {"mode": "fixed", "style": {"minWidth": f"{w}px", "minHeight": f"{h}px"}}, body,
                      {"basis": f"{h}px", "shrink": 0})
        title = self.spec["title"].strip()
        self.names = {node["meta"]["name"]: i for node, i in zip(body, ids) if i}
        return title, view(flex("root", "Page", [canvas], column=True), w + 40, h + 40, None, custom)

    def pipe_layer(self, colours: Dict[str, str], custom: Dict[str, dict]) -> dict:
        elements: List[dict] = []
        bind: Dict[str, dict] = {}
        flows: Dict[str, str] = {}
        idle, moving = colours["pipe"], colours["flow"]
        used: Dict[str, int] = {}
        for pipe in sorted(self.pipes, key=lambda p: ("main", "minor", "signal").index(p["style"])):
            points = pipe["points"]
            run = f"{pipe['from'][0].name} to {pipe['to'][0].name}"
            used[run] = used.get(run, 0) + 1
            run += f" {used[run]}" if used[run] > 1 else ""
            width = {"main": 4, "minor": 2, "signal": 1.5}[pipe["style"]]
            (ax, ay), (bx, by) = points[-2], points[-1]
            dx, dy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
            size = 9 if pipe["style"] == "main" else 7
            stop = points if pipe["style"] == "signal" else points[:-1] + [(bx - dx * size, by - dy * size)]
            line = _dashes(stop) if pipe["style"] == "signal" else "M" + " L".join(f"{x} {y}" for x, y in stop)
            if pipe["crossings"]:       # a short gap in the line underneath reads as one pipe passing over another
                gaps = " ".join(f"M{x - 7} {y} H{x + 7}" if flat else f"M{x} {y - 7} V{y + 7}" for x, y, flat in pipe["crossings"])
                elements.append(_svg("path", f"{run} gap", colours, d=gaps, stroke="bg", w=width + 8))
            elements.append(_svg("path", run, colours, d=line, stroke="pipe", w=width))
            marks = [(len(elements) - 1, "stroke")]
            if pipe["style"] != "signal":
                tip = f"M{bx} {by} L{bx - dx * size - dy * size * .6:g} {by - dy * size - dx * size * .6:g} " \
                      f"L{bx - dx * size + dy * size * .6:g} {by - dy * size + dx * size * .6:g} Z"
                elements.append(_svg("path", f"{run} arrow", colours, d=tip, fill="pipe"))
                marks.append((len(elements) - 1, "fill"))
            if pipe["flow"]:
                if pipe["flow"] not in flows:
                    flows[pipe["flow"]] = f"flow{len(flows) + 1}"
                    custom[flows[pipe["flow"]]] = _direct(pipe["flow"])
                for k, part in marks:
                    bind[f"props.elements[{k}].{part}.paint"] = expr(
                        f"if({{view.custom.{flows[pipe['flow']]}}}, '{moving}', '{idle}')")
        w, h = self.size
        return comp("ia.shapes.svg", "Pipes", {"viewBox": f"0 0 {w} {h}", "elements": elements},
                    position={"x": 0, "y": 0, "width": w, "height": h}, bind=bind or None)

    def pipe_label(self, pipe: dict) -> dict:
        runs = list(zip(pipe["points"], pipe["points"][1:]))
        (ax, ay), (bx, by) = max(runs, key=lambda r: (r[0][1] == r[1][1], abs(r[0][0] - r[1][0]) + abs(r[0][1] - r[1][1])))
        flat = ay == by
        spots = []
        if flat:        # above the longest level run, where nothing else is
            low, high = sorted((ax, bx))
            spots = [(x - 60, ay - 22) for x in sorted(range(low + 20, high - 19, 10), key=lambda x: abs(x - (low + high) / 2))]
        clear = next((s for s in spots if not any(
            (gx, gy) in self.router.used or (gx, gy) in self.router.solid
            for gx in range(s[0] // GRID + 1, (s[0] + 120) // GRID + 1) for gy in range(s[1] // GRID + 1, (s[1] + 17) // GRID + 1))), None)
        x, y = clear or (spots[0] if spots else (ax + 8, (ay + by) // 2 - 9))
        return label(f"{pipe['label']} Line Text", "LineText" + (" Centred" if flat else ""), pipe["label"],
                     position={"x": max(0, x), "y": max(0, y), "width": 120, "height": 18})

    def equipment(self, p: Placed) -> dict:
        shape = SYMBOLS[p.kind]
        name, params = self.symbol_view(p)
        bx, by, bw, bh = p.box()
        kids = [comp("ia.display.view", "Symbol", {"path": name, "params": params},
                     position={"x": p.x - bx, "y": p.y - by, "width": p.size[0], "height": p.size[1]})]
        box = p.text_box()
        if box:
            tx, ty = box[0] - bx, box[1] - by
            align = "" if p.side == "right" else " Centred"
            if p.label:
                kids.append(label("Name", "EquipName" + align, p.label, position={"x": tx, "y": ty, "width": p.text_w, "height": ROW}))
                ty += ROW
            if p.state:
                on, off = p.words
                if p.kind == "mixer" and on in ("Running", "On"):       # the state is the motor's, not the tank's
                    on, off = f"Agitator {on.lower()}", f"Agitator {off.lower()}"
                kids.append(comp("ia.display.view", "State", {"path": "Gwbkit/Parts/Equipment State", "params": {
                    "tagPath": p.state, "onText": on, "offText": off, "side": "" if align else "left"}},
                    position={"x": tx, "y": ty, "width": p.text_w, "height": ROW}))
                self.pr.views["Gwbkit/Parts/Equipment State"] = part_equipment_state()
                ty += ROW
            for full, m in p.readings:
                kids.append(self.reading(full, m, m.name, {"x": tx, "y": ty, "width": p.text_w, "height": ROW}))
                ty += ROW
        if p.alarm:     # a frame around the symbol, with the priority at its top left corner
            kids.append(comp("ia.display.view", "Alarm", {"path": "Gwbkit/Parts/Alarm Frame", "params": {"tagPath": p.alarm}},
                             position={"x": p.x - bx - 14, "y": p.y - by - 14, "width": p.size[0] + 28, "height": p.size[1] + 28}))
            self.pr.views["Gwbkit/Parts/Alarm Frame"] = part_alarm_frame()
        click = ""
        hint = ""
        if p.spec.get("goto"):
            click = f"\tsystem.perspective.navigate('{_py(self.goto(p.spec['goto'], p.id))}')"
        elif p.item:
            face = self.pr.face_of(p.item)
            if face:
                click = (f"\tsystem.perspective.openPopup('gwbkit', '{face}', params={{'tagPath': '{_py(p.item.full)}', "
                         f"'name': '{_py(p.item.name)}'}}, title='{_py(p.item.name)}', {BESIDE})")
                hint = f"Open {p.item.name}"
        node = comp("ia.container.coord", p.name, {"mode": "fixed", "style": cls("Equip Link" if click else "Equip")}, kids,
                    {"x": bx, "y": by, "width": bw, "height": bh}, click=click)
        if hint:
            node["meta"]["tooltip"] = {"enabled": True, "text": hint}
        return node

    def reading(self, full: str, m: Member, name: str, position: dict) -> dict:
        base = {"tagPath": full, "label": m.name}
        if m.kind == "number":
            self.pr.views["Gwbkit/Parts/Reading"] = part_reading()
            part = "Reading"
            base.update(units=m.units, format=m.fmt, lowLimit=-BIG if m.low_limit is None else m.low_limit,
                        highLimit=BIG if m.high_limit is None else m.high_limit)
        else:
            part = "State" if m.kind == "bool" else "Word"
            self.pr.views[f"Gwbkit/Parts/{part}"] = part_state() if part == "State" else part_word()
            if part == "State":
                base.update(alarmWhen=-1 if m.alarm_when is None else int(m.alarm_when), **on_off(m))
        node = comp("ia.display.view", name, {"path": f"Gwbkit/Parts/{part}", "params": base}, position=position)
        node["meta"]["tooltip"] = {"enabled": True, "text": full_name(m) + (f": {m.doc}" if m.doc else "")}
        return node

    def symbol_view(self, p: Placed) -> Tuple[str, dict]:
        """The reusable view for this symbol with the features it needs, made once and shared."""
        parts = [p.kind.replace("_", " ").title()] + ["Level"] * bool(p.level) + ["State"] * bool(p.state)
        name = "Gwbkit/Symbols/" + " ".join(parts)
        params: Dict[str, Any] = {}
        if p.level:
            m = p.level[1]
            low, high = (m.low, m.high) if m.scaled else (0, 100)
            params.update(levelPath=p.level[0], low=low, high=high,
                          lowLimit=low if m.low_limit is None else m.low_limit, highLimit=high if m.high_limit is None else m.high_limit)
        if p.state:
            params["statePath"] = p.state
        if name not in self.pr.views:
            self.pr.views[name] = symbol(p.kind, bool(p.level), bool(p.state), self.pr.colours)
        return name, params

    def widget(self, p: Placed) -> dict:
        i, where = p.spec, f'item "{p.id}"'
        at = {"x": p.x, "y": p.y, "width": p.size[0], "height": p.size[1]}
        if p.kind == "text":
            return label(component_name(str(i.get("text") or p.label), "Text"), "Note", str(i.get("text") or p.label), position=at)
        if p.kind == "panel":
            return flex(p.name, "Panel", [label("Title", "Section", p.label, position={"shrink": 0})] if p.label else [], column=True, position=at)
        if p.kind == "value":
            full, m = p.readings[0]
            from .pages import readout
            node = readout(m, p.name, p.label)
            node.pop("propConfig")
            node["props"]["params"]["tagPath"] = full
            node["props"].pop("useDefaultViewHeight", None)
            node["position"] = at
            return node
        if p.kind == "tile":
            assert p.item is not None
            path = self.pr.tile_of(p.item)
            return comp("ia.display.view", p.name, {"path": path, "params": {"tagPath": p.item.full, "name": p.item.name}}, position=at)
        if p.kind == "alarms":
            return alarm_table(component_name(p.label, "Alarm Table"), self.pr.colours, at)
        if p.kind == "trend":
            from .pages import mini_chart
            names = [m.name for _, m in p.readings]
            pens = [(m.name if names.count(m.name) == 1 else " ".join(full.split("]", 1)[-1].split("/")[-2:]), full, m.units,
                     m.low if m.scaled else None, m.high if m.scaled else None) for full, m in p.readings]
            pens = [(f"{n} ({u})" if u else n, t, u, a, b) for n, t, u, a, b in pens]
            return mini_chart(component_name(p.label, "Trend"), pens, at, self.pr.colours, self.pr.dark, float(i.get("hours") or 1))
        if p.kind == "button":
            url = self.goto(i["goto"], where)
            return label(f"{p.label or i['goto']} Button", "Button Centred", p.label or str(i["goto"]), position=at,
                         click=f"\tsystem.perspective.navigate('{_py(url)}')")
        full, m = p.readings[0]
        self.pr.views["Gwbkit/Parts/Message"] = part_message()
        if p.kind == "command":
            self.pr.views["Gwbkit/Controls/Confirm Command"] = control_confirm()
            value = i["value"]
            script = (f"\tsystem.perspective.openPopup('gwbkit-write', 'Gwbkit/Controls/Confirm Command', params={{'tagPath': '{_py(full)}', "
                      f"'name': '{_py(p.label)}', 'value': {value!r}}}, title='{_py(p.label)}', modal=True, showCloseIcon=True)")
            return label(f"{p.label} Button", "Button Command Centred", p.label, position=at, click=script)
        self.pr.views["Gwbkit/Controls/Enter Setpoint"] = control_setpoint()
        self.pr.views["Gwbkit/Parts/Reading"] = part_reading()
        script = (f"\tsystem.perspective.openPopup('gwbkit-write', 'Gwbkit/Controls/Enter Setpoint', params={{'tagPath': '{_py(full)}', "
                  f"'name': '{_py(p.label)}', 'low': {float(i['low'])!r}, 'high': {float(i['high'])!r}, 'units': '{_py(m.units)}'}}, "
                  f"title='{_py(p.label)}', modal=True, showCloseIcon=True)")
        return flex(f"{p.label} Setpoint", "Setpoint", [
            embed("Now", "Gwbkit/Parts/Reading", {"tagPath": full, "label": p.label, "units": m.units, "format": m.fmt,
                                                 "lowLimit": -BIG, "highLimit": BIG}, position={"grow": 1, "basis": "0px"}),
            label("Change", "Button Command Centred", "Change", click=script, position={"basis": "96px", "shrink": 0})], position=at)

    def layout(self) -> List[dict]:
        return [{"id": p.id, "kind": p.kind, "at": [p.x, p.y], "size": list(p.size), "box": list(p.box()),
                 "shows": {k: v for k, v in (("level", p.level and p.level[0]), ("state", p.state),
                                             ("values", [r[0] for r in p.readings]), ("alarms", p.alarm)) if v}}
                for p in self.items.values()]


# Helpers ----------------------------------------------------------------------

def _fit(kind: str, w: float, h: float) -> Tuple[int, int]:
    """The nearest size that keeps ports on the grid and round things round."""
    if kind in ("tank", "vessel"):      # nothing on these looks wrong stretched
        return max(40, snap(w / 2) * 2), max(40, snap(h / 2) * 2)
    w0, h0 = SYMBOLS[kind].size
    if (w, h) == (w0, h0):
        return w0, h0
    scale = max(0.3, min(w / w0, h / h0))
    best = min(((a, b) for a in range(20, 1000, 20) for b in range(20, 1000, 20)
                if abs(a - w0 * scale) <= 20 and abs(b - h0 * scale) <= 20),
               key=lambda s: abs(s[0] / s[1] - w0 / h0) / (w0 / h0) * 3 + abs(s[1] / (h0 * scale) - 1), default=(w0, h0))
    return best


def _py(text: str) -> str:
    """Safe inside a single quoted Python string on one line."""
    return re.sub(r"[\r\n\t]", " ", text.replace("\\", "\\\\").replace("'", "\\'"))


def _direct(path: str) -> dict:
    return {"type": "tag", "config": {"mode": "direct", "tagPath": path, "fallbackDelay": 2.5}}


def _param(name: str) -> dict:
    return {"type": "tag", "config": {"mode": "indirect", "tagPath": "{path}", "references": {"path": f"{{view.params.{name}}}"},
                                      "fallbackDelay": 2.5}}


def _svg(kind: str, name: str, colours: Dict[str, str], fill: str = "none", stroke: str = "none", w: float = 0, **shape: Any) -> dict:
    out: Dict[str, Any] = {"type": kind, "name": name, **{k: v if isinstance(v, str) else f"{v:g}" for k, v in shape.items()}}
    out["fill"] = {"paint": colours.get(fill, "none")}
    if stroke != "none" and w:
        out["stroke"] = {"paint": colours[stroke], "width": f"{w:g}"}
    return out


def _dashes(points: List[Tuple[int, int]], dash: int = 7, gap: int = 5) -> str:
    """A dashed line as separate strokes, which needs no dash setting."""
    out = []
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        dx, dy = (bx > ax) - (bx < ax), (by > ay) - (by < ay)
        length = abs(bx - ax) + abs(by - ay)
        for s in range(0, length, dash + gap):
            e = min(s + dash, length)
            out.append(f"M{ax + dx * s} {ay + dy * s} L{ax + dx * e} {ay + dy * e}")
    return " ".join(out)


def symbol(kind: str, level: bool, state: bool, colours: Dict[str, str]) -> dict:
    shape = SYMBOLS[kind]
    w, h = shape.size
    elements = []
    bind: Dict[str, dict] = {}
    params: Dict[str, Any] = {}
    custom: Dict[str, dict] = {}

    def draw(shapes: List[dict]) -> None:
        for s in map(dict, shapes):
            t, name, fill, stroke, sw = (s.pop(k) for k in ("type", "name", "fill", "stroke", "w"))
            if fill == "body" and state:
                bind[f"props.elements[{len(elements)}].fill.paint"] = expr(f"if({{view.custom.on}}, '{colours['on']}', '{colours['off']}')")
            elements.append(_svg(t, name, colours, "shell" if fill == "body" and not state else "off" if fill == "body" else fill, stroke, sw, **s))

    draw(shape.shapes)
    if state:
        params["statePath"] = ""
        custom["on"] = _param("statePath")
    if level and shape.level:
        x, y, lw, lh = shape.level
        params.update(levelPath="", low=0, high=100, lowLimit=0, highLimit=100)
        custom["level"] = _param("levelPath")
        part = lambda v: f"max(0, min(1, ({v} - {{view.params.low}}) / max({{view.params.high}} - {{view.params.low}}, 0.000001)))"  # noqa: E731
        now = part("{view.custom.level}")
        elements.append(_svg("rect", "level window", colours, "inset", "line", 1, x=x, y=y, width=lw, height=lh))
        k = len(elements)
        elements.append(_svg("rect", "level", colours, "level", x=x + 1, y=y + lh / 2, width=lw - 2, height=lh / 2))
        bind[f"props.elements[{k}].y"] = expr(f"{y} + {lh} * (1 - {now})")
        bind[f"props.elements[{k}].height"] = expr(f"{lh} * {now}")
        # A scale in quarters, and a pointer at each limit, so how close it is shows at a glance.
        ticks = " ".join(f"M{x + lw - (12 if q % 2 == 0 else 7):g} {y + lh * q / 4:g} H{x + lw:g}" for q in range(1, 4))
        elements.append(_svg("path", "scale", colours, stroke="line", w=1, d=ticks))
        for m, limit in (("high limit", "highLimit"), ("low limit", "lowLimit")):
            k = len(elements)
            at = f"({y} + {lh} * (1 - {part('{view.params.' + limit + '}')}))"
            elements.append(_svg("path", m, colours, "ink", d=f"M{x + lw:g} {y:g} l8 -5 v10 Z"))
            bind[f"props.elements[{k}].d"] = expr(f"'M{x + lw:g} ' + toStr({at}) + ' l8 -5 v10 Z'")
    draw(shape.over)
    art = comp("ia.shapes.svg", "Art", {"viewBox": f"0 0 {w} {h}", "preserveAspectRatio": "none", "elements": elements},
               position={"x": 0, "y": 0, "width": 1, "height": 1}, bind=bind or None)
    return view(comp("ia.container.coord", "root", {"mode": "percent", "style": {"overflow": "visible"}}, [art]), w, h, params, custom)


def part_alarm_frame() -> dict:
    border = flex("Border", "Frame", [], position={"grow": 1}, bind={"props.style.classes": expr(
        f"'Gwbkit/Frame Gwbkit/E' + toStr({PRIORITY}) + if(coalesce({{view.custom.alarm.unacked}}, 0) > 0, ' Gwbkit/New', '')")})
    return view(flex("root", "FrameRoom", [border, alarm_icon(position={"shrink": 0})]), 148, 168, {"tagPath": ""}, alarm_status())


def part_equipment_state() -> dict:
    """The running state in words, so it never depends on seeing white from grey."""
    v = "{view.custom.value}"
    return view(flex("root", "Reading", [label("State", "StateText Centred", position={"grow": 1}, bind={
        "props.text": expr(f"if(isNull({v}), '---', if({v}, {{view.params.onText}}, {{view.params.offText}}))"),
        "props.style.classes": expr(f"if(coalesce({v}, false), 'Gwbkit/StateText Gwbkit/StateOn', 'Gwbkit/StateText') + if({{view.params.side}} = 'left', '', ' Gwbkit/Centred')")})]),
        150, 20, {"tagPath": "", "onText": "Running", "offText": "Stopped", "side": ""}, {"value": tag()})


def part_reading() -> dict:
    v, past = "{view.custom.value}", "{view.custom.past}"
    return view(flex("root", "Reading", [
        label("Name", "ReadName", position={"grow": 1}, bind={"props.text": prop("view.params.label")}),
        limit_flag(f"{past} != 0", f"if({past} = 1, 'H', 'L')"),
        label("Value", "ReadValue", position={"shrink": 0}, bind={"props.text": expr(f"if(isNull({v}), '---', numberFormat({v}, {{view.params.format}}))")}),
        label("Units", "ReadUnits", position={"shrink": 0}, bind={"props.text": prop("view.params.units")})]), 150, 20,
        {"tagPath": "", "label": "", "units": "", "format": "#,##0.0", "lowLimit": -BIG, "highLimit": BIG},
        {"value": tag(), "past": expr(f"if(isNull({v}), 0, if({v} > {{view.params.highLimit}}, 1, if({v} < {{view.params.lowLimit}}, -1, 0)))"),
         "priority": flag_priority(f"{past} != 0")})


def part_state() -> dict:
    v = "{view.custom.value}"
    return view(flex("root", "Reading", [
        label("Name", "ReadName", position={"grow": 1}, bind={"props.text": prop("view.params.label")}),
        limit_flag("{view.custom.bad}", "'!'"),
        label("Value", "ReadValue", position={"shrink": 0}, bind={
            "props.text": expr(f"if(isNull({v}), '---', if({v}, {{view.params.onText}}, {{view.params.offText}}))")})]),
        150, 20, {"tagPath": "", "label": "", "alarmWhen": -1, "onText": "On", "offText": "Off"},
        {"value": tag(), "bad": expr(bool_bad(v)), "priority": flag_priority("{view.custom.bad}")})


def part_word() -> dict:
    return view(flex("root", "Reading", [
        label("Name", "ReadName", position={"grow": 1}, bind={"props.text": prop("view.params.label")}),
        label("Value", "ReadValue", position={"shrink": 0}, bind={"props.text": tag()})]), 150, 20, {"tagPath": "", "label": ""})


def part_message() -> dict:
    return view(flex("root", "Part", [label("Text", "Quiet", bind={"props.text": prop("view.params.text")})]), 300, 24, {"text": ""})


WRITE = ("\t\tresult = system.tag.writeBlocking([self.view.params.tagPath], [value])[0]\n"
         "\t\tif result.isGood():\n"
         "\t\t\tsystem.perspective.closePopup('gwbkit-write')\n"
         "\t\telse:\n"
         "\t\t\tself.view.custom.message = 'Not written: ' + str(result)\n")


def _popup(kids: List[dict], params: dict, height: int, code: str, go: str) -> dict:
    buttons = flex("Buttons", "Line", [
        label("Cancel", "Button Centred", "Cancel", position={"grow": 1, "basis": "0px"}, click="\tsystem.perspective.closePopup('gwbkit-write')"),
        label("Go", "Button Command Centred", go, position={"grow": 1, "basis": "0px"}, click=code)], position={"shrink": 0})
    note = label("Message", "Problem", bind={"props.text": prop("view.custom.message")}, position={"shrink": 0, "basis": "20px"})
    v = view(flex("root", "Face", kids + [note, buttons], column=True), 340, height, params)
    v["custom"]["message"] = ""
    return v


def control_confirm() -> dict:
    return _popup([label("Ask", "FaceTitle", bind={"props.text": expr("{view.params.name} + '?'")}),
                   label("What", "Quiet Wrapped", bind={"props.text": expr("'Writes ' + toStr({view.params.value}) + ' to ' + {view.params.tagPath}")})],
                  {"tagPath": "", "name": "", "value": 0}, 190,
                  "\tvalue = self.view.params.value\n\tif self.view.params.tagPath:\n" + WRITE, "Confirm")


def control_setpoint() -> dict:
    entry = comp("ia.input.numeric-entry-field", "Entry", {"value": None}, position={"basis": "40px", "shrink": 0})
    code = ("\tvalue = self.parent.parent.getChild('Entry').props.value\n"
            "\tlow, high = self.view.params.low, self.view.params.high\n"
            "\tif value is None or not (low <= value <= high):\n"
            "\t\tself.view.custom.message = 'Enter a number from %s to %s' % (low, high)\n"
            "\telse:\n" + WRITE)
    return _popup([label("Ask", "FaceTitle", bind={"props.text": prop("view.params.name")}),
                   label("What", "Quiet Wrapped", bind={"props.text": expr(
                       "toStr({view.params.low}) + ' to ' + toStr({view.params.high}) + ' ' + {view.params.units}")}), entry],
                  {"tagPath": "", "name": "", "low": 0, "high": 0, "units": ""}, 230, code, "Write")


# Entry point ------------------------------------------------------------------

def compile_screen(spec: Any, index: TagIndex, project: Project, titles: Optional[Dict[str, str]] = None
                   ) -> Tuple[Optional[str], List[Issue], List[dict]]:
    """Add one screen to a project. Returns its page address, what's wrong, and where things went."""
    c = Compiler(spec, index, project, titles or {})
    c.read()
    if not c.items or not c.ok:
        return None, c.issues, c.layout()
    known = list(c.issues)
    for c.spread in (1.0, 1.7, 3.0):        # a tangle usually only needs more room
        c.issues = list(known)
        c.place()
        if not c.ok:
            break
        c.run_pipes()
        if c.ok:
            break
    if c.ok and c.size[0] > 1700:
        c.warn("screen", f"The drawing is {c.size[0]} pixels wide, so it scrolls sideways on a normal 1920 pixel monitor",
               "Split it into two screens, or use cell to fold the flow onto a second row.")
    if not c.ok:
        return None, c.issues, c.layout()
    title, v = c.build()
    for p in c.items.values():
        project.drawn.update({f"{p.item.full}/{m.path}": m for m in index.of(p.item.full)} if p.item else {})
        project.drawn.update(p.readings + ([p.level] if p.level else []))
    for t in [p.state for p in c.items.values()] + [x["flow"] for x in c.pipes]:
        if t:
            project.drawn.setdefault(t, index.members.get(t) or Member(t, t, "bool", "Boolean"))
    url = f"/screen/{slug(title)}"
    project.add_screen(url, title, f"Gwbkit/Screens/{safe(title).replace('/', '_')}", v,
                       sorted({p.alarm for p in c.items.values() if p.alarm}))
    project.ids[project.pages[url]["viewPath"]] = c.names
    return url, c.issues, c.layout()


def issue_dicts(issues: List[Issue]) -> List[dict]:
    return [{k: v for k, v in asdict(i).items() if v} for i in issues]
