"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

from . import __version__
from .checks import LEVELS, Finding, run
from .loader import Backup, LoadError, load


BASE = 'for a tag export or an L5X: where its tags go in Ignition, like "[default]Plant 1" (default: [default])'


def _summary(backup: Backup, findings: List[Finding]) -> dict:
    counts = Counter(f.level for f in findings)
    return {
        "devices": len(backup.devices),
        "udt_definitions": sum(len(p.types) for p in backup.providers.values()),
        "tag_providers": len(backup.providers),
        "findings": {level: counts[level] for level in ("error", "warning", "info")},
    }


def _report(backup: Backup, shown: List[Finding], summary: dict) -> str:
    lines = [f"{backup.source}: {summary['devices']} devices, {summary['udt_definitions']} UDT definitions, "
             f"{summary['tag_providers']} tag providers", ""]
    for f in shown:
        lines += [f"{f.level.upper():8}{f.rule}  {f.where}", f"        {f.message}", f"        Fix: {f.fix}", ""]
    lines += [f"Note: {n}" for n in backup.notes]
    c = summary["findings"]
    lines.append(f"{c['error']} errors, {c['warning']} warnings, {c['info']} info")
    return "\n".join(lines)


def _check(args) -> int:
    backup = load(args.path, args.mode, args.base)
    findings = run(backup)
    shown = [f for f in findings if LEVELS[f.level] >= LEVELS[args.min_level]]
    summary = _summary(backup, findings)
    if args.format == "json":
        print(json.dumps({"source": backup.source, "summary": summary, "notes": backup.notes,
                          "findings": [f.as_dict() for f in shown]}, indent=2))
    else:
        print(_report(backup, shown, summary))
    if args.fail_on == "never":
        return 0
    return int(any(LEVELS[f.level] >= LEVELS[args.fail_on] for f in findings))


def _pages(args) -> int:
    from . import pages
    project = pages.build(load(args.path, args.mode, args.base), args.name, args.theme, args.type)
    out = pages.write(project, args.out) if args.out else ""
    if args.preview:
        Path(args.preview).write_text(pages.preview(project), encoding="utf-8")
    print(f"{len(project.items)} instances, {len(project.views)} views, {len(project.pages)} pages")
    for n in project.notes:
        print(f"Note: {n}")
    if out:
        print(f"Project: {out}")
    if args.preview:
        print(f"Preview: {args.preview}")
    return 0


def _sim(args) -> int:
    from . import sim
    backup = load(args.path, args.mode, args.base)
    devices, notes = sim.plan(backup, args.port)
    for n in notes:
        print(f"Note: {n}")
    if not devices:
        raise LoadError("no Modbus tags to simulate")
    if args.write_devices:
        sim.write_devices(backup, devices, args.write_devices, args.host)
        print(f"Device files for a test gateway: {args.write_devices}")
    print(f"{'Device':32}{'Address':24}Tags")
    for d in devices:
        print(f"{d.name:32}{f'{args.host}:{d.port}':24}{len(d.points)}")
    if args.dry_run:
        return 0
    servers = sim.start(devices, args.host, args.strict)
    print("Running. Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.shutdown()
            s.server_close()
    return 0


def _diff(args) -> int:
    from . import diff
    changes = diff.compare(load(args.old, args.mode), load(args.new, args.mode))
    print(json.dumps([asdict(c) for c in changes], indent=2) if args.format == "json" else diff.as_text(changes))
    return int(bool(changes) and args.exit_code)


def _docs(args) -> int:
    from . import docs
    backup = load(args.path, args.mode, args.base)
    names = docs.write(backup, run(backup), args.out, args.title or Path(args.path).stem)
    print(f"Wrote {', '.join(names)} to {args.out}")
    return 0


def _l5x(args) -> int:
    from . import l5x
    doc, skipped = l5x.convert(args.path, args.device, args.arrays)
    Path(args.out).write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(doc['tags'][0]['tags'])} UDTs and {len(doc['tags']) - 1} top level tags to {args.out}")
    for why, n in sorted(skipped.items(), key=lambda x: -x[1]):
        print(f"Left out {n}: {why}")
    return 0


