"""The checks. Each one is a function that yields findings; see README for the list."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .loader import Backup, Provider, walk
from .modbus import parse
from .udt import (BUILTINS, OpcTag, chain, expand, find_type, is_binding, members_of,
                  opc_tag, params_of, refs, text)

LEVELS = {"info": 0, "warning": 1, "error": 2}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
DEVICE_REF = re.compile(r"^(?:ns=\d+;s=)?\[([^\]]+)\]")
UNIT_REF = re.compile(r"\]([^.\]]+)\.[A-Za-z]+[\d{]")
INTERNAL_SERVER = "Ignition OPC UA Server"


@dataclass
class Finding:
    rule: str
    level: str
    where: str
    message: str
    fix: str

    def as_dict(self) -> Dict[str, str]:
        return asdict(self)


@dataclass
class Instance:
    provider: Provider
    path: str
    node: dict
    type_path: Optional[str]
    tags: List[OpcTag]


def run(backup: Backup) -> List[Finding]:
    instances, loose = _collect(backup)
    findings: List[Finding] = []
    findings += duplicate_endpoints(backup)
    findings += placeholder_hosts(backup)
    findings += device_references(backup, instances, loose)
    findings += overlapping_registers(backup, instances, loose)
    findings += history_without_provider(backup)
    findings += missing_types(backup, instances)
    findings += undefined_parameters(backup)
    findings += literal_braces(backup)
    findings += hardcoded_members(backup)
    findings += unknown_instance_parameters(instances)
    findings += identical_instances(instances)
    findings += source_overrides(instances)
    return sorted(findings, key=lambda f: (-LEVELS[f.level], f.rule, f.where))


def _collect(backup: Backup) -> Tuple[List[Instance], List[OpcTag]]:
    instances, loose = [], []
    for p in backup.providers.values():
        for folder, root in p.tags:
            for path, node in walk(folder, root):
                full = f"[{p.name}]{path}"
                if node.get("tagType") == "UdtInstance":
                    instances.append(Instance(p, full, node, find_type(p, node.get("typeId")),
                                              list(expand(p, full, node))))
                else:
                    tag = opc_tag(full, node)
                    if tag:
                        loose.append(tag)
    return instances, loose


def duplicate_endpoints(backup: Backup) -> Iterator[Finding]:
    """DEV001: enabled devices that connect to the same place."""
    groups: Dict[Any, List[str]] = defaultdict(list)
    for d in backup.devices.values():
        if not d.enabled or not d.host or d.host.lower() in LOCAL_HOSTS:
            continue
        if d.is_modbus:
            key = ("modbus", d.host.lower(), d.port)
        else:
            # Other drivers can share an address (e.g. different slots), so only flag exact copies.
            key = (d.driver, json.dumps(d.settings, sort_keys=True), None)
        groups[key].append(d.name)
    for key, names in groups.items():
        if len(names) < 2:
            continue
        d = backup.devices[names[0]]
        at = f"{d.host}:{d.port}" if d.port else str(d.host)
        yield Finding(
            "DEV001", "error" if d.is_modbus else "warning", ", ".join(sorted(names)),
            f"{len(names)} enabled devices all connect to {at}",
            "Correct the address. If it's a Modbus gateway, use one device and a unit ID per tag path."
            if d.is_modbus else "Check whether one of them is a leftover copy.",
        )


def placeholder_hosts(backup: Backup) -> Iterator[Finding]:
    """DEV002: enabled devices with no address, or pointed at the gateway itself."""
    for d in backup.devices.values():
        if d.enabled and d.host is not None and (not d.host.strip() or d.host.lower() in LOCAL_HOSTS):
            shown = d.host.strip() or "blank"
            yield Finding("DEV002", "warning", d.name, f"Hostname is {shown}",
                          "Set the real address, unless this is meant to use a local simulator.")


def device_references(backup: Backup, instances: List[Instance], loose: List[OpcTag]) -> Iterator[Finding]:
    """OPC001 and DEV003: tags pointing at missing or disabled devices, and unused devices."""
    if not backup.has_devices:
        return
    used = set()
    bad: Dict[Tuple[str, str], List[str]] = defaultdict(list)
    owners = [(i.path, t) for i in instances for t in i.tags] + [(t.path, t) for t in loose]
    for owner, tag in owners:
        m = DEVICE_REF.match(tag.item)
        if not m or "{" in m.group(1) or tag.server not in ("", INTERNAL_SERVER):
            continue
        name = m.group(1)
        used.add(name)
        device = backup.devices.get(name)
        if device is None:
            bad[(name, "missing")].append(owner)
        elif not device.enabled:
            bad[(name, "disabled")].append(owner)
    for (name, why), paths in bad.items():
        unique = sorted(set(paths))
        where = unique[0] + (f" and {len(unique) - 1} more" if len(unique) > 1 else "")
        if why == "missing":
            yield Finding("OPC001", "error", where, f'OPC path uses device "{name}", which does not exist',
                          "Fix the device name in the tag or parameter, or add the device.")
        else:
            yield Finding("OPC001", "warning", where, f'OPC path uses device "{name}", which is disabled',
                          "Enable the device, or disable the tags that need it.")
    for d in backup.devices.values():
        if d.enabled and d.name not in used:
            yield Finding("DEV003", "info", d.name, "No tag uses this device",
                          "Remove it if it's a leftover. Scripts that read it directly aren't visible here.")


def overlapping_registers(backup: Backup, instances: List[Instance], loose: List[OpcTag]) -> Iterator[Finding]:
    """OPC002: a 32 or 64 bit value that starts partway through another one."""
    spans: Dict[Any, Dict[Tuple[int, int], str]] = defaultdict(dict)
    for tag in [t for i in instances for t in i.tags] + loose:
        m = DEVICE_REF.match(tag.item)
        if not m or tag.server not in ("", INTERNAL_SERVER):
            continue
        device = backup.devices.get(m.group(1))
        if device is not None and not device.is_modbus:
            continue
        a = parse(tag.item[m.end():])
        if a and a.count > 1 and a.kind != "S":
            spans[(m.group(1), a.unit, a.area)].setdefault((a.number, a.count), tag.path)
    for (device, unit, area), used in spans.items():
        ordered = sorted(used)
        for (n, count), (n2, count2) in zip(ordered, ordered[1:]):
            if n < n2 < n + count:
                where = f"{device}, unit {unit}" if unit is not None else device
                yield Finding("OPC002", "warning", used[(n2, count2)],
                              f"{area}{n2} starts inside the value at {area}{n} ({where}), which {used[(n, count)]} reads",
                              "One of the two addresses is probably off by one.")


def history_without_provider(backup: Backup) -> Iterator[Finding]:
    """HIS001: history is on but there's nowhere to store it. The gateway logs an error and records nothing."""
    for p in backup.providers.values():
        places = [(f"[{p.name}]_types_/{t}", list(members_of(n))) for t, n in p.types.items()]
        places += [(f"[{p.name}]{path}", [("", node)]) for folder, root in p.tags for path, node in walk(folder, root)]
        for where, members in places:
            hits = [rel for rel, m in members if m.get("historyEnabled") is True and not text(m.get("historyProvider"))]
            if hits:
                more = f" and {len(hits) - 1} more" if len(hits) > 1 else ""
                yield Finding("HIS001", "error", where + (f"/{hits[0]}" if hits[0] else ""),
                              f"History is on but no history provider is chosen{more}, so nothing is recorded",
                              "Pick a history provider on the tag, or turn history off.")


