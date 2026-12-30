import base64
import json
import os
import random
import re
import stat
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gwbkit import samples  # noqa: E402

from gwbkit import ai, mcp, pages, screens, studio, workspace  # noqa: E402
from gwbkit.layout import assign_cells  # noqa: E402
from gwbkit.loader import LoadError, load  # noqa: E402
from gwbkit.symbols import SYMBOLS, guess  # noqa: E402

J = "[default]Juice Plant/"
BLEND = {"title": "Blending", "items": [
    {"id": "sugar", "kind": "tank", "tag": J + "Blending/Sugar Tank"},
    {"id": "water", "kind": "tank", "tag": J + "Blending/Water Tank"},
    {"id": "pump", "kind": "pump", "tag": J + "Blending/Transfer Pump"},
    {"id": "mix", "kind": "mixer", "tag": J + "Blending/Blend Tank A"},
    {"id": "out", "kind": "arrow", "label": "Out"}],
    "pipes": [{"from": "sugar", "to": "pump"}, {"from": "water", "to": "pump"}, {"from": "pump", "to": "mix"}, {"from": "mix", "to": "out"}]}


@pytest.fixture
def index(tmp_path):
    samples.write(samples.demo(), tmp_path / "plant.gwbk")
    return screens.TagIndex(load(str(tmp_path / "plant.gwbk")))


@pytest.fixture
def ws(tmp_path):
    samples.write(samples.demo(), tmp_path / "plant.gwbk")
    return workspace.init(str(tmp_path / "ws"), str(tmp_path / "plant.gwbk"), "Juice")


def draw(spec, index):
    pr = pages.empty()
    url, issues, layout = screens.compile_screen(spec, index, pr)
    return pr, url, issues, layout


def errors(spec, index):
    return [f"{i.message} {i.fix}" for i in draw(spec, index)[2] if i.level == "error"]


# Layout and pipes ---------------------------------------------------------------

def test_main_line_flows_left_to_right(index):
    _, url, issues, layout = draw(BLEND, index)
    assert url == "/screen/blending" and issues == []
    x = {p["id"]: p["at"][0] for p in layout}
    assert x["sugar"] < x["pump"] < x["mix"] < x["out"]


def pipes_of(spec, index):
    c = screens.Compiler(spec, index, pages.empty(), {})
    c.read()
    c.place()
    c.run_pipes()
    return c


def test_random_layouts_never_overlap_and_pipes_stay_off_equipment(index):
    rng = random.Random(4)
    kinds = [k for k in SYMBOLS if k != "arrow"]
    for _ in range(60):
        n = rng.randint(2, 14)
        items = [{"id": f"i{k}", "kind": rng.choice(kinds), "label": f"Item {k}"} for k in range(n)]
        links = {tuple(rng.sample(range(n), 2)) for _ in range(rng.randint(1, n + 3))}
        spec = {"title": "R", "items": items, "pipes": [
            {"from": f"i{a}", "to": f"i{b}", "style": rng.choice(["main", "main", "minor", "signal"])} for a, b in sorted(links)]}
        c = pipes_of(spec, index)
        assert [i.message for i in c.issues if i.level == "error"] == []
        for pipe in c.pipes:
            for (ax, ay), (bx, by) in zip(pipe["points"], pipe["points"][1:]):
                assert ax == bx or ay == by
                for p in c.items.values():
                    for x, y, w, h in filter(None, [(p.x, p.y, *p.size), p.text_box()]):
                        inside = max(min(ax, bx), x) < min(max(ax, bx), x + w) - 0 if ay == by else x < ax < x + w
                        level = max(min(ay, by), y) < min(max(ay, by), y + h) if ax == bx else y < ay < y + h
                        assert not (inside and level), (pipe["where"], p.id)


def test_loops_get_a_place_too():
    cells = assign_cells(["a", "b", "c"], [("a", "b"), ("b", "c"), ("c", "a")], {})
    assert len(set(cells.values())) == 3


