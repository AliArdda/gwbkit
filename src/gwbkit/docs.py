"""Write gateway documentation: one HTML file, a register map and a tag list."""

from __future__ import annotations

import csv
from collections import defaultdict
from html import escape
from pathlib import Path
from typing import Any, Dict, List

from .checks import DEVICE_REF, Finding
from .loader import Backup
from .modbus import AREAS, parse
from .model import instances, sections
from .sim import DEFAULT_UNIT, plan
from .udt import expand, params_of

CSS = """
:root{--bg:#fff;--ink:#20272c;--mute:#5b666e;--line:#d8dde0;--head:#eef1f2;--bad:#b3261e;--link:#2f5570}
@media(prefers-color-scheme:dark){:root{--bg:#1c2023;--ink:#dce1e4;--mute:#9aa5ac;--line:#394147;--head:#262c30;--bad:#ff7a6e;--link:#9cc3de}}
@media print{nav,input{display:none!important}details{break-inside:avoid}}
*{box-sizing:border-box}body{margin:0 auto;max-width:1100px;padding:28px 20px 60px;font:15px/1.5 "Segoe UI",system-ui,sans-serif;background:var(--bg);color:var(--ink)}
h1{font-size:26px;margin:0 0 4px}h2{font-size:20px;margin:38px 0 10px}p{margin:4px 0 12px;color:var(--mute)}
nav{display:flex;flex-wrap:wrap;gap:6px 18px;margin:16px 0}a{color:var(--link)}
input{width:100%;font:inherit;padding:9px 12px;border:1px solid var(--line);border-radius:4px;background:var(--bg);color:var(--ink)}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:4px;margin:8px 0 14px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}th{background:var(--head);font-weight:600;white-space:nowrap}
td.n{font-variant-numeric:tabular-nums;white-space:nowrap}code{font-size:13px;overflow-wrap:anywhere}
summary{cursor:pointer;font-weight:600;padding:6px 0}.error{color:var(--bad);font-weight:600}
"""
JS = """
const q=document.querySelector('input');q.oninput=()=>{const s=q.value.toLowerCase();
document.querySelectorAll('tbody tr').forEach(r=>r.hidden=!!s&&!r.textContent.toLowerCase().includes(s));
document.querySelectorAll('details').forEach(d=>{const n=d.querySelectorAll('tbody tr:not([hidden])').length;d.hidden=!!s&&!n;if(s&&n)d.open=true})}
"""


def _cell(value: Any) -> str:
    # A leading = + - or @ would run as a formula when the file is opened in Excel.
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") and not _is_number(text) else text


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _table(head: List[str], rows: List[List[Any]]) -> str:
    body = "".join("<tr>" + "".join(
        f'<td class="n">{escape(str(c))}</td>' if isinstance(c, (int, float)) else f"<td>{escape('' if c is None else str(c))}</td>"
        for c in r) + "</tr>" for r in rows)
    return f'<div class="wrap"><table><thead><tr>{"".join(f"<th>{escape(h)}</th>" for h in head)}</tr></thead><tbody>{body}</tbody></table></div>'


def _g(v: Any) -> str:
    return "" if v is None else f"{v:g}"


def register_rows(backup: Backup) -> List[List[Any]]:
    rows = []
    for d in plan(backup)[0]:
        for p in d.points:
            a, m = p.address, p.member
            rows.append([d.name, DEFAULT_UNIT if a.unit is None else a.unit, AREAS[a.area], a.number,
                         a.number + a.count - 1, d.wire(a.number), "" if a.bit is None else a.bit,
                         m.data_type if m else "", m.units if m else "", p.path])
    return sorted(rows, key=lambda r: (r[0], r[1], r[2], r[3], str(r[6])))