def _mcp(args) -> int:
    from . import mcp
    if not Path(args.root).is_dir():
        raise LoadError(f"{args.root} is not a folder")
    mcp.serve(args.root, args.design)
    return 0


def _init(args) -> int:
    from . import workspace
    ws = workspace.init(args.folder, args.source, args.name, args.theme, not args.no_ai, args.base)
    print(f"Made {ws.root}")
    print(f"Design in your browser:  gwbkit studio {args.folder}")
    if not args.no_ai:
        print(f"Or in Claude Code:        cd {args.folder} and run claude, then say what you want")
    return 0


def _no_ai(args) -> None:
    if args.no_ai:
        os.environ["GWBKIT_NO_AI"] = "1"


def _demo(args) -> int:
    _no_ai(args)
    import tempfile
    from . import pages, samples, studio, workspace
    folder = Path(args.folder)
    if not (folder / workspace.CONFIG).exists():
        with tempfile.TemporaryDirectory() as temp:
            plant = Path(temp) / "juice-plant.gwbk"
            samples.write(samples.demo(), plant)
            ws = workspace.init(args.folder, str(plant), "Juice Plant", "light")
        for f in sorted((pages.ASSETS / "demo").glob("*.json")):
            ws.save(json.loads(f.read_text(encoding="utf-8")))
        (ws.root / "test-tags.json").write_text(json.dumps(samples.memory_tags(), indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Made {ws.root}, a plant that doesn't exist")
    return studio.run(workspace.Workspace(args.folder), args.port, not args.no_browser) if not args.no_studio else 0


def _design(args) -> int:
    from . import ai
    from .workspace import Workspace
    ws = Workspace(args.workspace)
    before = {n: ws.file(n).stat().st_mtime_ns for n in ws.names()}
    failed = False
    for event in ai.design(ws, args.prompt, args.picture or [], model=args.model):
        if event["type"] == "step":
            print(f"  {event['text']}", flush=True)
        elif event["type"] == "done":
            failed = event["error"]
            print(f"\n{event['text']}", file=sys.stderr if failed else sys.stdout)
    changed = [n for n in ws.names() if before.get(n) != ws.file(n).stat().st_mtime_ns]
    if changed:
        print(f"\nChanged: {', '.join(changed)}\nSee it with: gwbkit studio {args.workspace}")
    return int(failed)


def _studio(args) -> int:
    _no_ai(args)
    from . import studio
    from .workspace import Workspace
    return studio.run(Workspace(args.workspace), args.port, not args.no_browser)


def _export(args) -> int:
    from . import pages
    from .workspace import Workspace
    project, problems = Workspace(args.workspace).project(not args.screens_only)
    for p in problems + project.notes:
        print(f"Note: {p}")
    print(f"Project: {pages.write(project, args.out)} ({len(project.pages)} pages)")
    return int(bool(problems))


def _guide(args) -> int:
    from .screens import guide
    print(guide())
    return 0


def _shot(args) -> int:
    from .workspace import Workspace
    Path(args.out).write_bytes(Workspace(args.workspace).picture(args.screen))
    print(f"Wrote {args.out}")
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gwbkit", description="Design Perspective screens, and check, simulate, compare and "
                                 "document Ignition gateways. Nothing here connects to a gateway or changes the file you give it.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True, metavar="command")
    source = "a .gwbk, a gateway data folder, or a JSON tag export"

    def command(name, func, text, path=source):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(func=func)
        if path:
            p.add_argument("path", help=path)
            if path == source:
                p.add_argument("--mode", help="8.3 deployment mode to layer on top of core")
                p.add_argument("--base", default="", metavar="PATH", help=BASE)
        return p

    p = command("check", _check, "find configuration mistakes")
    p.epilog = "Exit code: 0 clean, 1 findings at or above --fail-on, 2 could not read the file."
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.add_argument("--min-level", choices=tuple(LEVELS), default="info", help="lowest level to show")
    p.add_argument("--fail-on", choices=tuple(LEVELS) + ("never",), default="error",
                   help="lowest level that makes the exit code 1 (default: error)")

    p = command("init", _init, "make a workspace for designing screens", path=None)
    p.add_argument("folder")
    p.add_argument("--from", dest="source", default="", metavar="FILE",
                   help="where the tags come from: a .gwbk, a tag export or an .L5X. Leave out to draw without tags")
    p.add_argument("--name", default="")
    p.add_argument("--theme", choices=("light", "dark"), default="light")
    p.add_argument("--base", default="", metavar="PATH", help=BASE)
    p.add_argument("--no-ai", action="store_true", help="switch AI off for this workspace, for good")

    p = command("demo", _demo, "try the studio on a made up juice plant", path=None)
    p.add_argument("folder", nargs="?", default="gwbkit-demo")
    p.add_argument("--port", type=int, default=8750)
    p.add_argument("--no-browser", action="store_true", help="don't open the browser")
    p.add_argument("--no-ai", action="store_true", help="never start Claude, and hide the request box")
    p.add_argument("--no-studio", action="store_true", help="only make the folder")

    p = command("studio", _studio, "design screens in your browser", path=None)
    p.add_argument("workspace")
    p.add_argument("--port", type=int, default=8750)
    p.add_argument("--no-browser", action="store_true", help="don't open the browser")
    p.add_argument("--no-ai", action="store_true", help="never start Claude, and hide the request box")

    p = command("design", _design, "design or change screens by asking (uses Claude Code)", path=None)
    p.add_argument("workspace")
    p.add_argument("prompt", help="what you want, in your own words")
    p.add_argument("--picture", action="append", help="a P&ID, sketch or old screen to work from; can be repeated")
    p.add_argument("--model", default="", help="a Claude model, if not your default")

    p = command("export", _export, "write the workspace as a Perspective project", path=None)
    p.add_argument("workspace")
    p.add_argument("-o", "--out", required=True, help="a .zip to import, or a folder")
    p.add_argument("--screens-only", action="store_true", help="leave out the pages generated from UDTs")

    p = command("shot", _shot, "save a picture of a screen", path=None)
    p.add_argument("workspace")
    p.add_argument("screen")
    p.add_argument("-o", "--out", required=True, help="a .png")

    command("guide", _guide, "how to write a screen by hand: every symbol, item and setting", path=None)

    p = command("pages", _pages, "build Perspective pages from the UDTs")
    p.add_argument("-o", "--out", help="project to write: a .zip to import, or a folder")
    p.add_argument("--preview", help="also write an HTML preview that needs no gateway")
    p.add_argument("--name", default="gwbkit-hmi", help="project title")
    p.add_argument("--theme", choices=("light", "dark"), default="light")
    p.add_argument("--type", action="append", help="only this UDT; can be repeated")

    p = command("sim", _sim, "pretend to be every Modbus device in the file")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this computer only)")
    p.add_argument("--port", type=int, default=15020, help="port of the first device; the others follow")
    p.add_argument("--strict", action="store_true", help="refuse addresses no tag uses, as many real devices do")
    p.add_argument("--write-devices", metavar="FOLDER", help="write device files for a test gateway")
    p.add_argument("--dry-run", action="store_true", help="only list what would run")

    p = command("docs", _docs, "write documentation, a register map and a tag list")
    p.add_argument("-o", "--out", required=True, help="folder to write to")
    p.add_argument("--title")

    p = command("diff", _diff, "compare two backups or exports", path=None)
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--mode", help="8.3 deployment mode to layer on top of core")
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.add_argument("--exit-code", action="store_true", help="exit with 1 if anything changed")

    p = command("l5x", _l5x, "turn a Studio 5000 L5X export into Ignition UDTs and tags", "an L5X export")
    p.add_argument("-o", "--out", required=True, help="tag import file to write (.json)")
    p.add_argument("--device", default="", help="device name in Ignition (default: the controller name)")
    p.add_argument("--arrays", type=int, default=0, metavar="N", help="also expand arrays of up to N items")

    p = command("mcp", _mcp, "let an AI assistant ask questions about backups in one folder (read only)", path=None)
    p.add_argument("root", help="the only folder it may read")
    p.add_argument("--design", action="store_true", help="the folder is a workspace, and the assistant may write its screens")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # tag names can hold characters a Windows console can't print
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    if args.command == "pages" and not (args.out or args.preview):
        print("gwbkit: give --out, --preview, or both", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except (LoadError, OSError) as e:
        print(f"gwbkit: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