def test_symbols_and_guesses():
    for name, s in SYMBOLS.items():
        assert all(0 <= x <= 1 and 0 <= y <= 1 and side in ("left", "right", "up", "down") for x, y, side in s.ports.values()), name
        assert s.size[0] % 20 == 0 or s.size[0] % 10 == 0 and s.size[1] % 10 == 0
    for name, udt, kind in (("Transfer Pump", "Motor", "pump"), ("Raw Tank 1", "", "tank"), ("Thing", "Xyz", "machine"),
                            ("Tank Farm Pump 2", "", "pump"), ("Pump 3 Motor", "", "motor"), ("P-101", "Motor", "pump"),
                            ("TK101", "Level", "tank"), ("RawTankLevelSensor", "", "instrument"), ("CV_3", "Valve", "control_valve"),
                            ("Silo Fan", "", "fan"), ("Compressor 1", "Motor", "compressor"), ("Line 4", "Filler", "machine"),
                            ("Hold Temp", "Sensors/Analog", "instrument"), ("Fermentation", "", "machine"), ("Steam control valve", "", "control_valve"),
                            ("Compare", "", "machine"), ("Feed Pumps", "", "pump")):
        assert guess(name, udt) == kind, name


# Meaning ------------------------------------------------------------------------

def test_tags_are_wired_from_the_udt(index):
    layout = {p["id"]: p for p in draw(BLEND, index)[3]}
    assert layout["sugar"]["shows"]["level"] == J + "Blending/Sugar Tank/Level"
    assert layout["pump"]["shows"]["state"] == J + "Blending/Transfer Pump/Running"
    assert layout["pump"]["shows"]["alarms"] == J + "Blending/Transfer Pump"


def test_nested_udts_can_be_drawn_and_opened(index):
    pr, url, issues, _ = draw({"title": "N", "items": [{"id": "p", "kind": "pump", "tag": J + "Pasteurizing/Pasteurizer 1/Feed Pump"}]}, index)
    assert url and "Gwbkit/Faceplates/Motor" in pr.views


@pytest.mark.parametrize("change,expected", [
    ({"items": [{"id": "a", "kind": "tnak"}]}, 'Did you mean "tank"?'),
    ({"items": [{"id": "a", "kind": "tank", "tag": J + "Blending/Suger Tank"}]}, "Sugar Tank"),
    ({"items": [{"id": "a", "kind": "tank", "tag": J + "Blending/Sugar Tank", "values": ["Temprature"]}]}, "Temperature"),
    ({"items": [{"id": "a", "kind": "tank"}, {"id": "a", "kind": "tank"}]}, "used twice"),
    ({"items": [{"id": "a", "kind": "tank"}], "pipes": [{"from": "a", "to": "b"}]}, "not the id of an item"),
    ({"items": [{"id": "a", "kind": "tank"}, {"id": "b", "kind": "pump"}], "pipes": [{"from": "a.side", "to": "b"}]}, "no port"),
    ({"items": [{"id": "a", "kind": "tank", "at": [50, 50]}, {"id": "b", "kind": "tank", "at": [60, 60]}]}, "overlaps"),
    ({"items": []}, "at least one item"), ({"items": "x"}, "must be a list"), ({"items": [3]}, "JSON object"),
    ({"items": [{"id": "a", "kind": "tank", "at": ["x", 1]}]}, "two numbers"),
    ({"items": [{"id": "a", "kind": "command", "tag": J + "Blending/Transfer Pump/Running", "value": True}]}, "writes to equipment"),
    ({"items": [{"id": "a", "kind": "trend"}]}, "needs tags"), ({"items": [{"id": "a", "kind": "tile"}]}, "needs the tag"),
])
def test_mistakes_are_explained(change, expected, index):
    found = errors({"title": "T", **change}, index)
    assert found and any(expected in e for e in found), found


