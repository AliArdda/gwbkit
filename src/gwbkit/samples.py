"""Made up plants for trying things out and for the tests.

Every name is invented, and every address is from 192.0.2.0/24, a range
reserved for documentation (RFC 5737).
"""

import copy
import json
import zipfile

from .modbus import device_settings

ROOT = "config/resources/core"
SERVER = "Ignition OPC UA Server"


def bound(text):
    return {"bindType": "parameter", "binding": text}


def member(name, path, **extra):
    return {"name": name, "tagType": "AtomicTag", "valueSource": "opc", "dataType": "Float4",
            "opcServer": SERVER, "opcItemPath": bound(path), **extra}


def param(value, kind="String"):
    return {"dataType": kind, "value": value}


def instance(name, type_id, tags=None, **params):
    node = {"name": name, "tagType": "UdtInstance", "typeId": type_id,
            "parameters": {k: param(v, "Integer" if isinstance(v, int) else "String") for k, v in params.items()}}
    if tags:
        node["tags"] = tags
    return node


def modbus(host, port=502):
    return {"profile": {"type": "ModbusTcp"}, "settings": device_settings({}, host, port)}


def clean():
    filler = {"name": "Filler", "tagType": "UdtType",
              "parameters": {"Device": param(""), "Unit": param(1, "Integer"), "Base": param(100, "Integer")},
              "tags": [member("Speed", "ns=1;s=[{Device}]{Unit}.HR{Base}"),
                       member("Level", "ns=1;s=[{Device}]{Unit}.HR{Base+1}"),
                       member("Bottle Count", "ns=1;s=[{Device}]{Unit}.HRUI{Base+2}")]}
    chiller = {"name": "Chiller", "tagType": "UdtType", "parameters": {"Device": param("")},
               "tags": [member("Supply Temp", "ns=1;s=[{Device}]IR10"),
                        member("Return Temp", "ns=1;s=[{Device}]IR11")]}
    return {
        "devices": {"Line1": modbus("192.0.2.11"), "Line2": modbus("192.0.2.12"), "Chiller1": modbus("192.0.2.21")},
        "types": [filler, chiller],
        "tags": [
            {"name": "Bottling", "tagType": "Folder", "tags": [
                instance("Filler 1", "Filler", Device="Line1", Unit=1),
                instance("Filler 2", "Filler", Device="Line1", Unit=2),
                instance("Filler 3", "Filler", Device="Line2", Unit=1)]},
            instance("Chiller 1", "Chiller", Device="Chiller1")],
    }


def broken():
    s = copy.deepcopy(clean())
    s["devices"]["Line2"] = modbus("192.0.2.11")                       # DEV001
    s["devices"]["Labeler"] = modbus("127.0.0.1")                      # DEV002, DEV003
    filler, chiller = s["types"]
    filler["tags"].append(member("Jam Alarm", "ns=1;s=[{Device}]{unit}.DI5"))        # UDT002
    filler["tags"].append(member("Torque Log", "ns=1;s=[{Device}]{Unit}.HR150", historyEnabled=True))   # HIS001
    filler["tags"].append(member("Cap Torque", "ns=1;s=[{Device}]1.HR140"))          # UDT004
    chiller["tags"].append({**member("Pressure", ""), "opcItemPath": "ns=1;s=[{Device}]IR12"})  # UDT003
    s["types"].append({"name": "Flow Meter", "tagType": "UdtType", "parameters": {"Device": param("")}, "tags": [
        member("Flow", "ns=1;s=[{Device}]200.HRF1"), member("Total", "ns=1;s=[{Device}]200.HRF2")]})
    s["tags"].append(instance("Flow Meter 1", "Flow Meter", Device="Line2"))         # OPC002
    fillers = s["tags"][0]["tags"]
    fillers.append(instance("Filler 4", "Filler", Device="Line9", Unit=1))           # OPC001
    fillers.append(instance("Filler 5", "Filler", Device="Line2", Unit=3, Station=5))  # UDT005
    fillers[1]["tags"] = [{"name": "Speed", "tagType": "AtomicTag", "valueSource": "memory", "value": 42}]  # UDT007
    s["tags"].append(instance("Chiller 2", "Chiller", Device="Chiller1"))            # UDT006
    s["tags"].append(instance("Palletizer 1", "Palletizer", Device="Line1"))         # UDT001
    return s


