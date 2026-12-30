"""Generate a Perspective project from the UDTs and instances in a gateway.

Pages follow high performance HMI practice (ISA-101): a quiet grey screen, normal
ranges drawn on every scaled value, running equipment white and stopped equipment
grey with the state in words, and strong colour only for alarms, by priority.
Every page has the same header with the alarm banner, and the same menu.
Everything is display only. No generated component writes to a tag.
"""

from __future__ import annotations

import json
import re
import unicodedata
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .loader import Backup, LoadError, Provider, join
from .model import Item, Member, instances, key_members, sections

ASSETS = Path(__file__).parent / "assets"
P = "com.inductiveautomation.perspective"
BIG = 1e12          # stands in for "no limit", so expressions never compare with null
MAX_PENS = 12
AREAS = "Equipment by area"
# Faceplates open on the right, so they rarely cover the equipment they belong to.
BESIDE = "position={'right': 20, 'top': 80}, showCloseIcon=True, draggable=True, modal=False, overlayDismiss=True"
MAX_CHIPS = 40       # equipment listed by name on a card; past this the card lists its sub areas
MAX_TILES = 60       # live tiles on one page before it splits into its subfolders
HEADER = 60          # pixels tall
MAX_ROWS = 100       # rows on a comparison page


# Small builders -------------------------------------------------------------

def comp(kind: str, name: str, props: Optional[dict] = None, children: Optional[list] = None,
         position: Optional[dict] = None, bind: Optional[dict] = None, click: str = "") -> dict:
    node: Dict[str, Any] = {"type": kind, "meta": {"name": component_name(name)}}
    if position:
        node["position"] = position
    node["props"] = props or {}
    if bind:
        node["propConfig"] = {k: {"binding": v} for k, v in bind.items()}
    if click:
        node["events"] = {"dom": {"onClick": {"type": "script", "scope": "G", "config": {"script": click}}}}
    if children is not None:
        taken: Dict[str, int] = {}
        for c in children:      # siblings can't share a name
            base = n = c["meta"]["name"]
            while n in taken:
                taken[base] += 1
                n = f"{base} {taken[base]}"
            taken[n] = 1
            c["meta"]["name"] = n
        node["children"] = children
    return node


def component_name(text: str, spare: str = "Item") -> str:
    """A name the Designer accepts and bindings can point at: letters, digits, spaces, _ and -, not starting with a digit."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    plain = re.sub(r"\s+", " ", re.sub(r"[^\w -]+", " ", plain)).strip(" -")
    if not re.search(r"[A-Za-z0-9]", plain):
        return spare
    return plain if re.match(r"[A-Za-z_]", plain) else "_" + plain


# Perspective writes a container's alignment straight onto the element, which beats
# any style class, so these have to be properties and can't live in the stylesheet.
ALIGN = {'Cards': 'flex-start', 'Chip': 'center', 'TileHead': 'center', 'Line': 'center', 'FaceHead': 'center', 'Row': 'center',
         'Reading': 'center', 'Setpoint': 'center', 'Header': 'center', 'Banner': 'center', 'Counts': 'center', 'NavLink': 'center',
         'Frame': 'stretch'}
JUSTIFY = {'Part': 'center', 'Heading': 'center'}


def cls(name: str) -> dict:
    return {"classes": " ".join(f"Gwbkit/{n}" for n in name.split())}


def flex(name: str, style: str, children: list, column: bool = False, **kw) -> dict:
    props = {"direction": "column" if column else "row", "style": cls(style)}
    for key, table in (("alignItems", ALIGN), ("justify", JUSTIFY)):
        value = next((table[c] for c in reversed(style.split()) if c in table), None)
        if value:
            props[key] = value
    if kw.pop("wrap", False):
        props["wrap"] = "wrap"
    return comp("ia.container.flex", name, props, children, **kw)


def label(name: str, style: str, text: str = "", **kw) -> dict:
    return comp("ia.display.label", name, {"text": text, "style": cls(style)}, **kw)


def embed(name: str, path: str, params: dict, bind: Optional[dict] = None, position: Optional[dict] = None) -> dict:
    return comp("ia.display.view", name, {"path": path, "params": params, "useDefaultViewHeight": True},
                bind=bind, position=position or {"shrink": 0})


def repeater(name: str, path: str, rows: List[dict], column: bool = False, style: str = "Repeat") -> dict:
    return comp("ia.display.flex-repeater", name, {
        "path": path, "direction": "column" if column else "row", "wrap": "nowrap" if column else "wrap",
        "useDefaultViewWidth": not column, "useDefaultViewHeight": True, "instances": rows, "style": cls(style),
    }, position={"shrink": 0})


def expr(e: str) -> dict:
    return {"type": "expr", "config": {"expression": e}}


def prop(path: str) -> dict:
    return {"type": "property", "config": {"path": path}}


def tag(suffix: str = "") -> dict:
    """A tag below the tagPath parameter. Bad quality shows through Perspective's own overlay."""
    return {"type": "tag", "config": {"mode": "indirect", "tagPath": "{path}" + suffix,
                                      "references": {"path": "{view.params.tagPath}"}, "fallbackDelay": 2.5}}


ALARM_SCRIPT = '''"""What the alarm system says about a tag and everything below it.

The header, the menu and every piece of equipment ask, so the alarm system is asked
once every couple of seconds for all of them. Works the same on Ignition 8.1 and 8.3.
Priorities are 1 low (and diagnostic), 2 medium, 3 high, 4 critical, and 0 for no alarm.
"""

_LEVEL = {"Critical": 4, "High": 3, "Medium": 2}
_seen = {"time": 0, "below": {}, "top": {}}


def _tag(source):
    """prov:default:/tag:Area/Tank/Level:/alm:High becomes [default]Area/Tank/Level"""
    provider, _, rest = source.partition(":/tag:")
    return "[" + provider.replace("prov:", "", 1) + "]" + rest.partition(":/alm:")[0]


def _look():
    now = system.date.toMillis(system.date.now())
    if 0 <= now - _seen["time"] < 1500:
        return _seen
    below, first = {}, None
    counts = [0, 0, 0, 0, 0]
    for event in system.alarm.queryStatus(state=["ActiveUnacked", "ActiveAcked"]):
        level = _LEVEL.get(str(event.getPriority()), 1)
        new = 0 if event.isAcked() else 1
        counts[level] += 1
        path = _tag(unicode(event.getSource()))
        when = event.getActiveData().getTimestamp() if event.getActiveData() else 0
        if first is None or (level, new, when) > first[:3]:
            first = (level, new, when, path, unicode(event.getName()))
        part = path.lower()
        while part:
            here = below.setdefault(part, {"count": 0, "priority": 0, "unacked": 0})
            here["count"] += 1
            here["unacked"] += new
            here["priority"] = max(here["priority"], level)
            part = part.rpartition("/")[0]
    top = {"count": sum(counts), "critical": counts[4], "high": counts[3], "medium": counts[2], "low": counts[1],
           "priority": 0, "unacked": 0, "time": "", "what": ""}
    if first:
        words = first[3].partition("]")[2].split("/")
        top.update(priority=first[0], unacked=first[1], what=" / ".join(words[-3:]) + ": " + first[4],
                   time=system.date.format(system.date.fromMillis(first[2]), "HH:mm:ss") if first[2] else "")
    _seen.update(below=below, top=top, time=now)
    return _seen


def status(paths):
    """Count, highest priority and unacknowledged alarms below some tags. Several paths are separated by |"""
    below = _look()["below"]
    out = {"count": 0, "priority": 0, "unacked": 0}
    for path in unicode(paths or "").lower().split("|"):
        here = below.get(path)
        if here:
            out = {"count": out["count"] + here["count"], "unacked": out["unacked"] + here["unacked"],
                   "priority": max(out["priority"], here["priority"])}
    return out


def priority(path):
    return status(path)["priority"]


def banner():
    """The alarm to look at first, and how many there are of each priority."""
    return _look()["top"]
'''


