import json
import sqlite3
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest

from gwbkit import samples  # noqa: E402

from gwbkit.checks import run  # noqa: E402
from gwbkit.cli import main  # noqa: E402
from gwbkit.loader import LoadError, load  # noqa: E402
from gwbkit.udt import resolve  # noqa: E402


def check(site, tmp_path, **kw):
    path = tmp_path / "s.gwbk"
    samples.write(site, path)
    return run(load(str(path), **kw))


def by_rule(findings, rule):
    return [f for f in findings if f.rule == rule]


def test_clean_sample_has_no_findings(tmp_path):
    assert check(samples.clean(), tmp_path) == []


@pytest.mark.parametrize("rule,where", [
    ("DEV001", "Line1, Line2"), ("DEV002", "Labeler"), ("DEV003", "Labeler"), ("OPC001", "Filler 4"),
    ("HIS001", "Filler/Torque Log"),
    ("OPC002", "Flow Meter 1/Total"),
    ("UDT001", "Palletizer 1"), ("UDT002", "Filler"), ("UDT003", "Chiller"), ("UDT004", "Filler"),
    ("UDT005", "Filler 5"), ("UDT006", "Chiller 1"), ("UDT007", "Filler 2/Speed"),
])
def test_each_planted_problem_is_found_once(rule, where, tmp_path):
    hits = by_rule(check(samples.broken(), tmp_path), rule)
    assert len(hits) == 1
    assert where in hits[0].where


@pytest.mark.parametrize("template,expected", [
    ("HR{Base}", "HR98"), ("HR{Base+1}", "HR99"), ("HR{Base+0|000}", "HR098"), ("HR{Base|0000}", "HR0098"),
    ("HR{(Base+2)*3}", "HR300"), ("{Name With Space}", "x"), ("HR{Nope}", "HR{Nope}"),
    ("HR{Base+Nope}", "HR{Base+Nope}"), ("HR{Base/0}", "HR{Base/0}"),
])
def test_resolve(template, expected):
    assert resolve(template, {"Base": 98, "Name With Space": "x"}) == expected


def test_resolve_does_not_run_code():
    s = "{__import__('os').getcwd()}"
    assert resolve(s, {"Base": 1}) == s


def test_nested_and_inherited_udts(tmp_path):
    site = samples.clean()
    site["types"] += [
        {"name": "BigFiller", "tagType": "UdtType", "typeId": "Filler", "tags": []},
        {"name": "Cell", "tagType": "UdtType", "parameters": {"Dev": samples.param("Line2")}, "tags": [
            {"name": "F", "tagType": "UdtInstance", "typeId": "BigFiller", "parameters": {
                "Device": {"dataType": "String", "value": samples.bound("{Dev}")},
                "Unit": samples.param(7, "Integer")}}]},
    ]
    site["tags"] += [samples.instance("Cell A", "Cell"), samples.instance("Cell B", "Cell", Dev="Ghost")]
    findings = check(site, tmp_path)
    assert [f.rule for f in findings] == ["OPC001"]
    assert "Ghost" in findings[0].message and "Cell B" in findings[0].where


def test_circular_udts_do_not_hang(tmp_path):
    site = samples.clean()
    site["types"].append({"name": "Loop", "tagType": "UdtType", "typeId": "Loop", "tags": [
        {"name": "x", "tagType": "UdtInstance", "typeId": "Loop"}]})
    site["tags"].append(samples.instance("L", "Loop"))
    assert check(site, tmp_path) == []


def test_other_opc_servers_are_not_matched_to_devices(tmp_path):
    site = samples.clean()
    site["tags"].append({"name": "T", "tagType": "AtomicTag", "valueSource": "opc", "opcServer": "Remote",
                         "opcItemPath": "ns=1;s=[Elsewhere]HR1"})
    assert check(site, tmp_path) == []


def _rewrite(path, changes):
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files.update({k: json.dumps(v).encode() for k, v in changes.items()})
    with zipfile.ZipFile(path, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)


DEV = "com.inductiveautomation.opcua/device"


def test_disabled_device(tmp_path):
    p = tmp_path / "s.gwbk"
    samples.write(samples.clean(), p)
    _rewrite(p, {f"config/resources/core/{DEV}/Line2/resource.json": {"attributes": {"enabled": False}}})
    findings = run(load(str(p)))
    assert [(f.rule, f.level) for f in findings] == [("OPC001", "warning")]