def write(backup: Backup, findings: List[Finding], out: str, title: str) -> List[str]:
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    found, orphans = instances(backup)

    tag_rows = []
    counts: Dict[Any, int] = defaultdict(int)
    for i in found:
        counts[(i.provider.name, i.type_path)] += 1
        members = {m.path: m for _, g in sections(i.provider, i.type_path) for m in g}
        for t in expand(i.provider, i.full, i.node):
            m = members.get(t.path[len(i.full) + 1:])
            dev = DEVICE_REF.match(t.item)
            tag_rows.append([t.path, i.type_path, dev.group(1) if dev else "", t.item[dev.end():] if dev else t.item,
                             m.data_type if m else "", m.units if m else "", m.low if m and m.scaled else None,
                             m.high if m and m.scaled else None, m.low_limit if m else None, m.high_limit if m else None,
                             m.doc if m else ""])
    registers = register_rows(backup)
    for name, head, rows in (
        ("tags.csv", ["Tag", "UDT", "Device", "Address", "Type", "Units", "Low", "High", "Low alarm", "High alarm", "Description"], tag_rows),
        ("registers.csv", ["Device", "Unit ID", "Area", "First", "Last", "On the wire", "Bit", "Type", "Units", "Tag"], registers),
    ):
        with open(folder / name, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(head)
            w.writerows([[_cell(c) for c in r] for r in rows])

    parts = [f"<h1>{escape(title)}</h1><p>{len(backup.devices)} devices, {len(counts)} UDTs in use, "
             f"{len(found)} instances, {len(tag_rows)} OPC tags</p>",
             '<input type="search" placeholder="Filter every table" aria-label="Filter every table">',
             '<nav><a href="#devices">Devices</a><a href="#udts">UDTs</a><a href="#instances">Instances</a>'
             '<a href="#registers">Register map</a><a href="#findings">Findings</a></nav>', '<h2 id="devices">Devices</h2>']
    if backup.devices:
        parts.append(_table(["Name", "Driver", "Address", "Port", "Enabled"], [
            [d.name, d.driver, d.host or "", d.port if d.port is not None else "", "Yes" if d.enabled else "No"]
            for d in sorted(backup.devices.values(), key=lambda d: d.name)]))
    else:
        parts.append("<p>This file has no device list.</p>")
    parts.append('<h2 id="udts">UDTs</h2>')
    for p in backup.providers.values():
        for path, node in sorted(p.types.items()):
            rows = [[m.path, m.data_type, m.units, f"{_g(m.low)} to {_g(m.high)}" if m.scaled else "",
                     _g(m.low_limit), _g(m.high_limit), m.doc] for _, g in sections(p, path) for m in g]
            params = ", ".join(params_of(node)) or "none"
            doc = node.get("documentation")
            parts.append(f"<details><summary>{escape(path)} ({counts.get((p.name, path), 0)} instances)</summary>"
                         + (f"<p>{escape(doc)}</p>" if isinstance(doc, str) and doc else "")
                         + f"<p>Parameters: {escape(params)}</p>"
                         + _table(["Member", "Type", "Units", "Range", "Low alarm", "High alarm", "Description"], rows) + "</details>")
    parts.append('<h2 id="instances">Instances</h2>')
    parts.append(_table(["Path", "UDT", "Parameters"], [
        [i.full, i.type_path, ", ".join(f"{k} = {v}" for k, v in params_of(i.node).items())] for i in found]
        + [[o, "definition missing", ""] for o in orphans]))
    parts.append('<h2 id="registers">Register map</h2><p>Modbus addresses the tags use, in order. '
                 '"On the wire" is the number a protocol analyzer shows.</p>')
    by_device: Dict[str, List[List[Any]]] = defaultdict(list)
    for r in registers:
        by_device[r[0]].append(r[1:])
    for name, rows in by_device.items():
        parts.append(f"<details><summary>{escape(name)} ({len(rows)})</summary>" + _table(
            ["Unit ID", "Area", "First", "Last", "On the wire", "Bit", "Type", "Units", "Tag"], rows) + "</details>")
    parts.append('<h2 id="findings">Findings</h2>')
    parts.append(_table(["Level", "Rule", "Where", "What", "Fix"], [[f.level, f.rule, f.where, f.message, f.fix] for f in findings])
                 if findings else "<p>The checks found nothing.</p>")
    (folder / "index.html").write_text(
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{CSS}</style></head><body>{''.join(parts)}<script>{JS}</script></body></html>",
        encoding="utf-8")
    return ["index.html", "tags.csv", "registers.csv"]