def alarm_status(path: str = "{view.params.tagPath}") -> Dict[str, dict]:
    """The custom property that views showing alarms share. It has count, priority and unacked."""
    return {"alarm": expr(f"runScript('gwbkit.status', 2000, {path})")}


PRIORITY = "coalesce({view.custom.alarm.priority}, 0)"
COUNT = "coalesce({view.custom.alarm.count}, 0)"
PRIORITIES = ("critical", "high", "medium", "low")


RUN_WORDS = ("running", "run", "open", "started", "on", "enabled", "active", "isrunning", "isopen", "stsrunning")


def is_state(m: Member, valve: bool = False) -> bool:
    """Whether an on/off tag says that the equipment itself runs or is open. Steam Valve Open on a skid doesn't."""
    n = re.sub(r"[^a-z]", "", m.name.lower())
    return m.kind == "bool" and m.alarm_when is None and (n in RUN_WORDS or n.endswith("running") or valve and n in ("valveopen", "opened"))


def alarm_icon(name: str = "Alarm Icon", level: str = PRIORITY, **kw) -> dict:
    """Shape, colour and number all say the priority, so it reads without colour too: 1 is critical, 4 is low."""
    return label(name, "Icon", bind={
        "props.text": expr(f"toStr(5 - {level})"), "position.display": expr(f"{level} > 0"),
        "props.style.classes": expr(f"'Gwbkit/Icon Gwbkit/P' + toStr({level})")}, **kw)


def limit_flag(bad: str, text: str) -> dict:
    """A letter beside a value that's past a limit, in the colour of its alarm, or plain if no alarm is active for it."""
    return label("Flag", "Flag", position={"shrink": 0}, bind={
        "props.text": expr(text), "position.display": expr(bad),
        "props.style.classes": expr("'Gwbkit/Flag Gwbkit/F' + toStr(coalesce({view.custom.priority}, 0))")})


def flag_priority(bad: str) -> dict:
    return expr(f"if({bad}, coalesce(runScript('gwbkit.priority', 2000, {{view.params.tagPath}}), 0), 0)")


def state_words(name: str) -> Tuple[str, str]:
    """What an on/off tag says when it's on and when it's off, from its name."""
    n = re.sub(r"[^a-z]", "", name.lower())
    for pattern, words in ((r"run|start", ("Running", "Stopped")), (r"open", ("Open", "Closed")), (r"closed$", ("Closed", "Open")),
                           (r"fault|trip|fail", ("Faulted", "OK")), (r"auto", ("Auto", "Manual")),
                           (r"enable", ("Enabled", "Disabled"))):
        if re.search(pattern, n):
            return words
    return "On", "Off"


def view(root: dict, width: int, height: int, params: Optional[dict] = None, custom: Optional[dict] = None) -> dict:
    out: Dict[str, Any] = {"custom": {k: None for k in custom or {}}, "params": params or {}, "propConfig": {},
                           "props": {"defaultSize": {"width": width, "height": height}}, "root": root}
    for k in params or {}:
        out["propConfig"][f"params.{k}"] = {"paramDirection": "input", "persistent": True}
    for k, b in (custom or {}).items():
        out["propConfig"][f"custom.{k}"] = {"binding": b}
    root["meta"]["name"] = "root"
    return out


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "area"


def safe(text: str) -> str:
    """A name that's legal for a view or component."""
    return re.sub(r"[^\w /-]", "_", text).strip() or "Item"


def open_popup(path: str) -> str:
    return (f"\tsystem.perspective.openPopup('gwbkit', '{path}', "
            "params={'tagPath': self.view.params.tagPath, 'name': self.view.params.name}, "
            f"title=self.view.params.name, {BESIDE})")


# Reusable parts -------------------------------------------------------------

def part_analog() -> dict:
    v, lo, hi, a, b = ("{view.custom.value}", "{view.params.lowLimit}", "{view.params.highLimit}",
                       "{view.params.low}", "{view.params.high}")
    span = f"max({b} - {a}, 0.000001)"
    at = lambda x: f"max(0, min(1, ({x} - {a}) / {span}))"  # noqa: E731
    bar = comp("ia.container.coord", "Bar", {"mode": "percent", "style": cls("Bar")}, [
        flex("Normal Range", "BarNormal", [], position={"x": 0, "y": 0, "width": 1, "height": 1},
             bind={"position.x": expr(at(lo)), "position.width": expr(f"{at(hi)} - {at(lo)}")}),
        flex("Marker", "BarMarker", [], position={"x": 0, "y": 0, "width": 0.014, "height": 1},
             bind={"position.x": expr(f"{at(v)} * 0.986"), "props.style.classes": expr(f"if(isNull({v}), 'Gwbkit/Gone', 'Gwbkit/BarMarker')")}),
    ], position={"basis": "12px", "shrink": 0}, bind={"position.display": prop("view.params.scaled")})
    past = "{view.custom.past}"
    top = flex("Line", "Line", [
        label("Name", "Name", position={"grow": 1}, bind={"props.text": prop("view.params.label")}),
        limit_flag(f"{past} != 0", f"if({past} = 1, 'H', 'L')"),
        label("Value", "Value", position={"shrink": 0}, bind={"props.text": expr(f"if(isNull({v}), '---', numberFormat({v}, {{view.params.format}}))")}),
        label("Units", "Units", position={"shrink": 0}, bind={"props.text": prop("view.params.units")}),
    ], position={"shrink": 0})
    return view(flex("root", "Part", [top, bar], column=True), 300, 46, {
        "tagPath": "", "label": "", "units": "", "format": "#,##0.0", "scaled": False,
        "low": 0, "high": 100, "lowLimit": -BIG, "highLimit": BIG,
    }, {"value": tag(), "past": expr(f"if(isNull({v}), 0, if({v} > {hi}, 1, if({v} < {lo}, -1, 0)))"),
        "priority": flag_priority(f"{past} != 0")})


def bool_bad(v: str) -> str:
    """alarmWhen is 1 when true is abnormal, 0 when false is, and -1 when neither is."""
    return f"if(isNull({v}), false, if({{view.params.alarmWhen}} = 1, {v}, if({{view.params.alarmWhen}} = 0, !{v}, false)))"