def test_deployment_mode_overrides_core(tmp_path):
    p = tmp_path / "s.gwbk"
    samples.write(samples.clean(), p)
    _rewrite(p, {f"config/resources/test/{DEV}/Line2/config.json": samples.modbus("192.0.2.11")})
    assert run(load(str(p))) == []
    assert "test" in load(str(p)).notes[0]
    assert [f.rule for f in run(load(str(p), "test"))] == ["DEV001"]
    with pytest.raises(LoadError):
        load(str(p), "nope")


def test_folder_input(tmp_path):
    p = tmp_path / "s.gwbk"
    samples.write(samples.broken(), p)
    with zipfile.ZipFile(p) as z:
        z.extractall(tmp_path / "data")
    assert len(run(load(str(tmp_path / "data")))) == len(run(load(str(p))))


def test_tag_export(tmp_path):
    site = samples.broken()
    doc = {"name": "", "tagType": "Provider", "tags": [
        {"name": "_types_", "tagType": "Folder", "tags": site["types"]}, *site["tags"]]}
    p = tmp_path / "tags.json"
    p.write_text(json.dumps(doc))
    rules = {f.rule for f in run(load(str(p)))}
    assert rules == {"HIS001", "OPC002", "UDT001", "UDT002", "UDT003", "UDT004", "UDT005", "UDT006", "UDT007"}


def test_exit_codes_and_json(tmp_path, capsys):
    good, bad, old, junk = (tmp_path / n for n in ("good.gwbk", "bad.gwbk", "old.gwbk", "junk.gwbk"))
    samples.write(samples.clean(), good)
    samples.write(samples.broken(), bad)
    with closing(sqlite3.connect(tmp_path / "old.idb")) as db:      # real, but without the tables 8.0 brought in
        db.execute("create table SQLTAG (NAME text)")
        db.commit()
    damaged = tmp_path / "damaged.gwbk"
    for path, data in ((old, (tmp_path / "old.idb").read_bytes()), (damaged, b"not a database at all" * 100)):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("db_backup_sqlite.idb", data)
    junk.write_bytes(b"\xff\x00nope")
    assert main(["check", str(good)]) == 0
    assert main(["check", str(bad)]) == 1
    assert main(["check", str(bad), "--fail-on", "never"]) == 0
    capsys.readouterr()
    main(["check", str(bad), "--format", "json", "--min-level", "error"])
    out = json.loads(capsys.readouterr().out)
    assert {f["level"] for f in out["findings"]} == {"error"}
    assert main(["check", str(old)]) == 2
    assert "Ignition 8.0" in capsys.readouterr().err
    assert main(["check", str(damaged)]) == 2
    assert "can't read the config database" in capsys.readouterr().err
    assert main(["check", str(junk)]) == 2
    assert main(["check", str(tmp_path / "missing.gwbk")]) == 2


# Ignition 8.1 keeps its config in SQLite. The table layout below is copied from a real 8.1.57 backup.

def old_gateway(tmp_path, site, name="old.gwbk"):
    import sqlite3
    f = tmp_path / "config.idb"
    f.unlink(missing_ok=True)
    db = sqlite3.connect(f)
    db.executescript("""
        create table TAGPROVIDERSETTINGS (TAGPROVIDERSETTINGS_ID numeric, NAME varchar, ENABLED integer);
        create table TAGCONFIG (ID varchar, PROVIDERID numeric, FOLDERID varchar, CFG varchar, RANK integer, NAME varchar);
        create table DEVICESETTINGS (DEVICESETTINGS_ID numeric, NAME varchar, TYPE varchar, DESCRIPTION varchar, ENABLED integer);
        create table MODBUSTCPDRIVERSETTINGS (DEVICESETTINGSID numeric, HOSTNAME varchar, PORT integer, REVERSEWORDORDER integer,
            ZEROBASEDADDRESSING2 integer, ZEROBASEDADDRESSING integer, SPANGAPS integer);
        insert into TAGPROVIDERSETTINGS values (0, 'default', 1);
        insert into TAGCONFIG values ('g', 1, null, '{"name": "Gateway", "tagType": "Folder"}', 1, 'Gateway');""")
    count = iter(range(10 ** 6))

    def add(node, parent):
        key = f"id{next(count)}"
        own = {k: v for k, v in node.items() if k != "tags"}
        db.execute("insert into TAGCONFIG values (?, 0, ?, ?, 1, ?)", (key, parent, json.dumps(own), node["name"]))
        for child in node.get("tags", []):
            add(child, key)

    for t in site["types"]:
        add(t, "_types_")
    for t in site["tags"]:
        add(t, None)
    for i, (n, d) in enumerate(site["devices"].items()):
        s = d["settings"]
        db.execute("insert into DEVICESETTINGS values (?, ?, 'ModbusTcp', '', 1)", (i, n))
        db.execute("insert into MODBUSTCPDRIVERSETTINGS values (?, ?, ?, ?, ?, 0, 1)", (
            i, s["connectivity"]["hostname"], s["connectivity"]["port"], s["advanced"]["reverseWordOrder"],
            s["advanced"]["zeroBasedAddressing"]))
    db.commit()
    db.close()
    out = tmp_path / name
    with zipfile.ZipFile(out, "w") as z:
        z.write(f, "db_backup_sqlite.idb")
    return out