def missing_types(backup: Backup, instances: List[Instance]) -> Iterator[Finding]:
    """UDT001: instances (or parents) whose definition isn't there."""
    for i in instances:
        if i.type_path is None:
            yield Finding("UDT001", "error", i.path, f'UDT definition "{i.node.get("typeId")}" was not found',
                          "Restore the definition, or include it in the export.")
    for p in backup.providers.values():
        for path, node in p.types.items():
            nested = [(f"{path}/{rel}", m) for rel, m in members_of(node)
                      if m.get("tagType") == "UdtInstance" and m.get("typeId")]
            for where, n in [(path, node)] * bool(node.get("typeId")) + nested:
                if find_type(p, n["typeId"]) is None:
                    yield Finding("UDT001", "error", f"[{p.name}]_types_/{where}",
                                  f'UDT definition "{n["typeId"]}" was not found',
                                  "Restore the definition, or include it in the export.")


def _defined(p: Provider, type_path: str) -> set:
    return {k for d in chain(p, type_path) for k in params_of(d)}


def undefined_parameters(backup: Backup) -> Iterator[Finding]:
    """UDT002: bindings that use a parameter the definition doesn't have."""
    for p in backup.providers.values():
        for type_path, node in p.types.items():
            known = _defined(p, type_path) | BUILTINS
            missing: Dict[str, List[str]] = defaultdict(list)
            for rel, member in members_of(node):
                if member.get("tagType") == "UdtInstance":
                    props = list(params_of(member).values())
                else:
                    props = [v for k, v in member.items() if k not in ("tags", "parameters")]
                for prop in props:
                    if is_binding(prop) and str(prop.get("bindType", "")).lower() == "parameter":
                        for ref in refs(str(prop["binding"]), known):
                            if ref not in known and rel not in missing[ref]:
                                missing[ref].append(rel)
            for ref, members in missing.items():
                close = next((k for k in known if k.lower() == ref.lower()), None)
                used = f"used by {members[0]}" + (f" and {len(members) - 1} more" if len(members) > 1 else "")
                where = f"[{p.name}]_types_/{type_path}"
                if close:
                    yield Finding("UDT002", "error", where,
                                  f"{{{ref}}} doesn't match the parameter {{{close}}} ({used})",
                                  "The names differ only in upper and lower case. Make them the same.")
                else:
                    yield Finding("UDT002", "error", where, f"{{{ref}}} is not a parameter of this UDT ({used})",
                                  "Add the parameter, or fix the name in the binding.")


