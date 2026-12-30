import copy
import csv
import json
import re
import socket
import struct
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
from gwbkit import samples as sample  # noqa: E402

from gwbkit import diff, docs, l5x, mcp, modbus, pages, sim  # noqa: E402
from gwbkit.checks import run  # noqa: E402
from gwbkit.cli import main  # noqa: E402
from gwbkit.loader import LoadError, load  # noqa: E402


def backup(site, path):
    sample.write(site, path)
    return load(str(path))


@pytest.fixture
def plant(tmp_path):
    return backup(sample.demo(), tmp_path / "plant.gwbk")


# pages -----------------------------------------------------------------------

def nodes(n):
    yield n
    for c in n.get("children", []):
        yield from nodes(c)


def test_demo_plant_is_clean(plant):
    assert run(plant) == []


def test_every_view_and_page_reference_exists(plant):
    pr = pages.build(plant)
    for v in pr.views.values():
        for n in nodes(v["root"]):
            if n["type"] in ("ia.display.view", "ia.display.flex-repeater"):
                target = n["props"]["path"]
                if not target:      # a faceplate tab, filled in when it's opened
                    later = re.search(r", '([^']+)', ''\)", n["propConfig"]["props.path"]["binding"]["config"]["expression"])
                    target = later.group(1)
                assert target in pr.views
                rows = n["props"].get("instances", [n["props"].get("params")])
                for row in rows:
                    assert set(row) == set(pr.views[target]["params"])
                    if "faceplate" in row:
                        assert row["faceplate"] in pr.views
            script = json.dumps(n.get("events", {}))
            for url in re.findall(r"navigate\('([^']+)'\)", script):
                assert url in pr.pages
            for popup in re.findall(r"openPopup\('gwbkit', '([^']+)'", script):
                assert popup in pr.views
    assert {p["viewPath"] for p in pr.pages.values()} <= set(pr.views)


def test_generated_views_never_write_to_tags(plant):
    pr = pages.build(plant)
    text = json.dumps(pr.views)
    assert "bidirectional" not in text and "ia.input" not in text and "tag.write" not in text


def test_component_names_are_unique_among_siblings(plant):
    for v in pages.build(plant).views.values():
        for n in nodes(v["root"]):
            names = [c["meta"]["name"] for c in n.get("children", [])]
            assert len(names) == len(set(names))


def test_style_classes_are_all_defined(plant):
    pr = pages.finish(pages.build(plant))
    used = set(re.findall(r"Gwbkit/(\w+)(?![\w/])", " ".join(re.findall(r'"classes": "[^"]*"|\'Gwbkit/[^\']*\'', json.dumps(pr.views)))))
    for family in "PEF":        # these end in a priority worked out while running
        assert family in used
        used = used - {family} | {f"{family}{n}" for n in range(1, 5)}
    assert used and all(f".psc-Gwbkit\\/{c} " in pr.css or f".psc-Gwbkit\\/{c}:" in pr.css for c in used)


def test_component_names_say_what_things_are(plant):
    pr = pages.finish(pages.build(plant))
    for name, v in pr.views.items():
        for n in nodes(v["root"]):
            own = n["meta"]["name"]
            assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_ -]*", own), (name, own)      # what the Designer can point a binding at
            assert not re.fullmatch(r"(Group|Tiles|Heading|Link|Area|Cell|Column|Container|Label) \d+", own), (name, own)
    menu = [n["meta"]["name"] for n in nodes(pr.views["Gwbkit/Menu"]["root"])]
    assert menu[:3] == ["root", "Plant", "Overview Button"] and "Blending Button" in menu
    assert [pages.component_name(t) for t in ("Caf\u00e9 1", "101 Pump", "A/B.C", "\u6c34", "")] == ["Cafe 1", "_101 Pump", "A B C", "Item", "Item"]
    twins = pages.flex("x", "Stack", [pages.label("A", "Quiet"), pages.label("A", "Quiet"), pages.label("A 2", "Quiet")])
    assert len({c["meta"]["name"] for c in twins["children"]}) == 3