@pytest.mark.parametrize("junk", [None, [], "x", {}, {"title": 5, "items": [{}]}, {"title": "x", "items": [{"id": None}], "pipes": 7},
                                  {"title": "x", "items": [{"id": "a", "kind": [], "tag": {}, "size": "big", "values": 3}]}])
def test_junk_never_crashes(junk, index):
    assert draw(junk, index)[1] is None


def test_works_without_any_tags():
    pr, url, issues, _ = draw({"title": "Sketch", "items": [{"id": "t", "kind": "tank"}, {"id": "p", "kind": "pump"}],
                               "pipes": [{"from": "t", "to": "p"}]}, screens.TagIndex(None))
    assert url and not issues


def test_controls_confirm_before_writing(index):
    spec = {"title": "C", "controls": True, "items": [
        {"id": "go", "kind": "command", "label": "Start 'A'", "tag": J + "Blending/Transfer Pump/Speed", "value": 30},
        {"id": "sp", "kind": "setpoint", "tag": J + "Blending/Transfer Pump/Speed"}]}
    pr, url, issues, _ = draw(spec, index)
    screen = json.dumps(pr.views["Gwbkit/Screens/C"])
    assert "writeBlocking" not in screen and "Start \\\\'A\\\\'" in screen
    assert "'low': 0.0, 'high': 60.0" in screen
    for name in ("Confirm Command", "Enter Setpoint"):
        for script in re.findall(r'"script": "((?:[^"\\]|\\.)*)"', json.dumps(pr.views[f"Gwbkit/Controls/{name}"])):
            compile("def f(self):\n" + json.loads(f'"{script}"'), "s", "exec")


def test_a_tag_the_plc_only_reports_cannot_be_a_button(index):
    spec = {"title": "C", "controls": True, "items": [
        {"id": "go", "kind": "command", "label": "Start", "tag": J + "Blending/Transfer Pump/Running", "value": True}]}
    _, url, issues, _ = draw(spec, index)
    assert url is None and "discrete input" in " ".join(i.message for i in issues)


def test_no_controls_means_no_writes(index):
    pr, *_ = draw(BLEND, index)
    assert "writeBlocking" not in json.dumps(pr.views) and "ia.input" not in json.dumps(pr.views)


def test_every_reference_and_binding_target_exists(index):
    pr, *_ = draw(BLEND, index)

    def nodes(n):
        yield n
        for c in n.get("children", []):
            yield from nodes(c)

    for v in pr.views.values():
        for n in nodes(v["root"]):
            if n["type"] == "ia.display.view" and n["props"]["path"]:
                assert set(n["props"]["params"]) <= set(pr.views[n["props"]["path"]]["params"])
            for key in n.get("propConfig", {}):
                m = re.match(r"props\.elements\[(\d+)\]\.(\w+)", key)
                if m:
                    assert m.group(2) in n["props"]["elements"][int(m.group(1))]


# Workspace, MCP and studio --------------------------------------------------------

def test_workspace_round_trip(ws):
    name, issues, _ = ws.save(BLEND)
    assert name == "blending" and ws.names() == ["blending"]
    changed = {**BLEND, "title": "Blending 2"}
    assert ws.save(changed, "blending")[0] == "blending-2" and ws.names() == ["blending-2"]
    ws.save({**changed, "about": "new"})
    ws.undo("blending-2")
    assert "about" not in ws.read("blending-2")
    pr, problems = ws.project()
    assert problems == [] and "/screen/blending-2" in pr.pages and "/alarms" in pr.pages
    assert pr.nav[1][0] == "Process"
    assert ws.save({"title": "Bad", "items": [{"id": "a", "kind": "nope"}]})[0] is None and "bad" not in ws.names()


def test_names_cannot_leave_the_workspace(ws):
    assert ws.file("../../etc/passwd").parent == ws.root / "screens"
    with pytest.raises(LoadError):
        ws.file("../..")