def part_status() -> dict:
    v = "{view.custom.value}"
    return view(flex("root", "Part Line", [
        label("Name", "Name", position={"grow": 1}, bind={"props.text": prop("view.params.label")}),
        limit_flag("{view.custom.bad}", "'!'"),
        label("State", "Pill", position={"shrink": 0}, bind={
            "props.text": expr(f"if(isNull({v}), '---', if({v}, {{view.params.onText}}, {{view.params.offText}}))"),
            "props.style.classes": expr(f"if(coalesce({v}, false), 'Gwbkit/Pill Gwbkit/PillOn', 'Gwbkit/Pill')")}),
    ]), 300, 32, {"tagPath": "", "label": "", "alarmWhen": -1, "onText": "On", "offText": "Off"},
        {"value": tag(), "bad": expr(bool_bad(v)), "priority": flag_priority("{view.custom.bad}")})


def part_text() -> dict:
    return view(flex("root", "Part Line", [
        label("Name", "Name", position={"grow": 1}, bind={"props.text": prop("view.params.label")}),
        label("Value", "TextValue", bind={"props.text": tag()}),
    ]), 300, 32, {"tagPath": "", "label": ""})


def part_chip() -> dict:
    """One piece of equipment as a row: its alarm, its name and the value to watch.

    probe is the member to watch. Without data the row says so, so a dead PLC never looks healthy.
    """
    p = "{view.params.probe}"
    lost = f"({p} != '' && !{{view.custom.good}})"
    v = "{view.custom.value}"
    live = {**expr(f"if({p} = '', null, tag({{view.params.tagPath}} + '/' + {p}))"), "overlayOptOut": True}
    return view(flex("root", "Chip", [
        alarm_icon(position={"shrink": 0}),
        label("Name", "ChipName", position={"grow": 1}, bind={"props.text": prop("view.params.name")}),
        label("Lost", "Lost", "No data", position={"shrink": 0}, bind={"position.display": expr(lost)}),
        label("Value", "ReadValue", position={"shrink": 0}, bind={
            "position.display": expr(f"{p} != '' && {{view.custom.good}}"),
            "props.style.classes": expr("if({view.params.onText} = '', 'Gwbkit/ReadValue', 'Gwbkit/StateText')"),
            "props.text": expr(f"if(isNull({v}), '', if({{view.params.onText}} != '', if({v} = true, {{view.params.onText}}, {{view.params.offText}}), "
                               f"numberFormat({v}, {{view.params.format}})))")}),
        label("Units", "ReadUnits", position={"shrink": 0}, bind={
            "position.display": expr("{view.params.units} != '' && {view.custom.good}"), "props.text": prop("view.params.units")}),
    ], bind={"props.style.classes": expr(f"if({PRIORITY} > 0, 'Gwbkit/Chip Gwbkit/E' + toStr({PRIORITY}), if({lost}, 'Gwbkit/Chip Gwbkit/ChipLost', 'Gwbkit/Chip'))")},
        click=(
        "\tsystem.perspective.openPopup('gwbkit', self.view.params.faceplate, "
        "params={'tagPath': self.view.params.tagPath, 'name': self.view.params.name}, "
        f"title=self.view.params.name, {BESIDE})")),
        250, 34, {"tagPath": "", "name": "", "faceplate": "", "probe": "", "units": "", "format": "#,##0.0", "onText": "", "offText": ""},
        {**alarm_status(), "value": live, "good": {**expr(
            f"if({p} = '', true, isGood(tag({{view.params.tagPath}} + '/' + {p})))"), "overlayOptOut": True}})


def part_area() -> dict:
    """An area as a row, with every active alarm below it. Opens the area's page."""
    return view(flex("root", "Chip", [
        alarm_icon(position={"shrink": 0}),
        label("Name", "ChipName", position={"grow": 1}, bind={"props.text": prop("view.params.name")}),
        label("Count", "Quiet", position={"shrink": 0}, bind={"props.text": expr(f"{COUNT} + if({COUNT} = 1, ' alarm', ' alarms')"),
                                                              "position.display": expr(f"{COUNT} > 0")}),
    ], bind={"props.style.classes": expr(f"if({PRIORITY} > 0, 'Gwbkit/Chip Gwbkit/E' + toStr({PRIORITY}), 'Gwbkit/Chip')")},
        click="\tsystem.perspective.navigate(self.view.params.url)"),
        250, 34, {"tagPath": "", "name": "", "url": ""}, alarm_status())


def part_nav() -> dict:
    """A menu button. It's marked when its page is open, and shows the highest alarm on that page."""
    here = ("({page.props.path} = {view.params.url} || ({view.params.section} && "
            "left({page.props.path}, len({view.params.url}) + 1) = {view.params.url} + '/'))")
    return view(flex("root", "NavLink", [
        label("Title", "NavText", position={"grow": 1}, bind={"props.text": prop("view.params.title")}),
        alarm_icon(position={"shrink": 0}),
    ], bind={"props.style.classes": expr(f"if({here}, 'Gwbkit/NavLink Gwbkit/NavHere', 'Gwbkit/NavLink')")},
        click="\tsystem.perspective.navigate(self.view.params.url)"),
        200, 36, {"title": "", "url": "", "section": False, "tagPath": ""}, alarm_status())


def part_device() -> dict:
    ok = "({view.custom.status} = 'Connected' || {view.custom.status} = 'Running')"      # simulators say Running
    return view(flex("root", "Row", [
        label("Name", "Name", position={"grow": 1}, bind={"props.text": prop("view.params.name")}),
        label("Driver", "Quiet", bind={"props.text": prop("view.params.driver")}, position={"basis": "180px"}),
        label("Status", "Pill", position={"basis": "150px"}, bind={
            "props.text": expr("coalesce({view.custom.status}, 'Unknown')"),
            "props.style.classes": expr(f"if({ok}, 'Gwbkit/Pill Gwbkit/PillOn', 'Gwbkit/Pill Gwbkit/PillBad')")}),
    ]), 700, 38, {"tagPath": "", "name": "", "driver": ""}, {"status": tag("/Status")})


def alarm_table(name: str, colours: Dict[str, str], position: Optional[dict] = None, narrow: bool = False,
                bind: Optional[dict] = None) -> dict:
    """Ignition's own alarm table, so acknowledging and shelving work, in the same priority colours as everything else."""
    levels = ("low", "medium", "high", "critical")

    def rows(style: Any) -> dict:
        each = {n: style(f"p{k}") for k, n in enumerate(levels, 1)}
        return {"base": {"classes": "", "backgroundColor": colours["off"], "color": colours["ink"]}, "priorities": {"diagnostic": each["low"], **each}}

    widths = {"activeTime": 110, "priority": 80, "name": "", "state": ""} if narrow else \
        {"activeTime": 150, "priority": 90, "displayPath": 420, "name": 130, "state": 220}
    columns = {c: {"enabled": c in widths, "order": list(widths).index(c) if c in widths else 9, "width": widths.get(c, ""),
                   "sort": "descending" if c in ("priority", "activeTime") else "none", "strictWidth": False}
               for c in ("activeTime", "priority", "displayPath", "name", "state", "source")}
    props = {
        "dateFormat": "MM/DD HH:mm:ss", "activeSortOrder": ["priority", "activeTime"], "columns": {"active": columns}, "rowStyles": {
            "activeUnacked": rows(lambda c: {"backgroundColor": colours[c], "color": colours[c + "-ink"], "fontWeight": "600"}),
            "activeAcked": rows(lambda c: {"backgroundColor": colours["shell"], "color": colours["ink"], "borderLeft": f"8px solid {colours[c]}"}),
            "clearUnacked": rows(lambda c: {"backgroundColor": colours["shell"], "color": colours["mute"], "fontStyle": "italic",
                                            "borderLeft": f"8px solid {colours[c]}"})}}
    if narrow:
        props.update(pager={"enabled": False}, toolbar={"enableShelvedTab": False, "enableConfiguration": False, "enablePreFilters": False})
    return comp("ia.display.alarmstatustable", name, props, position=position, bind=bind)