def test_every_page_has_the_header_and_menu(plant):
    out = pages.files(pages.build(plant))
    docks = json.loads(out[f"{pages.P}/page-config/config.json"])["sharedDocks"]
    assert [docks[side][0]["viewPath"] for side in ("top", "left")] == ["Gwbkit/Header", "Gwbkit/Menu"]
    assert docks["top"][0]["show"] == "visible"
    assert "def banner" in out["ignition/script-python/gwbkit/code.py"]


def test_state_words():
    assert [pages.state_words(n)[0] for n in ("Running", "Valve Open", "Is_Closed", "Faulted", "Auto Mode", "Enabled", "Divert")] == [
        "Running", "Open", "Closed", "Faulted", "Auto", "Enabled", "On"]


def test_limits_and_ranges_reach_the_faceplate(plant):
    face = pages.build(plant).views["Gwbkit/Faceplates/Tank"]
    level = next(n for n in nodes(face["root"]) if n["meta"]["name"] == "Level")["props"]["params"]
    assert (level["low"], level["high"], level["lowLimit"], level["highLimit"], level["units"]) == (0, 100, 12, 88, "%")


def test_project_files(plant, tmp_path):
    pr = pages.build(plant, "My HMI")
    pages.write(pr, str(tmp_path / "p.zip"))
    with zipfile.ZipFile(tmp_path / "p.zip") as z:
        names = set(z.namelist())
        assert json.loads(z.read("project.json"))["title"] == "My HMI"
        for n in names:
            if n.endswith("resource.json"):
                for f in json.loads(z.read(n))["files"]:
                    assert n.replace("resource.json", f) in names
    assert "/*DATA*/" not in pages.preview(pr)


def test_names_with_quotes_and_script_tags_are_harmless(tmp_path):
    site = sample.clean()
    site["types"][0]["tags"][0]["name"] = "O'Brien </script>"
    pr = pages.build(backup(site, tmp_path / "s.gwbk"))
    assert "O\\\\'Brien" in json.dumps(pr.views["Gwbkit/Faceplates/Filler"])
    assert "Brien </script>" not in pages.preview(pr)


def test_only_some_types_and_nothing_to_show(plant):
    pr = pages.build(plant, only=["Tank"])
    assert not any("Motor" in v for v in pr.views)
    with pytest.raises(LoadError):
        pages.build(plant, only=["Nope"])


# simulator ---------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("HR1", (None, "HR", "", 1, 1)), ("3.HR1024", (3, "HR", "", 1024, 1)), ("HRF10", (None, "HR", "F", 10, 2)),
    ("IRUI_64100", (None, "IR", "UI_64", 100, 4)), ("HRS1024:20", (None, "HR", "S", 1024, 10)),
    ("HRBCD_325", (None, "HR", "BCD_32", 5, 2)), ("C3072", (None, "C", "", 3072, 1)), ("DI7", (None, "DI", "", 7, 1)),
])
def test_addresses(text, expected):
    a = modbus.parse(text)
    assert (a.unit, a.area, a.kind, a.number, a.count) == expected


@pytest.mark.parametrize("text", ["", "HR", "XX1", "CF1", "HRS5", "HR{Base}", "N7:0"])
def test_bad_addresses(text):
    assert modbus.parse(text) is None


def test_encoding():
    word = lambda t, v, **k: modbus.encode(modbus.parse(t), v, **k)  # noqa: E731
    assert word("HRF1", 1.0) == [0x3F80, 0x0000]
    assert word("HRF1", 1.0, low_word_first=True) == [0x0000, 0x3F80]
    assert word("HR1", -1) == [0xFFFF] and word("HRUS1", 70000) == [0xFFFF]
    assert word("HRBCD1", 1234) == [0x1234]
    assert word("HRS1:4", "AB") == [0x4142, 0]