@pytest.mark.parametrize("site", [samples.clean, samples.broken, samples.demo])
def test_an_81_backup_gives_the_same_answers_as_83(tmp_path, site):
    samples.write(site(), tmp_path / "new.gwbk")
    old, new = load(str(old_gateway(tmp_path, site()))), load(str(tmp_path / "new.gwbk"))
    say = lambda b: [(f.rule, f.where, f.message) for f in run(b)]      # noqa: E731
    assert say(old) == say(new)
    assert old.providers["default"].types == new.providers["default"].types
    assert load(str(tmp_path / "config.idb")).devices == old.devices       # the database on its own works too


def test_81_leaves_no_copy_behind(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    (tmp_path / "temp").mkdir()
    load(str(old_gateway(tmp_path, samples.clean())))
    (tmp_path / "bad.idb").write_bytes(b"SQLite format 3\x00" + b"junk" * 500)
    with pytest.raises(LoadError):
        load(str(tmp_path / "bad.idb"))
    assert list((tmp_path / "temp").iterdir()) == []


def test_tag_exports_point_at_the_real_provider(tmp_path):
    f = tmp_path / "tags.json"
    f.write_text(json.dumps(samples.memory_tags()), encoding="utf-8")
    from gwbkit import pages
    def paths(**kw):        # noqa: E306
        return {i.full.split("/")[0] for i in pages.build(load(str(f), **kw)).items}
    assert paths() == {"[default]Juice Plant"}
    assert paths(base="[Edge]") == {"[Edge]Juice Plant"}
    assert paths(base="[Edge]Site 4/") == {"[Edge]Site 4"}


def test_damaged_files_never_crash(tmp_path):
    """Whatever is wrong with a file, it either works or gives one plain message."""
    import copy
    import random
    from gwbkit import diff, docs, l5x, pages, sim
    r = random.Random(7)
    junk = [None, 0, True, 1e30, "", "{X", [], {}, [None], {"a": 1}, {"bindType": "parameter"}]

    def spots(node, out):
        if isinstance(node, (dict, list)):
            for k in (node if isinstance(node, dict) else range(len(node))):
                out.append((node, k))
                spots(node[k], out)
        return out

    for _ in range(150):
        site = copy.deepcopy(r.choice([samples.demo, samples.broken, samples.clean])())
        for box, key in r.sample(spots([site["types"], site["tags"], site["devices"]], []), 5):
            if key in (box if isinstance(box, dict) else range(len(box))):
                box[key] = copy.deepcopy(r.choice(junk))
        samples.write(site, tmp_path / "x.gwbk")
        for use in (run, lambda b: pages.preview(pages.build(b)), lambda b: diff.compare(b, b), lambda b: sim.plan(b, 20000),
                    lambda b: docs.write(b, run(b), str(tmp_path / "docs"), "t")):
            try:
                use(load(str(tmp_path / "x.gwbk")))
            except LoadError:
                pass
    whole = (Path(__file__).parents[1] / "examples" / "bottling-line.L5X").read_bytes()
    for _ in range(150):
        data = bytearray(whole)
        for _ in range(3):
            at = r.randrange(len(data))
            data[at:at + r.randint(1, 30)] = bytes(r.randrange(256) for _ in range(r.randint(0, 3)))
        (tmp_path / "x.L5X").write_bytes(data)
        try:
            l5x.convert(str(tmp_path / "x.L5X"))
        except LoadError:
            pass