def literal_braces(backup: Backup) -> Iterator[Finding]:
    """UDT003: {Param} typed as plain text, so it never gets filled in."""
    for p in backup.providers.values():
        for type_path, node in p.types.items():
            hits = [rel for rel, m in members_of(node)
                    if isinstance(m.get("opcItemPath"), str) and refs(m["opcItemPath"])]
            if hits:
                more = f" and {len(hits) - 1} more" if len(hits) > 1 else ""
                yield Finding("UDT003", "error", f"[{p.name}]_types_/{type_path}",
                              f"OPC path has a {{parameter}} saved as plain text ({hits[0]}{more})",
                              "Change the OPC item path to a parameter binding.")


def hardcoded_members(backup: Backup) -> Iterator[Finding]:
    """UDT004: a few members have a fixed device or unit ID while the rest use a parameter."""
    for p in backup.providers.values():
        for type_path, node in p.types.items():
            for label, pattern in (("device", DEVICE_REF), ("unit ID", UNIT_REF)):
                fixed, bound = [], 0
                for rel, m in members_of(node):
                    hit = pattern.search(text(m.get("opcItemPath")) or "")
                    if not hit:
                        continue
                    if "{" in hit.group(1):
                        bound += 1
                    else:
                        fixed.append((rel, hit.group(1)))
                if fixed and bound:
                    rel, value = fixed[0]
                    more = f" and {len(fixed) - 1} more" if len(fixed) > 1 else ""
                    yield Finding("UDT004", "warning", f"[{p.name}]_types_/{type_path}",
                                  f'{rel}{more} has {label} "{value}" typed in, '
                                  f"but {bound} other member(s) use a parameter",
                                  "Use the parameter here too, or every instance will read the same place.")


def unknown_instance_parameters(instances: List[Instance]) -> Iterator[Finding]:
    """UDT005: an instance sets a parameter its definition doesn't have."""
    for i in instances:
        if i.type_path is None:
            continue
        for name in params_of(i.node):
            if name not in _defined(i.provider, i.type_path):
                yield Finding("UDT005", "warning", i.path,
                              f'Sets parameter "{name}", which its definition does not have',
                              "The value has no effect on the definition's tags. Check for a renamed parameter.")


def identical_instances(instances: List[Instance]) -> Iterator[Finding]:
    """UDT006: two instances of a UDT that read exactly the same addresses."""
    groups: Dict[Any, List[Instance]] = defaultdict(list)
    for i in instances:
        items = frozenset((t.server, t.item) for t in i.tags if "{" not in t.item)
        if i.type_path and items:
            groups[(i.provider.name, i.type_path, items)].append(i)
    for (_, type_path, _), same in groups.items():
        if len(same) > 1:
            example = next(t.item for t in same[0].tags if "{" not in t.item)
            yield Finding("UDT006", "warning", ", ".join(i.path for i in same),
                          f"{len(same)} instances of {type_path} read the same addresses, for example {example}",
                          "Usually a copied instance whose device or unit ID was never changed.")


def source_overrides(instances: List[Instance]) -> Iterator[Finding]:
    """UDT007: an OPC member switched to another source, or holding a typed in value, on one instance."""
    for i in instances:
        if i.type_path is None:
            continue
        base = {rel: m for d in chain(i.provider, i.type_path) for rel, m in members_of(d)}
        for rel, override in members_of(i.node):
            original = base.get(rel)
            if original is None or not text(original.get("opcItemPath")) or original.get("valueSource", "opc") != "opc":
                continue
            source = override.get("valueSource", "opc")
            if source != "opc":
                yield Finding("UDT007", "warning", f"{i.path}/{rel}",
                              f"Reads from OPC in the definition, but this instance overrides it to {source}",
                              "Remove the override if it was only for testing or simulation.")
            elif "value" in override:
                yield Finding("UDT007", "info", f"{i.path}/{rel}",
                              "Still reads from OPC, but this instance has a typed in value saved as an override",
                              "Remove the override if it was only for testing or simulation.")