def ask(port, unit, pdu):
    with socket.create_connection(("127.0.0.1", port), 3) as s:
        s.sendall(struct.pack(">HHHB", 7, 0, len(pdu) + 1, unit) + pdu)
        head = s.recv(7)
        return s.recv(struct.unpack(">HHHB", head)[2] - 1)


def test_server_over_the_network(plant):
    devices, notes = sim.plan(plant)
    assert notes == [] and len(devices) == 5
    device = devices[0]
    device.port = 0
    servers = sim.start([device], strict=True)
    try:
        port = servers[0].server_address[1]
        level = struct.unpack(">f", ask(port, 1, b"\x03\x00\x00\x00\x02")[2:])[0]
        assert 12 < level < 88
        assert ask(port, 1, b"\x03\x00\x00\x00\x14") == b"\x83\x02"      # spans a gap
        assert ask(port, 1, b"\x03\x00\x00\x00\x00") == b"\x83\x03"      # zero registers
        assert ask(port, 1, b"\x2b\x00") == b"\xab\x01"                    # unknown function
        assert ask(port, 1, b"\x06\x00\x00\x12\x34") == b"\x06\x00\x00\x12\x34"
        assert ask(port, 1, b"\x03\x00\x00\x00\x01") == b"\x03\x02\x12\x34"
    finally:
        for s in servers:
            s.shutdown()
            s.server_close()


def test_relaxed_mode_fills_gaps_and_unknown_units_stay_silent(plant):
    device = sim.plan(plant)[0][0]
    memory = sim.Memory(device)
    assert sim.answer(memory, 1, b"\x03\x00\x00\x00\x14")[0] == 3
    assert sim.answer(memory, 99, b"\x03\x00\x00\x00\x01") is None


def test_zero_based_devices(tmp_path):
    site = sample.clean()
    site["devices"]["Line1"]["settings"]["advanced"] = {"zeroBasedAddressing": True, "reverseWordOrder": True}
    d = sim.plan(backup(site, tmp_path / "s.gwbk"))[0][0]
    assert d.wire(100) == 100 and d.low_word_first is True


def test_write_devices_points_at_the_simulator(plant, tmp_path):
    devices, _ = sim.plan(plant)
    sim.write_devices(plant, devices, str(tmp_path / "gw"), "127.0.0.1")
    again = load(str(tmp_path / "gw"))
    assert {d.host for d in again.devices.values()} == {"127.0.0.1"}
    assert len({d.port for d in again.devices.values()}) == 5
    assert plant.devices["Blend_PLC"].host == "192.0.2.11"


# compare -------------------------------------------------------------------------

def test_diff(tmp_path):
    a, b = sample.clean(), copy.deepcopy(sample.clean())
    b["devices"]["Line1"]["settings"]["connectivity"]["hostname"] = "192.0.2.99"
    b["devices"]["Line1"]["settings"]["password"] = "hunter2"
    b["types"][1]["tags"][0]["alarms"] = [{"name": "High", "setpointA": 9}]
    b["tags"].pop(0)
    changes = diff.compare(backup(a, tmp_path / "a.gwbk"), backup(b, tmp_path / "b.gwbk"))
    text = diff.as_text(changes)
    assert "192.0.2.11 -> 192.0.2.99" in text and "alarm High.setpointA: not set -> 9" in text
    assert "- [default]Bottling  (and 3 tags below it)" in text
    assert "hunter2" not in text
    assert diff.compare(load(str(tmp_path / "a.gwbk")), load(str(tmp_path / "a.gwbk"))) == []


# docs ----------------------------------------------------------------------------