def part_alarm_list(colours: Dict[str, str]) -> dict:
    """The alarms of one piece of equipment, for the Alarms tab of a faceplate."""
    return view(flex("root", "Fill", [alarm_table("Alarm Table", colours, {"grow": 1, "basis": "0px"}, True, {
        "props.filters.active.conditions.source": expr(
            "'*:/tag:' + substring({view.params.tagPath}, indexOf({view.params.tagPath}, ']') + 1) + '/*'")})], column=True),
        400, 320, {"tagPath": ""})


def header(pr: "Project") -> dict:
    """The strip along the top of every page: where you are, the alarm to look at first, lost devices, the user and the time."""
    b = "{view.custom.banner."
    level = f"coalesce({b}priority}}, 0)"
    counts = []
    for k, name in enumerate(PRIORITIES):
        n = f"coalesce({b}{name}}}, 0)"
        counts += [label(f"{name.title()} Icon", f"Icon P{4 - k}", str(k + 1), bind={"position.display": expr(f"{n} > 0")}),
                   label(f"{name.title()} Count", "CountText", bind={"props.text": expr(f"toStr({n})"), "position.display": expr(f"{n} > 0")})]
    custom: Dict[str, dict] = {"banner": expr("runScript('gwbkit.banner', 2000)")}
    status = []
    if pr.devices:      # on every page, so nobody trusts old numbers
        down = " + ".join(f"if(coalesce({{[System]Gateway/Devices/{d}/Status}}, '') = 'Connected' || "
                          f"coalesce({{[System]Gateway/Devices/{d}/Status}}, '') = 'Running', 0, 1)" for d in pr.devices)
        custom["down"] = {**expr(down), "overlayOptOut": True}
        n = "coalesce({view.custom.down}, 0)"
        status.append(label("Devices Down", "Lost Link", position={"shrink": 0}, click="\tsystem.perspective.navigate('/devices')", bind={
            "position.display": expr(f"{n} > 0"), "props.text": expr(f"toStr({n}) + if({n} = 1, ' device down', ' devices down')")}))
    return view(flex("root", "Header", [
        flex("Heading", "Heading", [
            label("Plant", "Quiet", pr.name),
            label("Title", "PageTitle", bind={"props.text": prop("page.props.title")})], column=True, position={"basis": "250px", "shrink": 0}),
        flex("Alarm Banner", "Banner", [
            alarm_icon(level=level, position={"shrink": 0}),
            label("Time", "Quiet", position={"shrink": 0}, bind={"props.text": prop("view.custom.banner.time"),
                                                                 "position.display": expr(f"{level} > 0")}),
            label("What", "BannerText", position={"grow": 1}, bind={"props.text": expr(
                f"if({level} > 0, {b}what}}, 'No active alarms')")}),
            flex("Alarm Counts", "Counts", counts, position={"shrink": 0})],
            position={"grow": 1, "basis": "0px"}, click="\tsystem.perspective.navigate('/alarms')",
            bind={"props.style.classes": expr(f"'Gwbkit/Banner Gwbkit/E' + toStr({level}) + if(coalesce({b}unacked}}, 0) > 0, ' Gwbkit/New', '')")}),
        *status,
        flex("Clock", "Clock", [
            label("Time", "ClockTime", bind={"props.text": expr("dateFormat(now(1000), 'HH:mm:ss')")}),
            label("Date and User", "Quiet", bind={"props.text": expr(
                "dateFormat(now(60000), 'MMM d, yyyy') + if(isNull({session.props.auth.user.userName}), '', '   ' + {session.props.auth.user.userName})")})],
            column=True, position={"shrink": 0}),
    ]), 1500, HEADER, custom=custom)


def shared_parts(colours: Dict[str, str]) -> Dict[str, dict]:
    return {"Gwbkit/Parts/Analog": part_analog(), "Gwbkit/Parts/Status": part_status(), "Gwbkit/Parts/Text": part_text(),
            "Gwbkit/Parts/Alarm List": part_alarm_list(colours)}


# Views made for each UDT ----------------------------------------------------

def full_name(m: Member) -> str:
    """The name with its folder or nested UDT in front, for places that mix levels."""
    return m.path.replace("/", " ")


def headline(members: List[Member]) -> Member:
    """The one member that says most about a piece of equipment: whether it runs, or its first key value."""
    keys = key_members(members) or members
    return next((m for m in members if "/" not in m.path and is_state(m, True)),
                next((m for m in keys if m.kind == "number"), keys[0]))


def readout(m: Member, name: str, text: str) -> dict:
    here = {"props.params.tagPath": expr(f"{{view.params.tagPath}} + '/{_q(m.path)}'")}
    if m.kind == "number":
        params = {"tagPath": "", "label": text, "units": m.units, "format": m.fmt, "scaled": m.scaled,
                  "low": m.low if m.scaled else 0, "high": m.high if m.scaled else 100,
                  "lowLimit": -BIG if m.low_limit is None else m.low_limit,
                  "highLimit": BIG if m.high_limit is None else m.high_limit}
        out = embed(name, "Gwbkit/Parts/Analog", params, here,
                    {"shrink": 0, "basis": "46px" if m.scaled else "32px"})
    elif m.kind == "bool":
        when = -1 if m.alarm_when is None else int(m.alarm_when)
        out = embed(name, "Gwbkit/Parts/Status", {"tagPath": "", "label": text, "alarmWhen": when, **on_off(m)}, here,
                    {"shrink": 0, "basis": "32px"})
    else:
        out = embed(name, "Gwbkit/Parts/Text", {"tagPath": "", "label": text}, here, {"shrink": 0, "basis": "32px"})
    if m.doc:
        out["meta"]["tooltip"] = {"enabled": True, "text": m.doc}
    return out


def on_off(m: Member) -> Dict[str, str]:
    return dict(zip(("onText", "offText"), state_words(m.name)))


