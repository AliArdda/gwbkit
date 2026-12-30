"""Work out what a UDT instance really points at, the way the gateway would."""

from __future__ import annotations

import ast
import operator
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from .loader import Provider, children, join

BUILTINS = {
    "InstanceName", "ParentInstanceName", "RootInstanceName",
    "PathToParentFolder", "PathToTag", "TagName",
}
REF_RE = re.compile(r"\{([^{}]+)\}")
WORD_RE = re.compile(r"[^\W\d]\w*")
MAX_DEPTH = 20
OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Mod: operator.mod,
}


def text(prop: Any) -> Optional[str]:
    """The text of a property that is either a plain value or a parameter binding."""
    if isinstance(prop, dict):
        prop = prop.get("binding", prop.get("value"))
    return None if prop is None else str(prop)


def is_binding(prop: Any) -> bool:
    return isinstance(prop, dict) and "binding" in prop


def params_of(node: dict) -> Dict[str, Any]:
    raw = node.get("parameters")
    if not isinstance(raw, dict):
        return {}
    return {k: v.get("value") if isinstance(v, dict) and "value" in v else v for k, v in raw.items()}


def refs(template: str, known: Set[str] = frozenset()) -> List[str]:
    """Parameter names used in a binding such as "[{Dev}]{Unit}.HR{Base+1|000}"."""
    out: List[str] = []
    for body in REF_RE.findall(template):
        expr = body.split("|", 1)[0].strip()
        if expr in known:
            out.append(expr)
            continue
        for name in sorted((k for k in known if " " in k), key=len, reverse=True):
            if name in expr:
                out.append(name)
                expr = expr.replace(name, "0")
        out += WORD_RE.findall(expr)
    return out


def _calc(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _calc(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](_calc(node.left), _calc(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_calc(node.operand)
    raise ValueError("unsupported expression")


def _format(value: float, pattern: Optional[str]) -> str:
    s = str(int(value)) if float(value).is_integer() else str(value)
    if pattern and set(pattern) <= set("#0"):
        sign, digits = ("-", s[1:]) if s.startswith("-") else ("", s)
        s = sign + digits.zfill(pattern.count("0"))
    return s


def resolve(template: str, scope: Dict[str, Any]) -> str:
    """Fill in parameters. Anything that can't be worked out keeps its braces."""

    def sub(m: "re.Match[str]") -> str:
        expr, _, pattern = m.group(1).partition("|")
        expr = expr.strip()
        value = scope.get(expr)
        if value is None:
            for name in sorted(scope, key=len, reverse=True):
                if scope[name] is not None:
                    expr = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", lambda _: str(scope[name]), expr)
        else:
            expr = str(value)
            if not pattern:
                return expr
        try:
            return _format(_calc(ast.parse(expr, mode="eval")), pattern or None)
        except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, RecursionError):
            return expr if value is not None else m.group(0)

    return REF_RE.sub(sub, template)


def find_type(provider: Provider, type_id: Any) -> Optional[str]:
    if not isinstance(type_id, str):
        return None
    t = re.sub(r"^\[[^\]]*\]", "", type_id)
    t = t[len("_types_/"):] if t.startswith("_types_/") else t
    return t if t in provider.types else None


def chain(provider: Provider, type_path: Optional[str]) -> List[dict]:
    """A definition and its parents, parent first."""
    out: List[dict] = []
    seen: Set[str] = set()
    while type_path and type_path not in seen:
        seen.add(type_path)
        node = provider.types[type_path]
        out.insert(0, node)
        type_path = find_type(provider, node.get("typeId"))
    return out


def merge(base: List[dict], extra: List[dict]) -> List[dict]:
    out = {str(n.get("name")): n for n in base}
    for n in extra:
        name = str(n.get("name"))
        old = out.get(name)
        if old is None:
            out[name] = n
            continue
        new = {**old, **n}
        if "tags" in old or "tags" in n:
            new["tags"] = merge(children(old), children(n))
        if isinstance(old.get("parameters"), dict) and isinstance(n.get("parameters"), dict):
            new["parameters"] = {**old["parameters"], **n["parameters"]}
        out[name] = new
    return list(out.values())


@dataclass
class OpcTag:
    path: str
    server: str
    item: str


def expand(provider: Provider, path: str, inst: dict,
           outer: Optional[Dict[str, Any]] = None, depth: int = 0) -> Iterator[OpcTag]:
    """Every OPC tag inside an instance, with its parameters filled in."""
    if depth > MAX_DEPTH:
        return
    outer = outer or {}
    name = str(inst.get("name", ""))
    raw: Dict[str, Any] = {}
    members: List[dict] = []
    for d in chain(provider, find_type(provider, inst.get("typeId"))):
        raw.update(params_of(d))
        members = merge(members, children(d))
    own = params_of(inst)
    members = merge(members, children(inst))
    builtin = {
        "InstanceName": name,
        "ParentInstanceName": outer.get("InstanceName"),
        "RootInstanceName": outer.get("RootInstanceName", name),
    }
    scope: Dict[str, Any] = {**{k: v for k, v in outer.items() if k not in BUILTINS}}
    for key, value in {**raw, **own}.items():
        if is_binding(value):
            value = resolve(str(value["binding"]), {**outer, **builtin})
        scope[key] = value
    # A parameter's value may itself mention another parameter.
    for key, value in list(scope.items()):
        if isinstance(value, str) and "{" in value:
            scope[key] = resolve(value, {k: v for k, v in {**scope, **builtin}.items() if k != key})
    scope.update(builtin)
    yield from _members(provider, path, members, scope, depth)


def _members(provider: Provider, folder: str, nodes: List[dict],
             scope: Dict[str, Any], depth: int) -> Iterator[OpcTag]:
    for n in nodes:
        path = join(folder, str(n.get("name", "")))
        if n.get("tagType") == "UdtInstance":
            yield from expand(provider, path, n, scope, depth + 1)
        elif children(n):
            yield from _members(provider, path, children(n), scope, depth)
        else:
            tag = opc_tag(path, n, scope, folder)
            if tag:
                yield tag


def opc_tag(path: str, node: dict, scope: Optional[Dict[str, Any]] = None,
            folder: str = "") -> Optional[OpcTag]:
    item = text(node.get("opcItemPath"))
    if not item or node.get("valueSource", "opc") != "opc" or node.get("enabled") is False:
        return None
    server = text(node.get("opcServer")) or ""
    if scope is not None:
        full = {**scope, "TagName": node.get("name"), "PathToTag": path, "PathToParentFolder": folder}
        if is_binding(node.get("opcItemPath")):
            item = resolve(item, full)
        if is_binding(node.get("opcServer")):
            server = resolve(server, full)
    return OpcTag(path, server, item)


def members_of(node: dict, folder: str = "") -> Iterator[Tuple[str, dict]]:
    """Every member below a definition or instance, with its path relative to it."""
    for n in children(node):
        path = join(folder, str(n.get("name", "")))
        yield path, n
        yield from members_of(n, path)