def test_docs(tmp_path):
    site = sample.demo()
    site["types"] = copy.deepcopy(site["types"])
    site["types"][1]["tags"][0]["documentation"] = "=HYPERLINK(1)<script>"
    b = backup(site, tmp_path / "p.gwbk")
    docs.write(b, run(b), str(tmp_path / "d"), "Juice <Plant>")
    html = (tmp_path / "d/index.html").read_text(encoding="utf-8")
    assert "Juice &lt;Plant&gt;" in html and "(1)<script>" not in html
    with open(tmp_path / "d/registers.csv", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 147
    with open(tmp_path / "d/tags.csv", encoding="utf-8-sig") as f:
        level = next(r for r in csv.DictReader(f) if r["Tag"].endswith("Raw Tank 1/Level"))
    assert level["Description"].startswith("'=")


# L5X -----------------------------------------------------------------------------

def test_l5x(tmp_path):
    doc, skipped = l5x.convert(str(ROOT / "examples/bottling-line.L5X"), arrays=4)
    types = {t["name"]: t for t in doc["tags"][0]["tags"]}
    assert set(types) == {"Motor", "Filler", "TIMER"}
    speed = next(t for t in types["Motor"]["tags"] if t["name"] == "Speed")
    assert (speed["dataType"], speed["engUnit"], speed["documentation"]) == ("Float4", "Hz", "Output frequency")
    assert not any(t["name"] in ("Internal", "ZZZZZZZZZZMotor0") for t in types["Motor"]["tags"])
    assert skipped == {"alias tags": 1, "External Access is None": 1}
    out = tmp_path / "tags.json"
    out.write_text(json.dumps(doc))
    b = load(str(out))
    assert run(b) == []
    from gwbkit.model import instances
    from gwbkit.udt import expand
    paths = {t.item for i in instances(b)[0] for t in expand(i.provider, i.full, i.node)}
    assert "ns=1;s=[Bottling]Filler1.MainDrive.Speed" in paths
    assert "ns=1;s=[Bottling]Filler2.HeadPressure[3]" in paths
    assert "ns=1;s=[Bottling]Program:Packing.CasePacker.Running" in paths
    assert pages.build(b).pages


@pytest.mark.parametrize("body", ["<a/>", "not xml", "<!DOCTYPE a [<!ENTITY b 'c'>]><RSLogix5000Content/>"])
def test_bad_l5x(body, tmp_path):
    p = tmp_path / "x.L5X"
    p.write_text(body)
    with pytest.raises(LoadError):
        l5x.convert(str(p))


# MCP -----------------------------------------------------------------------------

def test_mcp(tmp_path):
    inside = tmp_path / "in"
    inside.mkdir()
    sample.write(sample.broken(), inside / "s.gwbk")
    sample.write(sample.clean(), tmp_path / "outside.gwbk")
    tools = mcp.Tools(str(inside))

    def call(name, **args):
        r = mcp.handle(tools, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": args}})["result"]
        return r["isError"], r["content"][0]["text"]

    assert {t["name"] for t in mcp.tool_list()} == set(mcp.SCHEMAS)
    assert json.loads(call("list_files")[1])["total"] == 1
    assert "UDT002" in call("check", file="s.gwbk")[1]
    assert json.loads(call("find_address", file="s.gwbk", search="Line9")[1])["total"] > 0
    assert call("check", file="../outside.gwbk") == (True, "that file is outside the folder this server was started with")
    assert call("describe_udt", file="s.gwbk", udt="Nope")[0]
    assert "error" in mcp.handle(tools, {"id": 1, "method": "tools/call", "params": {"name": "check", "arguments": {}}})
    assert mcp.handle(tools, {"method": "notifications/initialized"}) is None


# command line --------------------------------------------------------------------

def test_commands(tmp_path, capsys):
    f = str(tmp_path / "p.gwbk")
    sample.write(sample.demo(), f)
    assert main(["pages", f]) == 2
    assert main(["pages", f, "-o", str(tmp_path / "p.zip"), "--preview", str(tmp_path / "p.html"), "--theme", "dark"]) == 0
    assert main(["sim", f, "--dry-run"]) == 0
    assert main(["docs", f, "-o", str(tmp_path / "docs")]) == 0
    assert main(["diff", f, f, "--exit-code"]) == 0
    assert main(["l5x", str(ROOT / "examples/bottling-line.L5X"), "-o", str(tmp_path / "t.json")]) == 0
    assert "Bottling_PLC" in capsys.readouterr().out