def _q(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'")


def readouts(members: List[Member], full: bool = False) -> List[dict]:
    return [readout(m, text, text) for m in members for text in [full_name(m) if full else m.name]]


TABS = ("Home", "Alarms", "Trend")


def faceplate(type_name: str, groups: List[Tuple[str, List[Member]]], trend: str = "") -> dict:
    """The popup for one piece of equipment, with a tab for its values, its alarms and its trend."""
    blocks = []
    height = 130
    for title, members in groups:
        kids = ([label("Heading", "Section", title)] if title else []) + readouts(members)
        blocks.append(flex(title or "Values", "Group", kids, column=True, position={"shrink": 0}))
        height += 24 + sum(52 if m.scaled else 34 for m in members) + (24 if title else 0)
    head = flex("Head", "FaceHead", [
        alarm_icon(position={"shrink": 0}),
        flex("Heading", "Stack", [
            label("Name", "FaceTitle", bind={"props.text": prop("view.params.name")}),
            label("Type", "Quiet", type_name)], column=True, position={"grow": 1}),
        label("Alarm Count", "Quiet", bind={"props.text": expr(f"if({COUNT} = 0, 'No active alarms', toStr({COUNT}) + if({COUNT} = 1, ' active alarm', ' active alarms'))")}),
    ], position={"shrink": 0})
    tab = "{view.custom.tab}"
    shown = [t for t in TABS if t != "Trend" or trend]
    tabs = flex("Tabs", "Tabs", [label(f"{t} Tab", "Tab Centred", t, position={"grow": 1, "basis": "0px"}, click=f"\tself.view.custom.tab = '{t}'", bind={
        "props.style.classes": expr(f"if({tab} = '{t}', 'Gwbkit/Tab Gwbkit/TabHere Gwbkit/Centred', 'Gwbkit/Tab Gwbkit/Centred')")})
        for t in shown], position={"shrink": 0})
    panes = [flex("Home", "Stack", blocks, column=True, position={"grow": 1, "shrink": 0}, bind={"position.display": expr(f"{tab} = 'Home'")})]
    for t, path in (("Alarms", "Gwbkit/Parts/Alarm List"), ("Trend", trend)):
        if path:        # only loaded once its tab is opened
            panes.append(comp("ia.display.view", t, {"path": "", "params": {"tagPath": ""}}, position={"grow": 1, "basis": "340px"}, bind={
                "position.display": expr(f"{tab} = '{t}'"), "props.path": expr(f"if({tab} = '{t}', '{_q(path)}', '')"),
                "props.params.tagPath": prop("view.params.tagPath")}))
    v = view(flex("root", "Face", [head, tabs] + panes, column=True), 420, max(480, min(height, 720)), {"tagPath": "", "name": ""}, alarm_status())
    v["custom"]["tab"] = "Home"
    return v


def tile(type_name: str, members: List[Member], face: str) -> dict:
    keys = key_members(members) or members[:3]
    height = 58 + sum(52 if m.scaled else 34 for m in keys)
    return view(flex("root", "Tile", [
        flex("Head", "TileHead", [
            alarm_icon(position={"shrink": 0}),
            label("Name", "TileTitle", position={"grow": 1}, bind={"props.text": prop("view.params.name")}),
        ], position={"shrink": 0})] + readouts(keys, full=True), column=True,
        bind={"props.style.classes": expr(f"'Gwbkit/Tile Gwbkit/E' + toStr({PRIORITY})")},
        click=open_popup(face)), 290, height,
        {"tagPath": "", "name": ""}, alarm_status())


def compare_row(members: List[Member], face: str) -> dict:
    cells = [label("Name", "Name", position={"basis": "180px", "shrink": 0},
                   bind={"props.text": prop("view.params.name")})]
    custom = {}
    for i, m in enumerate(members, 1):
        custom[f"v{i}"] = tag("/" + m.path)
        v = f"{{view.custom.v{i}}}"
        if m.kind == "number":
            text = f"numberFormat({v}, '{_q(m.fmt)}')"
            tests = [(f"{v} > {m.high_limit}", "H")] * (m.high_limit is not None) + [(f"{v} < {m.low_limit}", "L")] * (m.low_limit is not None)
        else:
            text = "if({}, '{}', '{}')".format(v, *state_words(m.name))
            tests = [] if m.alarm_when is None else [(v if m.alarm_when else f"!{v}", "!")]
        bind = {"props.text": expr(text)}
        if tests:
            bad = f"if(isNull({v}), false, {' || '.join(t for t, _ in tests)})"
            marks = "".join(f"if({t}, '{mark}  ', " for t, mark in tests) + "''" + ")" * len(tests)
            bind["props.text"] = expr(f"if(isNull({v}), '', {marks}) + {text}")
            bind["props.style.classes"] = expr(f"if({bad}, 'Gwbkit/Cell Gwbkit/CellBad', 'Gwbkit/Cell')")
        cells.append(label(full_name(m), "Cell", position={"basis": "120px", "shrink": 0}, bind=bind))
    return view(flex("root", "Row", cells, click=open_popup(face)), 200 + 120 * len(members), 36,
                {"tagPath": "", "name": ""}, custom)


PENS = {False: ("#24536f", "#9a5b00", "#4d7a3a", "#7a4a86", "#1f7f7a", "#8a4436", "#5c6470", "#6b6a1f"),
        True: ("#8fc1e3", "#e8b45c", "#9ccc84", "#cfa2dc", "#74cfc8", "#e59a8a", "#b8c0c8", "#d2d07a")}


def chart(name: str, pens: List[Tuple[str, str, str]], position: dict, colours: Dict[str, str], dark: bool) -> dict:
    """A Power Chart. pens are (name, tag path, units)."""
    units = list(dict.fromkeys(u or "value" for _, _, u in pens))
    ink = colours["mute"]
    return comp("ia.chart.powerchart", name, {
        "config": {"mode": "realtime", "unitOfTime": 8, "measureOfTime": "hours", "refreshRate": 5000},
        "axes": [{"name": u, "position": "left", "color": ink, "label": {"text": u, "font": {"color": ink}},
                  "tick": {"color": ink, "label": {"font": {"color": ink}}}} for u in units],
        "plots": [{"relativeWeight": 1, "color": colours["shell"]}],
        "pens": [{"name": n, "axis": u or "value", "plot": 0, "data": {"source": t, "aggregateMode": "default"},
                  "display": {"type": "line", "interpolation": "curveLinear", "styles": {"normal": {
                      "stroke": {"color": PENS[dark][k % 8], "width": 2, "opacity": 1}}}}}
                 for k, (n, t, u) in enumerate(pens)],
    }, position=position)


def mini_chart(name: str, pens: List[Tuple[str, str, str, Optional[float], Optional[float]]], position: dict,
               colours: Dict[str, str], dark: bool, hours: float = 1) -> dict:
    """A small chart for drawings. pens are (name, tag path, units, low, high).

    A Power Chart needs most of a page for its toolbar and table, so drawings use a
    Time Series Chart fed by a tag history binding.
    """
    ink = colours["mute"]
    units = list(dict.fromkeys(u or "value" for _, _, u, _, _ in pens))[:2]
    axes, trends = [], []
    for k, u in enumerate(units):
        mine = [(i, p) for i, p in enumerate(pens) if (p[2] or "value") == u]
        ranges = [(p[3], p[4]) for _, p in mine if p[3] is not None and p[4] is not None]
        axes.append({"name": u, "alignment": "right" if k else "left", "width": 42,
                     "min": min(r[0] for r in ranges) if ranges else "", "max": max(r[1] for r in ranges) if ranges else "",
                     "grid": {"visible": not k, "color": ink, "opacity": 0.25}, "label": {
                         "visible": False, "text": u},
                     "tick": {"color": ink, "count": 3, "label": {"font": {"color": ink, "size": 11}, "format": "Auto"}}})
        trends.append({"type": "line", "axis": u, "series": "history", "interpolation": "curveLinear", "breakLine": True,
                       "columns": [{"key": p[0], "color": PENS[dark][i % 8]} for i, p in mine]})
    history = {"type": "tag-history", "config": {
        "tags": [{"path": p[1], "alias": p[0]} for p in pens if (p[2] or "value") in units],
        "dateRange": {"startDate": f"dateArithmetic(now(30000), -{round(hours * 60)}, 'minute')", "endDate": "now(30000)"},
        "aggregate": "MinMax", "returnFormat": "Wide", "returnSize": {"type": "FIXED", "numRows": "200"},
        "valueFormat": "DATASET", "avoidScanClassValidation": True, "enableValueCache": True,
        "ignoreBadQuality": True, "preventInterpolation": True}}
    return comp("ia.chart.timeseries", name, {
        "series": [{"name": "history", "data": []}], "title": {"visible": False, "text": ""},
        "legend": {"visible": True}, "plots": [{"relativeWeight": 1, "axes": axes, "trends": trends, "markers": []}],
        "timeAxis": {"visible": True, "tick": {"color": ink, "count": 4, "label": {"font": {"color": ink, "size": 11}}}},
        "style": cls("Chart")}, position=position, bind={"props.series[0].data": history})


def trend_view(members: List[Member], colours: Dict[str, str], dark: bool) -> dict:
    """The trend of one piece of equipment. The pens follow the tagPath it's opened with."""
    c = chart("Chart", [(full_name(m), "", m.units) for m in members], {"grow": 1, "basis": "0px"}, colours, dark)
    c["props"]["config"].update(unitOfTime=1, visibility={k: False for k in (       # there's no room for these in a popup
        "showPenControlDisplay", "showTagBrowserButton", "showAnnotationButton", "showRangeBrushButton", "showSettingsButton")})
    c["props"].update(legend={"visible": True}, timeAxis={"tickCount": 5})
    c["propConfig"] = {f"props.pens[{k}].data.source": {"binding": expr(f"{{view.params.tagPath}} + '/{_q(m.path)}'")}
                       for k, m in enumerate(members)}
    return view(flex("root", "Fill", [c], column=True), 420, 340, {"tagPath": ""})


# The project ----------------------------------------------------------------

@dataclass
class Project:
    name: str
    views: Dict[str, dict] = field(default_factory=dict)
    pages: Dict[str, dict] = field(default_factory=dict)
    nav: List[Tuple[str, str, str]] = field(default_factory=list)   # heading, title, url
    items: List[Item] = field(default_factory=list)
    members: Dict[str, List[Member]] = field(default_factory=dict)  # "provider/type" to members
    notes: List[str] = field(default_factory=list)
    css: str = ""
    dark: bool = False
    devices: List[str] = field(default_factory=list)
    colours: Dict[str, str] = field(default_factory=dict)
    kinds: Dict[Tuple[str, str], str] = field(default_factory=dict)  # (provider, type) to view name
    drawn: Dict[str, Member] = field(default_factory=dict)          # tags used on drawings, for the preview
    watch: Dict[str, str] = field(default_factory=dict)             # page address to the tags its menu button watches
    ids: Dict[str, Dict[str, str]] = field(default_factory=dict)    # view to component name to screen item id

    def add_screen(self, url: str, title: str, path: str, v: dict, watch: Optional[List[str]] = None) -> None:
        self.views[path] = v
        self.watch[url] = "|".join(watch or [])
        self.pages[url] = {"title": title, "viewPath": path}
        at = 1 + sum(h == "Process" for h, _, _ in self.nav) if self.nav else 0
        self.nav.insert(at, ("Process", title, url))

    def views_for(self, provider: Provider, type_path: str, several: bool = False) -> str:
        """Make the faceplate and tile for a UDT the first time they're needed. Returns their shared name."""
        key = (provider.name, type_path)
        if key not in self.kinds:
            groups = sections(provider, type_path)
            flat = [m for _, ms in groups for m in ms]
            self.members["/".join(key)] = flat
            base = "/".join(safe(s) for s in type_path.split("/"))
            name = (f"{safe(key[0])}/" if several else "") + base if flat else ""
            self.kinds[key] = name
            if name:
                self.views.update(shared_parts(self.colours))
                pens = [m for m in flat if m.kind == "number" and m.history][:6]
                trend = f"Gwbkit/Trends/{name}" if pens else ""
                if trend:
                    self.views[trend] = trend_view(pens, self.colours, self.dark)
                self.views[f"Gwbkit/Faceplates/{name}"] = faceplate(type_path, groups, trend)
                self.views[f"Gwbkit/Tiles/{name}"] = tile(type_path, flat, f"Gwbkit/Faceplates/{name}")
        return self.kinds[key]

    def face_of(self, i: Item) -> str:
        name = self.views_for(i.provider, i.type_path)
        return f"Gwbkit/Faceplates/{name}" if name else ""

    def tile_of(self, i: Item) -> str:
        name = self.views_for(i.provider, i.type_path)
        return f"Gwbkit/Tiles/{name}" if name else ""

    def page(self, url: str, title: str, path: str, body: List[dict], heading: str = "",
             short: str = "") -> None:
        self.views[path] = view(flex("root", "Page", body, column=True), 1200, 800)
        self.pages[url] = {"title": title, "viewPath": path}
        self.nav.append((heading, short or title, url))


@dataclass
class Area:
    """A folder of the tag tree that has equipment somewhere below it."""
    provider: str
    path: str
    own: List[Item] = field(default_factory=list)
    kids: Dict[str, "Area"] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return self.path.rsplit("/", 1)[-1] or "Other equipment"

    @property
    def full(self) -> str:
        return f"[{self.provider}]{self.path}"

    def everything(self) -> List[Item]:
        return self.own + [i for k in self.kids.values() for i in k.everything()]


def areas_of(items: List[Item]) -> List[Area]:
    """The top areas, going down past folders that hold everything. Each keeps its own sub areas."""
    roots: Dict[str, Area] = {}
    for i in items:
        node = roots.setdefault(i.provider.name, Area(i.provider.name, ""))
        for name in i.path.split("/")[:-1]:
            node = node.kids.setdefault(name, Area(node.provider, join(node.path, name)))
        node.own.append(i)
    out = []
    for node in roots.values():
        while not node.own and len(node.kids) == 1 and next(iter(node.kids.values())).kids:
            node = next(iter(node.kids.values()))
        out += list(node.kids.values()) + ([Area(node.provider, node.path, node.own)] if node.own else [])
    return out


def theme_colours(theme: str) -> Dict[str, str]:
    """The theme's colours by role, for drawings, which can't use CSS variables everywhere."""
    found = dict(re.findall(r"--gk-([\w-]+):\s*(#[0-9a-fA-F]+)", (ASSETS / f"{theme}.css").read_text(encoding="utf-8")))
    return {"bg": found["bg"], "shell": found["panel"], "inset": found["inset"], "line": found["edge"], "mute": found["mute"], "ink": found["ink"],
            "on": found["on"], "off": found["off"], "level": found["level"], "pipe": found["pipe"], "flow": found["flow"],
            **{k + e: found[k + e] for k in ("p1", "p2", "p3", "p4") for e in ("", "-ink")}}


def empty(name: str = "gwbkit-hmi", theme: str = "light") -> Project:
    """A project with no pages yet."""
    pr = Project(name, dark=theme == "dark", colours=theme_colours(theme))
    pr.css = (ASSETS / "hmi.css").read_text(encoding="utf-8").replace("/*THEME*/", (ASSETS / f"{theme}.css").read_text(encoding="utf-8"))
    return pr


def build(backup: Backup, name: str = "gwbkit-hmi", theme: str = "light", only: Optional[List[str]] = None) -> Project:
    items, orphans = instances(backup)
    if only:
        items = [i for i in items if i.type_path in only]
    if not items:
        raise LoadError("no UDT instances to build pages for")
    pr = empty(name, theme)
    if orphans:
        pr.notes.append(f"{len(orphans)} instances were skipped because their UDT definition is missing")

    pr.views.update(shared_parts(pr.colours))
    pr.views["Gwbkit/Parts/Chip"] = part_chip()
    several = len({i.provider.name for i in items}) > 1
    shown: List[Item] = []
    for i in items:
        fresh = (i.provider.name, i.type_path) not in pr.kinds
        if pr.views_for(i.provider, i.type_path, several):
            shown.append(i)
        elif fresh:
            pr.notes.append(f"{i.type_path} has no simple members to show, so it has no pages")
    types = dict(pr.kinds)
    if not shown:
        raise LoadError("none of the UDTs have members that can be shown")
    pr.items = shown

    def row(i: Item) -> dict:
        return {"tagPath": i.full, "name": i.name}

    def view_of(i: Item) -> str:
        return types[(i.provider.name, i.type_path)]

    pr.views["Gwbkit/Parts/Area"] = part_area()

    def chip(i: Item) -> dict:
        members = pr.members[f"{i.provider.name}/{i.type_path}"]
        watch = headline(members)
        words = on_off(watch) if watch.kind == "bool" else {"onText": "", "offText": ""}
        return {**row(i), "faceplate": f"Gwbkit/Faceplates/{view_of(i)}", "probe": watch.path, **words,
                "units": watch.units, "format": watch.fmt}

    def tiles(group: List[Item]) -> List[dict]:
        if len(group) > MAX_TILES:      # a tile each would be too slow and too long to scan
            return [repeater("Equipment", "Gwbkit/Parts/Chip", [chip(i) for i in group], style="Chips")]
        by_type: Dict[str, List[Item]] = defaultdict(list)
        for i in group:
            by_type[view_of(i)].append(i)
        blocks = []
        for t, members in by_type.items():
            blocks.append(flex(t, "Block", [
                label("Heading", "Section", t, position={"shrink": 0}),
                repeater("Tiles", f"Gwbkit/Tiles/{t}", [row(i) for i in members])], column=True, position={"shrink": 0}))
        return blocks

    used = set()

    def unique(text: str, gap: str) -> str:
        """Two names can come out the same once awkward characters are gone, even apart from capitals."""
        out, n = text, 2
        while out.lower() in used:
            out, n = f"{text}{gap}{n}", n + 1
        used.add(out.lower())
        return out

    def card(area: Area, url: str, heads: List[Tuple[Area, str]]) -> dict:
        group = area.everything()
        if len(group) <= MAX_CHIPS or not heads:
            body = [repeater("Equipment", "Gwbkit/Parts/Chip", [chip(i) for i in group[:MAX_CHIPS]], style="Chips")]
            if len(group) > MAX_CHIPS:
                body.append(label("More", "Quiet", f"and {len(group) - MAX_CHIPS} more on the area page"))
        else:
            body = [repeater("Areas", "Gwbkit/Parts/Area", [{"tagPath": a.full, "name": a.title, "url": u} for a, u in heads], style="Chips")]
        return flex(area.title, "Card", [
            flex("Head", "TileHead Link", [
                label("Name", "CardTitle", area.title, position={"grow": 1}),
                label("Open", "Quiet", f"{len(group)} item{'s' if len(group) != 1 else ''}  \u203a")],
                click=f"\tsystem.perspective.navigate('{url}')", position={"shrink": 0})] + body,
            column=True, position={"basis": "460px", "grow": 1})

    def area_page(area: Area, above: str, before: str, up: Optional[Tuple[str, str]]) -> Tuple[str, List[Tuple[Area, str]]]:
        """Make the page for an area, and for its sub areas if it's too big for one page."""
        group = area.everything()
        while not area.own and len(area.kids) == 1:     # a folder with only one folder in it isn't worth a page
            area = Area(area.provider, area.path, *(lambda k: (k.own, k.kids))(next(iter(area.kids.values()))))
        url = unique(f"{above}/{slug((area.provider + ' ' if several and up is None else '') + area.title)}", "-")
        # Side by side, because a view's folder can't hold other views.
        path = unique(f"Gwbkit/Pages/Areas/{before}{safe(area.title)}", " ")
        back = [label("Up", "Up", f"\u2039 {up[0]}", position={"shrink": 0},
                      click=f"\tsystem.perspective.navigate('{up[1]}')")] if up else []
        at = len(pr.nav)
        if len(group) <= MAX_TILES or not area.kids:
            pr.page(url, area.title, path, back + tiles(group), AREAS)
            heads: List[Tuple[Area, str]] = []
        else:
            made = [(k, *area_page(k, url, path.rsplit("/", 1)[-1] + " - ", (area.title, url))) for k in area.kids.values()]
            heads = [(k, u) for k, u, _ in made]
            cards = flex("Areas", "Cards", [card(k, u, h) for k, u, h in made], wrap=True, position={"shrink": 0})
            pr.page(url, area.title, path, back + [cards] + tiles(area.own), AREAS)
        pr.watch[url] = area.full
        entry = pr.nav[-1]
        del pr.nav[at:]
        if up is None:
            pr.nav.append(entry)
        return url, heads

    # Overview: one card per area
    pr.nav.append(("", "Overview", "/"))
    cards = []
    for area in areas_of(shown):
        url, heads = area_page(area, "/area", "", None)
        cards.append(card(area, url, heads))
    home = "Gwbkit/Pages/Overview"
    pr.views[home] = view(flex("root", "Page", [
        flex("Areas", "Cards", cards, wrap=True, position={"shrink": 0})], column=True), 1200, 800)
    pr.pages["/"] = {"title": "Overview", "viewPath": home}

    count = Counter(i.name for i in shown)

    def long_name(i: Item) -> str:
        """Names repeat across areas, so say which one."""
        return i.name if count[i.name] == 1 else " / ".join(i.path.split("/")[-2:])

    # Compare: every instance of a UDT side by side
    for key, vp in types.items():
        if not vp:
            continue
        group = [i for i in shown if (i.provider.name, i.type_path) == key]
        members = [m for m in pr.members["/".join(key)] if m.kind != "text"]
        if len(group) < 2 or not members:
            continue
        cols = (key_members(members) + [m for m in members if m not in key_members(members)])[:8]
        cols = [m for m in members if m in cols]
        pr.views[f"Gwbkit/Rows/{vp}"] = compare_row(cols, f"Gwbkit/Faceplates/{vp}")
        head = flex("Header", "Row RowHead", [label("Name", "Name", "Name", position={"basis": "180px", "shrink": 0})] + [
            label(full_name(m), "Cell", full_name(m) + (f" ({m.units})" if m.units else ""),
                  position={"basis": "120px", "shrink": 0}) for m in cols], position={"shrink": 0})
        pr.page(f"/compare/{slug(vp)}", f"Compare {vp}", f"Gwbkit/Pages/Compare/{vp}", [
            *([label("More", "Quiet", f"The first {MAX_ROWS} of {len(group)}. Open an area to see the rest.", position={"shrink": 0})]
              if len(group) > MAX_ROWS else []),
            flex("Table", "Table", [head, repeater("Rows", f"Gwbkit/Rows/{vp}", [
                {"tagPath": i.full, "name": long_name(i)} for i in group[:MAX_ROWS]], column=True, style="Rows")],
                 column=True, position={"shrink": 0})], "Compare", vp)

    # Alarms, trends and devices
    pr.page("/alarms", "Alarms", "Gwbkit/Pages/Alarms", [
        alarm_table("Alarm Table", pr.colours, {"grow": 1, "basis": "0px"})], "Plant")
    pens = [(i, m) for i in shown for m in pr.members[f"{i.provider.name}/{i.type_path}"] if m.history and m.kind == "number"]
    if pens:
        if len(pens) > MAX_PENS:
            pr.notes.append(f"The Trends page starts with {MAX_PENS} of {len(pens)} tags that have history. The rest are in its tag browser")
        pr.page("/trends", "Trends", "Gwbkit/Pages/Trends", [chart(
            "Chart", [(f"{long_name(i)} {m.name}", f"{i.full}/{m.path}", m.units) for i, m in pens[:MAX_PENS]],
            {"grow": 1, "basis": "0px"}, pr.colours, pr.dark)], "Plant")
    devices = [d for d in backup.devices.values() if d.enabled]
    if devices:
        pr.devices = [d.name for d in devices if not re.search(r"[{}]", d.name)][:200]
        pr.views["Gwbkit/Parts/Device"] = part_device()
        pr.page("/devices", "Devices", "Gwbkit/Pages/Devices", [flex("Table", "Table", [
            repeater("Rows", "Gwbkit/Parts/Device", [
                {"tagPath": f"[System]Gateway/Devices/{d.name}", "name": d.name, "driver": d.driver}
                for d in sorted(devices, key=lambda d: d.name)], column=True, style="Rows")],
            column=True, position={"shrink": 0})], "Plant")

    return pr


def finish(pr: Project) -> Project:
    """Make the header and the menu, once every page is known."""
    pr.views["Gwbkit/Parts/Nav Button"] = part_nav()
    groups: Dict[str, List[dict]] = {}
    for heading, title, url in sorted(pr.nav, key=lambda n: n[0] not in ("", "Plant")):     # what every page needs comes first
        heading = "" if heading == "Plant" else heading
        groups.setdefault(heading, []).append(embed(f"{title} Button", "Gwbkit/Parts/Nav Button", {
            "title": title, "url": url, "section": heading == AREAS, "tagPath": pr.watch.get(url, "")},
            position={"basis": "34px", "shrink": 0}))
    blocks = [flex(heading or "Plant", "NavGroup", ([label("Heading", "NavHead", heading, position={"shrink": 0})] if heading else []) + buttons,
                   column=True, position={"shrink": 0}) for heading, buttons in groups.items()]
    pr.views["Gwbkit/Menu"] = view(flex("root", "Nav", blocks, column=True), 210, 800)
    pr.views["Gwbkit/Header"] = header(pr)
    return pr


def files(pr: Project) -> Dict[str, str]:
    """Every file of the project, by path inside the export."""
    finish(pr)

    def resource(name: str) -> str:
        return json.dumps({"scope": "G", "version": 1, "restricted": False, "overridable": True,
                           "files": [name], "attributes": {}}, indent=2)

    def dock(path: str, name: str, size: int, **more: Any) -> dict:
        return {"viewPath": path, "id": name, "size": size, "show": "auto", "content": "auto", "anchor": "fixed", "autoBreakpoint": 900,
                "handle": "autoHide", "iconUrl": "", "modal": False, "resizable": False, "viewParams": {}, **more}

    out = {"project.json": json.dumps({"title": pr.name, "description": "Generated by gwbkit", "enabled": True,
                                       "inheritable": False, "parent": ""}, indent=2)}
    parts = {
        f"{P}/page-config": ("config.json", json.dumps({"pages": pr.pages, "sharedDocks": {
            "cornerPriority": "top-bottom", "top": [dock("Gwbkit/Header", "gwbkit-header", HEADER, show="visible", handle="hide")],
            "left": [dock("Gwbkit/Menu", "gwbkit-menu", 210)]}}, indent=2, ensure_ascii=False)),
        f"{P}/stylesheet": ("stylesheet.css", pr.css),
    }
    # The session theme covers what Perspective draws itself: popup frames, charts and the alarm table.
    parts[f"{P}/session-props"] = ("props.json", json.dumps({"custom": {}, "propConfig": {}, "props": {
        "theme": "dark" if pr.dark else "light"}}, indent=2))
    out["ignition/script-python/gwbkit/code.py"] = ALARM_SCRIPT
    out["ignition/script-python/gwbkit/resource.json"] = json.dumps({
        "scope": "A", "version": 1, "restricted": False, "overridable": True, "files": ["code.py"],
        "attributes": {"hintScope": 2}}, indent=2)
    for path, v in pr.views.items():
        parts[f"{P}/views/{path}"] = ("view.json", json.dumps(v, indent=2, ensure_ascii=False))
    for folder, (file, body) in parts.items():
        out[f"{folder}/{file}"] = body
        out[f"{folder}/resource.json"] = resource(file)
    return out


def write(pr: Project, out: str) -> str:
    target = Path(out)
    if target.suffix.lower() == ".zip":
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for name, body in files(pr).items():
                z.writestr(name, body)
    else:
        for name, body in files(pr).items():
            f = target / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(body, encoding="utf-8")
    return str(target)


def preview(pr: Project) -> str:
    """One HTML file that draws the generated views with made up values. No gateway needed."""
    finish(pr)
    used = dict(pr.drawn)
    for i in pr.items:
        used.update({f"{i.full}/{m.path}": m for m in pr.members[f"{i.provider.name}/{i.type_path}"]})
    tags = {path: {"k": m.kind, "lo": m.low if m.scaled else None, "hi": m.high if m.scaled else None,
                   "ll": m.low_limit, "hl": m.high_limit, "aw": m.alarm_when, "pri": m.priority, "int": m.data_type.startswith("Int")}
            for path, m in used.items()}
    data = {"name": pr.name, "views": pr.views, "pages": pr.pages, "tags": tags, "ids": pr.ids}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = (ASSETS / "preview.html").read_text(encoding="utf-8")
    return html.replace("/*CSS*/", pr.css).replace("/*DATA*/null", payload)