def write(site, path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, config in site["devices"].items():
            folder = f"{ROOT}/com.inductiveautomation.opcua/device/{name}"
            z.writestr(f"{folder}/config.json", json.dumps(config, indent=2))
            z.writestr(f"{folder}/resource.json", json.dumps({"attributes": {"enabled": True}}))
        z.writestr(f"{ROOT}/ignition/tag-type-definition/default/udts.json", json.dumps(site["types"], indent=2))
        z.writestr(f"{ROOT}/ignition/tag-definition/default/tags.json", json.dumps(site["tags"], indent=2))


# A bigger one: a juice plant with areas, alarms and history

PATH = "ns=1;s=[{Device}]{Unit}."


def number(name, address, units, low, high, lo=None, hi=None, history=False, doc="", dtype="Float4", priority="Medium"):
    tag = {"name": name, "tagType": "AtomicTag", "valueSource": "opc", "dataType": dtype,
           "opcServer": "Ignition OPC UA Server", "opcItemPath": bound(PATH + address),
           "engUnit": units, "engLow": low, "engHigh": high}
    alarms = [{"name": n, "mode": m, "setpointA": v, "priority": priority}
              for n, m, v in (("High", "AboveValue", hi), ("Low", "BelowValue", lo)) if v is not None]
    if alarms:
        tag["alarms"] = alarms
    if history:
        tag.update(historyEnabled=True, historyProvider="Core Historian")
    if doc:
        tag["documentation"] = doc
    return tag


def status(name, address, alarm=None, doc=""):
    tag = {"name": name, "tagType": "AtomicTag", "valueSource": "opc", "dataType": "Boolean",
           "opcServer": "Ignition OPC UA Server", "opcItemPath": bound(PATH + address)}
    if alarm is not None:
        tag["alarms"] = [{"name": name, "mode": "Equality", "setpointA": 1.0 if alarm else 0.0, "priority": "High"}]
    if doc:
        tag["documentation"] = doc
    return tag


def udt(name, doc, tags):
    return {"name": name, "tagType": "UdtType", "documentation": doc, "tags": tags,
            "parameters": {"Device": param(""), "Unit": param(1, "Integer"), "Base": param(0, "Integer")}}


def folder(name, tags):
    return {"name": name, "tagType": "Folder", "tags": tags}


def motor(name):
    return {"name": name, "tagType": "UdtInstance", "typeId": "Motor", "parameters": {
        "Device": param(bound("{Device}")), "Unit": param(bound("{Unit}"), "Integer"),
        "Base": param(bound("{Base+40}"), "Integer")}}


TYPES = [
    udt("Motor", "Drive with speed and current", [
        status("Running", "DI{Base+1}"),
        status("Faulted", "DI{Base+2}", alarm=True, doc="Drive tripped. Reset at the drive"),
        number("Speed", "HRF{Base+1}", "Hz", 0, 60, hi=58, history=True, priority="Low"),
        number("Current", "HRF{Base+3}", "A", 0, 40, hi=32, doc="Average of the three phases")]),
    udt("Tank", "Storage or blend tank", [
        number("Level", "HRF{Base+1}", "%", 0, 100, lo=12, hi=88, history=True, priority="High", doc="Radar level at the top of the tank"),
        number("Temperature", "HRF{Base+3}", "\u00b0C", 0, 40, hi=9, history=True),
        number("Brix", "HRF{Base+5}", "\u00b0Bx", 0, 70),
        folder("Valves", [status("Inlet Open", "DI{Base+1}"), status("Outlet Open", "DI{Base+2}")]),
        status("High Level Switch", "DI{Base+3}", alarm=True)]),
    udt("Pasteurizer", "Plate heat exchanger with hold tube", [
        number("Hold Temperature", "HRF{Base+1}", "\u00b0C", 60, 100, lo=72, hi=92, history=True, priority="Critical", doc="End of the hold tube"),
        number("Flow", "HRF{Base+3}", "m\u00b3/h", 0, 30, lo=8, history=True),
        number("Hold Pressure", "HRF{Base+5}", "bar", 0, 10, lo=1.5, hi=8),
        status("Divert", "DI{Base+1}", alarm=True, doc="Product is going back to the balance tank"),
        status("Steam Valve Open", "DI{Base+2}"),
        motor("Feed Pump")]),
    udt("Filler", "Rotary filler", [
        number("Rate", "HRUS{Base+1}", "bpm", 0, 600, lo=180, history=True, dtype="Int4"),
        number("Bottle Count", "HRUI{Base+2}", "", 0, 0, dtype="Int8"),
        number("Bowl Level", "HRF{Base+4}", "%", 0, 100, lo=20, hi=85),
        status("Running", "DI{Base+1}"),
        status("Jam", "DI{Base+2}", alarm=True, doc="Bottle down at the infeed star"),
        motor("Main Drive")]),
    udt("Chiller", "Glycol chiller", [
        number("Supply Temperature", "IRF{Base+1}", "\u00b0C", -10, 20, hi=2, history=True),
        number("Return Temperature", "IRF{Base+3}", "\u00b0C", -10, 20),
        number("Suction Pressure", "IRF{Base+5}", "bar", 0, 12, lo=1.2),
        status("Compressor On", "DI{Base+1}"),
        status("Comms OK", "DI{Base+2}", alarm=False)]),
]

DEVICES = ["Receiving_PLC", "Blend_PLC", "Pasteurizer_PLC", "Bottling_PLC", "Utilities_PLC"]


def group(type_id, device, names, unit=1, step=100):
    return [instance(n, type_id, Device=device, Unit=unit, Base=i * step) for i, n in enumerate(names)]


def demo():
    return {
        "devices": {n: modbus(f"192.0.2.{10 + i}") for i, n in enumerate(DEVICES)},
        "types": TYPES,
        "tags": [folder("Juice Plant", [
            folder("Receiving", group("Tank", DEVICES[0], ["Raw Tank 1", "Raw Tank 2", "Raw Tank 3"])
                   + group("Motor", DEVICES[0], ["Unload Pump 1", "Unload Pump 2"], unit=2)),
            folder("Blending", group("Tank", DEVICES[1], ["Blend Tank A", "Blend Tank B", "Sugar Tank", "Water Tank"])
                   + group("Motor", DEVICES[1], ["Agitator A", "Agitator B", "Transfer Pump"], unit=2)),
            folder("Pasteurizing", group("Pasteurizer", DEVICES[2], ["Pasteurizer 1", "Pasteurizer 2"])
                   + group("Tank", DEVICES[2], ["Balance Tank"], unit=2)),
            folder("Bottling", group("Filler", DEVICES[3], ["Filler 1", "Filler 2", "Filler 3"])
                   + group("Motor", DEVICES[3], ["Infeed Conveyor", "Capper", "Labeler", "Case Packer"], unit=2)),
            folder("Utilities", group("Chiller", DEVICES[4], ["Chiller 1", "Chiller 2"])
                   + group("Motor", DEVICES[4], ["Glycol Pump 1", "Glycol Pump 2"], unit=2)),
        ])],
    }


def memory_tags():
    """The juice plant as a tag import with memory tags, so a test gateway needs no devices."""
    site = copy.deepcopy(demo())

    def soften(tags):
        for t in tags:
            if "opcItemPath" in t:
                low, high = t.get("engLow", 0), t.get("engHigh", 0)
                limits = {a["mode"]: a["setpointA"] for a in t.get("alarms", [])}
                bottom, top = limits.get("BelowValue", low), limits.get("AboveValue", high)
                if t["dataType"] == "Boolean":
                    value = limits.get("Equality") == 0.0 if "Equality" in limits else True
                else:
                    value = round(bottom + (top - bottom) * 0.6, 1) if high > low else 12000
                    value = int(value) if t["dataType"].startswith("Int") else value
                for key in ("opcItemPath", "opcServer", "historyEnabled", "historyProvider"):
                    t.pop(key, None)
                t.update(valueSource="memory", value=value)
            soften(t.get("tags", []))

    soften(site["types"])
    return {"name": "", "tagType": "Provider", "tags": [{"name": "_types_", "tagType": "Folder", "tags": site["types"]}] + site["tags"]}