def test_design_tools(ws, monkeypatch):
    tools = mcp.Design(str(ws.root))
    monkeypatch.setattr(workspace.Workspace, "picture", lambda self, name: b"\x89PNG")

    def call(tool, **args):
        r = mcp.handle(tools, {"id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        return r["result"] if "result" in r else r

    listed = mcp.handle(tools, {"id": 1, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in listed} == set(mcp.Design.schemas)
    assert "Writing a screen" in call("design_guide")["content"][0]["text"]
    assert "Sugar Tank" in call("find_tags", search="sugar level")["content"][0]["text"]
    assert json.loads(call("save_screen", screen=BLEND)["content"][0]["text"])["saved"] == "blending"
    assert call("look_at_screen", name="blending")["content"][0]["type"] == "image"
    assert call("read_screen", name="nope")["isError"]
    assert "error" in call("save_screen", screen="text")


def request(url, cookie="", body=None, headers=None):
    r = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), {**({"Cookie": cookie} if cookie else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=20) as f:
            return f.status, f.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@pytest.fixture
def server(ws):
    s = studio.serve(ws, 0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}", f"gwbkit={s.app.token}", ws
    s.shutdown()
    s.server_close()


def test_studio_keeps_strangers_out(server):
    base, cookie, _ = server
    assert request(base + "/api/state")[0] == 403
    assert request(base + "/api/state", "gwbkit=wrong")[0] == 403
    assert request(base + "/api/state", cookie, headers={"Host": "evil.example"})[0] == 403
    assert request(base + "/api/theme", cookie, {"theme": "dark"})[0] == 403           # no header, as from another site
    assert request(base + "/api/state", cookie)[0] == 200


def test_studio_edits(server):
    base, cookie, ws = server
    ok = {"X-Gwbkit": "1"}
    assert json.loads(request(base + "/api/screen", cookie, {"spec": BLEND}, ok)[1])["name"] == "blending"
    assert json.loads(request(base + "/api/state", cookie)[1])["screens"][0]["title"] == "Blending"
    assert b"Sugar Tank" in request(base + "/preview?screen=blending&edit", cookie)[1]
    assert request(base + "/api/export", cookie)[1][:2] == b"PK"
    assert request(base + "/api/theme", cookie, {"theme": "dark"}, ok)[0] == 200 and ws.theme == "dark"
    assert request(base + "/api/screen?name=nope", cookie)[0] == 422


FAKE = """#!{python}
import json, sys
text = sys.stdin.read()
open("seen.json", "w").write(json.dumps({{"args": sys.argv[1:], "text": text}}))
print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": "mcp__gwbkit__save_screen", "input": {{"screen": {{"title": "Tanks"}}}}}}]}}}}))
print(json.dumps({{"type": "result", "result": "Done.", "is_error": False, "session_id": "s1"}}))
"""


@pytest.mark.skipif(os.name == "nt", reason="uses a script with a shebang")
def test_asking_claude(ws, tmp_path, monkeypatch, server):
    fake = tmp_path / "claude"
    fake.write_text(FAKE.format(python=sys.executable))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GWBKIT_CLAUDE", str(fake))
    events = list(ai.design(ws, "make tanks; rm -rf /"))
    assert [e.get("text") for e in events] == ["Drawing Tanks", "Done."]
    seen = json.loads((ws.root / "seen.json").read_text())
    assert "rm -rf" in seen["text"] and not any("rm -rf" in a for a in seen["args"])
    assert seen["args"][seen["args"].index("--tools") + 1] == "Read" and "dontAsk" in seen["args"]
    base, cookie, _ = server
    body = {"prompt": "again", "pictures": [{"name": "../../p id.png", "data": base64.b64encode(b"x").decode()}]}
    lines = request(base + "/api/chat", cookie, body, {"X-Gwbkit": "1"})[1].splitlines()
    assert json.loads(lines[-1])["text"] == "Done." and (ws.root / "pictures/p-id.png").exists()


def test_pictures_are_checked(ws):
    with pytest.raises(LoadError):
        ai.add_picture(ws, name="run.exe", data=b"x")


def test_missing_claude_is_explained(ws, monkeypatch):
    monkeypatch.setenv("GWBKIT_CLAUDE", "no-such-program")
    with pytest.raises(LoadError, match="isn't installed"):
        list(ai.design(ws, "hi"))


def test_demo_command(tmp_path):
    from gwbkit.cli import main
    folder = str(tmp_path / "demo")
    assert main(["demo", folder, "--no-studio"]) == 0
    ws = workspace.Workspace(folder)
    assert ws.names() == ["blending", "pasteurizing", "receiving"]
    for n in ws.names():
        assert ws.check(ws.read(n))[0] == []
    tags = json.loads((Path(folder) / "test-tags.json").read_text(encoding="utf-8"))
    assert "opcItemPath" not in json.dumps(tags)
    live = screens.TagIndex(load(str(Path(folder) / "test-tags.json")))
    assert {k.split("]")[1] for k in live.members} == {k.split("]")[1] for k in ws.tags()[1].members}
    assert main(["export", folder, "-o", str(tmp_path / "hmi.zip")]) == 0


# Big plants ------------------------------------------------------------------

def big_site(areas=8, per=12):
    def motors(n):
        return [samples.instance(f"Motor {i + 1}", "Motor", Device="PLC", Unit=1, Base=i * 100) for i in range(n)]
    return {"devices": {"PLC": samples.modbus("192.0.2.9")}, "types": samples.TYPES, "tags": [
        samples.folder("North", [samples.folder(f"Area {a + 1}", motors(per)) for a in range(areas)] + motors(2)),
        samples.folder("South", motors(3))]}


def test_big_areas_split_into_their_subfolders(tmp_path):
    f = tmp_path / "big.gwbk"
    samples.write(big_site(), f)
    pr = pages.build(load(str(f)))
    assert "/area/north/area-1" in pr.pages and "/area/south" in pr.pages
    assert [t for h, t, _ in pr.nav if h == pages.AREAS] == ["North", "South"]      # sub areas stay out of the menu
    overview = json.dumps(pr.views["Gwbkit/Pages/Overview"])
    assert '"tagPath": "[default]North/Area 1"' in overview and "Area 1/Motor 1" not in overview
    north = json.dumps(pr.views["Gwbkit/Pages/Areas/North"])
    assert "Area 8/Motor 12" in north and '"[default]North/Motor 2"' in north      # its own equipment isn't lost
    rows = json.dumps(pr.views["Gwbkit/Pages/Compare/Motor"])
    assert rows.count('"tagPath"') == pages.MAX_ROWS and "The first 100 of 101" in rows and "Area 2 / Motor 1" in rows
    nested = [v for v in pr.views if any(o.startswith(v + "/") for o in pr.views)]
    assert nested == []     # Ignition can't keep a view inside another view's folder


def test_small_plants_stay_flat(tmp_path):
    f = tmp_path / "small.gwbk"
    samples.write(big_site(2, 4), f)
    pr = pages.build(load(str(f)))
    assert "/area/north" in pr.pages and "/area/north/area-1" not in pr.pages


# AI off ------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["env", "workspace"])
def test_ai_off_never_starts_claude(tmp_path, monkeypatch, how):
    monkeypatch.setattr(ai.subprocess, "Popen", lambda *a, **k: pytest.fail("started a program"))
    monkeypatch.setattr(ai.shutil, "which", lambda name: "/bin/true")
    ws = workspace.init(str(tmp_path / "w"), ai=how != "workspace")
    monkeypatch.setenv("GWBKIT_NO_AI", "1" if how == "env" else "")
    assert ai.available(ws) is None
    with pytest.raises(LoadError, match="switched off"):
        list(ai.design(ws, "hi"))
    with pytest.raises(LoadError, match="switched off"):
        mcp.serve(str(tmp_path / "w"), design=True)
    if how == "workspace":
        assert not (tmp_path / "w" / ".mcp.json").exists()


def test_starting_a_screen_from_an_area(tmp_path):
    f = tmp_path / "big.gwbk"
    samples.write(big_site(2, 30), f)
    ws = workspace.init(str(tmp_path / "w"), str(f))
    assert {a["name"]: a["count"] for a in ws.areas()} == {"North": 2, "Area 1": 30, "Area 2": 30, "South": 3}
    name, issues, layout = ws.save(ws.starter("Area one", "[default]North/Area 1"))
    assert name == "area-one" and len(layout) == workspace.STARTER_LIMIT and not [i for i in issues if i["level"] == "error"]
    with pytest.raises(LoadError):
        ws.starter("x", "[default]Nowhere")


# Shapes and charts ---------------------------------------------------------------

def test_sizes_keep_round_things_round():
    from gwbkit.screens import _fit
    for kind in ("motor", "pump", "instrument", "exchanger", "chiller"):
        w0, h0 = SYMBOLS[kind].size
        for size in ((200, 60), (40, 200), (90, 90), (300, 300)):
            w, h = _fit(kind, *size)
            assert w % 20 == 0 and h % 20 == 0 and abs(w / h - w0 / h0) < 0.35 * w0 / h0, (kind, size, w, h)


def test_trends_on_drawings_use_a_history_binding():
    from gwbkit.pages import mini_chart
    c = mini_chart("t", [("Level (%)", "[default]A/Level", "%", 0.0, 100.0), ("Temp", "[default]A/T", "C", None, None)],
                   {}, pages.theme_colours("dark"), True, 0.5)
    b = c["propConfig"]["props.series[0].data"]["binding"]
    assert b["type"] == "tag-history" and "-30, 'minute'" in b["config"]["dateRange"]["startDate"]
    keys = {k["key"] for t in c["props"]["plots"][0]["trends"] for k in t["columns"]}
    assert keys == {t["alias"] for t in b["config"]["tags"]}


# What an operator sees when something's wrong ------------------------------------

def test_a_dead_plc_is_never_shown_as_healthy(tmp_path):
    f = tmp_path / "p.gwbk"
    samples.write(samples.demo(), f)
    out = pages.files(pages.build(load(str(f))))
    views = {k: v for k, v in out.items() if k.endswith("view.json")}
    chip = next(v for k, v in views.items() if k.endswith("Parts/Chip/view.json"))
    assert "isGood(tag(" in chip and "No data" in chip
    overview = json.loads(next(v for k, v in views.items() if k.endswith("Pages/Overview/view.json")))
    text = json.dumps(overview)
    assert text.count('"probe": "') == text.count('"faceplate": "') and '"probe": ""' not in text
    header = next(v for k, v in views.items() if k.endswith("Gwbkit/Header/view.json"))
    assert all(f"[System]Gateway/Devices/{d}/Status" in header for d in samples.DEVICES)


def test_the_alarm_script(tmp_path):
    f = tmp_path / "p.gwbk"
    samples.write(samples.demo(), f)
    out = pages.files(pages.build(load(str(f))))
    code = out["ignition/script-python/gwbkit/code.py"]
    used = set(re.findall(r"runScript\('gwbkit\.(\w+)'", json.dumps(out)))
    assert used == {"status", "priority", "banner"} and all(f"def {n}(" in code for n in used)
    # The script runs on the gateway's Jython. Run it here with a stand in for the alarm system.
    asked = []

    class Event:
        def __init__(self, source, priority="High", acked=False, at=0):
            self.source, self.priority, self.acked, self.at = source, priority, acked, at

        def getSource(self):        # noqa: N802
            return self.source

        def getPriority(self):      # noqa: N802
            return self.priority

        def getName(self):          # noqa: N802
            return self.source.rsplit(":", 1)[-1]

        def isAcked(self):          # noqa: N802
            return self.acked

        def getActiveData(self):    # noqa: N802
            return self if self.at else None

        def getTimestamp(self):     # noqa: N802
            return self.at

    class System:
        class date:                 # noqa: N801
            clock = 10 ** 12
            now = staticmethod(lambda: None)
            toMillis = staticmethod(lambda _: System.date.clock)        # noqa: N815
            fromMillis = staticmethod(lambda t: t)                      # noqa: N815
            format = staticmethod(lambda t, _: f"t{t}")

        class alarm:                # noqa: N801
            @staticmethod
            def queryStatus(state):     # noqa: N802
                asked.append(state)
                return [Event("prov:default:/tag:Plant/Tank 1/Level:/alm:High"), Event("prov:default:/tag:Plant/Tank 1/Temp:/alm:Hi", "Critical", True, 5),
                        Event("prov:default:/tag:Plant/Tank 10/Level:/alm:Low", "Critical", False, 7), Event("prov:Edge:/tag:Plant/Tank 1/Level:/alm:x", "Diagnostic")]

    world = {"system": System, "unicode": str}
    exec(code, world)
    status = world["status"]
    assert [status(p)["count"] for p in ("[default]Plant/Tank 1", "[default]plant/TANK 10", "[default]Plant", "[Edge]Plant", "[default]Tank", "", None)
            ] == [2, 1, 3, 1, 0, 0, 0]
    assert status("[default]Plant/Tank 1") == {"count": 2, "priority": 4, "unacked": 1}
    assert status("[default]Plant/Tank 1|[Edge]Plant") == {"count": 3, "priority": 4, "unacked": 2}
    assert world["priority"]("[default]Plant/Tank 1/Level") == 3 and world["priority"]("[Edge]Plant") == 1
    top = world["banner"]()     # unacknowledged goes before acknowledged
    assert (top["what"], top["time"], top["critical"], top["high"], top["low"], top["count"]) == ("Plant / Tank 10 / Level: Low", "t7", 2, 1, 1, 4)
    assert len(asked) == 1
    System.date.clock += 2000
    status("[default]Plant")
    assert len(asked) == 2


def test_drawings_are_named_after_the_equipment(index):
    pr, url, *_ = draw(BLEND, index)
    drawing = next(v for k, v in pr.views.items() if "/Screens/" in k)["root"]["children"][0]
    names = [c["meta"]["name"] for c in drawing["children"]]
    assert drawing["meta"]["name"] == "Drawing" and names[0] == "Pipes" and {"Sugar Tank", "Transfer Pump"} <= set(names)
    pump = next(c for c in drawing["children"] if c["meta"]["name"] == "Transfer Pump")
    assert [c["meta"]["name"] for c in pump["children"]] == ["Symbol", "Name", "State", "Speed", "Current", "Alarm"]
    pipes = [e["name"] for e in drawing["children"][0]["props"]["elements"]]
    assert "Sugar Tank to Transfer Pump" in pipes and "Sugar Tank to Transfer Pump arrow" in pipes and len(pipes) == len(set(pipes))
    assert pr.ids[pr.pages[url]["viewPath"]]["Sugar Tank"] == "sugar"     # the studio still knows which item was clicked


def test_a_tank_never_says_it_runs(index):
    layout = {p["id"]: p for p in draw({"title": "T", "items": [
        {"id": "t", "kind": "tank", "tag": J + "Blending/Sugar Tank"}, {"id": "h", "kind": "exchanger", "tag": J + "Pasteurizing/Pasteurizer 1"}]}, index)[3]}
    assert "state" not in layout["t"]["shows"]      # its Inlet Open belongs to a valve
    assert layout["h"]["shows"]["state"].endswith("Feed Pump/Running")
    pr = draw({"title": "T", "items": [{"id": "h", "kind": "exchanger", "tag": J + "Pasteurizing/Pasteurizer 1"}]}, index)[0]
    assert '"Feed Pump running"' in json.dumps(pr.views["Gwbkit/Screens/T"])
