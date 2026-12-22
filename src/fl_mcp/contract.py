"""The public contract: the tool schemas a client sees and the messages between server and script.

`data/contract.json` is the frozen copy. `diff_contract` says for each difference what semantic
versioning asks for: `major` when something that worked stops working, `minor` when something is
added, `patch` when only text changed. docs/CONTRACT.md has the rules in words.

    python -m fl_mcp.contract                  compare the code with the frozen copy
    python -m fl_mcp.contract --update         freeze the code as it is (needs the version bump)
    python -m fl_mcp.contract --against FILE   compare the code with the contract of a release
"""

import argparse
import ast
import asyncio
import json
import sys
from collections.abc import Iterator
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

from fl_mcp import bridge
from fl_mcp.bridge import PROTOCOL_VERSION, compatible, parse_version

SCHEMA_VERSION = "1.0.0"
MAX_CHARS = 16250  # the always-on tools as JSON, about 4k tokens
LEVELS = ("none", "patch", "minor", "major")

# the value of each hint that a client may rely on to ask the user less; a hint that is left out
# means the other value (MCP specification)
_SAFE = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_FLOORS = ("minimum", "exclusiveMinimum", "minLength", "minItems")
_CEILINGS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems")


class Change(NamedTuple):
    level: str
    part: str  # "schema" or "protocol": each has a version of its own
    where: str
    what: str


class Diff(NamedTuple):
    changes: list[Change]

    def level(self, part: str | None = None) -> str:
        """The version step the changes ask for, for one part or for both."""
        found = [LEVELS.index(c.level) for c in self.changes if part in (None, c.part)]
        return LEVELS[max(found, default=0)]


# ---------------------------------------------------------------- comparing

_Found = Iterator[tuple[str, str, str]]


def diff_contract(baseline: dict[str, Any], current: dict[str, Any]) -> Diff:
    changes = [Change(lv, "schema", *rest) for lv, *rest in _schema(baseline, current)]
    changes += [Change(lv, "protocol", *rest) for lv, *rest in _protocol(baseline, current)]
    return Diff(changes)


def _names(old: Any, new: Any, where: str, noun: str) -> _Found:
    """A name that is gone breaks its users, a new one breaks nobody."""
    for name in old:
        if name not in new:
            yield "major", where, f"{noun} {name!r} removed"
    for name in new:
        if name not in old:
            yield "minor", where, f"{noun} {name!r} added"


def _limit(old: Any, new: Any, where: str, *, floor: bool = False) -> _Found:
    """A bound (None: no bound). Letting less through breaks callers, letting more through adds."""
    if old == new:
        return
    tighter = old is None or (new is not None and (new > old if floor else new < old))
    yield "major" if tighter else "minor", where, f"{old} -> {new}"


def _schema(old: dict[str, Any], new: dict[str, Any]) -> _Found:
    a, b = old["schema"], new["schema"]
    if a["max_chars"] != b["max_chars"]:
        level = "minor" if b["max_chars"] > a["max_chars"] else "patch"
        yield level, "max_chars", f"{a['max_chars']} -> {b['max_chars']}"
    yield from _names(a["tools"], b["tools"], "tools", "tool")
    for name, tool in a["tools"].items():
        if name in b["tools"]:
            yield from _tool(tool, b["tools"][name], name)


def _tool(old: dict[str, Any], new: dict[str, Any], where: str) -> _Found:
    if bool(old.get("optional")) != bool(new.get("optional")):
        yield (
            ("major", where, "no longer always on")
            if new.get("optional")
            else ("minor", where, "always on")
        )
    if old.get("description") != new.get("description"):
        yield "patch", where, "description"
    if old.get("outputSchema") != new.get("outputSchema"):
        level = "major" if "outputSchema" in old else "minor"
        yield level, where, "outputSchema"
    yield from _hints(old.get("annotations") or {}, new.get("annotations") or {}, where)
    a, b = old["inputSchema"], new["inputSchema"]
    for key in sorted((set(a) | set(b)) - {"properties", "required"}):
        if a.get(key) != b.get(key):
            yield "major", where, f"{key}: {a.get(key)} -> {b.get(key)}"
    was, now = a["properties"], b["properties"]
    needed, needs = a.get("required", []), b.get("required", [])
    for name in was:
        if name not in now:
            yield "major", f"{where}.{name}", "parameter removed"
            continue
        if (name in needed) != (name in needs):
            level, what = ("major", "required") if name in needs else ("minor", "optional")
            yield level, f"{where}.{name}", f"now {what}"
        yield from _value(was[name], now[name], f"{where}.{name}")
    for name in now:
        if name not in was and name in needs:
            yield "major", f"{where}.{name}", "required parameter added"
        elif name not in was:
            yield "minor", f"{where}.{name}", "optional parameter added"


def _hints(old: dict[str, Any], new: dict[str, Any], where: str) -> _Found:
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if key in _SAFE:
            safe = _SAFE[key]
            a, b = (safe if x == safe else not safe for x in (a, b))
            if a != b:
                yield "minor" if b == safe else "major", where, f"{key}: {a} -> {b}"
        elif a != b:
            yield "patch" if key == "title" else "major", where, f"{key}: {a} -> {b}"


def _value(old: dict[str, Any], new: dict[str, Any], where: str) -> _Found:
    """What one parameter takes: a value a caller sends today must still be taken, and leaving
    the parameter out must still mean the same."""
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        spot = f"{where} {key}"
        if key == "description":
            yield "patch", where, "description"
        elif key == "deprecated":
            yield "minor", where, "deprecated" if b else "no longer deprecated"
        elif key == "enum" and a and b:
            yield from _names(a, b, where, "value")
        elif key in ("enum", "type") and b is None:
            yield "minor", spot, f"{a} -> anything"
        elif key == "type" and (a, b) == ("integer", "number"):
            yield "minor", spot, "integer -> number"
        elif key in _FLOORS or key in _CEILINGS:
            yield from _limit(a, b, spot, floor=key in _FLOORS)
        elif key == "items" and a is not None and b is not None:
            yield from _value(a, b, f"{where}[]")
        else:
            yield "major", spot, f"{a} -> {b}"


def _protocol(old: dict[str, Any], new: dict[str, Any]) -> _Found:
    a, b = old["protocol"], new["protocol"]
    for part in ("frame", "files"):
        for key in sorted(set(a[part]) | set(b[part])):
            if a[part].get(key) != b[part].get(key):
                yield "major", f"{part}.{key}", f"{a[part].get(key)} -> {b[part].get(key)}"
    for key in sorted(set(a["limits"]) | set(b["limits"])):
        yield from _limit(a["limits"].get(key), b["limits"].get(key), f"limits.{key}")
    for part in ("request", "answer", "handshake"):
        yield from _names(a[part], b[part], part, "field")
    yield from _names(a["modules"], b["modules"], "modules", "module")
    yield from _names(a["ops"], b["ops"], "ops", "command")
    for name, op in a["ops"].items():
        if name in b["ops"]:
            yield from _op(op, b["ops"][name], f"ops.{name}")


def _op(old: dict[str, Any], new: dict[str, Any], where: str) -> _Found:
    needed, needs = old.get("needs", []), new.get("needs", [])
    yield from (("major", where, f"field {n!r} now required") for n in needs if n not in needed)
    yield from (("minor", where, f"field {n!r} now optional") for n in needed if n not in needs)
    yield from _names(old.get("reads", []), new.get("reads", []), where, "field")
    for part in ("words", "sets"):
        a, b = old.get(part, {}), new.get(part, {})
        for key in sorted(set(a) | set(b)):
            yield from _names(a.get(key, []), b.get(key, []), f"{where}.{key}", "value")


# ---------------------------------------------------------------- the code as it is


def live_contract() -> dict[str, Any]:
    script = _read_script()
    return {
        "schema": {"version": SCHEMA_VERSION, "max_chars": MAX_CHARS, "tools": _live_tools()},
        "protocol": {
            "version": PROTOCOL_VERSION,
            "frame": {
                "message": "control_change",
                "request_channel": bridge.REQ_CH + 1,
                "answer_channel": bridge.RES_CH + 1,
                "begin": bridge.BEGIN,
                "data": bridge.DATA,
                "sum_a": bridge.SUM_A,
                "sum_b": bridge.SUM_B,
                "sums_of_FL_MCP": list(bridge.sums(b"FL MCP")),
            },
            "limits": {"request": bridge.MAX_REQ, "answer": script.values["_MAX_OUT"]},
            "files": {
                "request": bridge.BOX_IN,
                "answer": bridge.BOX_OUT,
                "crc_of_FL_MCP": bridge.digest(b"FL MCP", "c"),
                "sums_of_FL_MCP": bridge.digest(b"FL MCP", "s"),
            },
            **script.surface(),
        },
    }


def _live_tools() -> dict[str, Any]:
    from mcp.server import MCPServer

    from fl_mcp import server

    async def listed(with_desk: bool) -> list[Any]:
        return await MCPServer("contract", tools=server._tools(with_desk, "full")).list_tools()

    always = {t.name for t in asyncio.run(listed(False))}
    tools = {}
    for tool in asyncio.run(listed(True)):
        row = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        name = row.pop("name")
        tools[name] = row if name in always else {"optional": True, **row}
    return tools


def schema_chars(contract: dict[str, Any]) -> int:
    """The size of the always-on tools as a client loads them."""
    tools = contract["schema"]["tools"].items()
    return len(json.dumps([{"name": n, **t} for n, t in tools if not t.get("optional")]))


class _Script:
    """The controller script's side of the protocol, read from its source: its imports exist only
    inside FL Studio."""

    def __init__(self, source: str) -> None:
        self.values: dict[str, Any] = {}
        self.tables: dict[str, dict[str, ast.expr]] = {}
        self.functions: dict[str, ast.FunctionDef] = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef):
                self.functions[node.name] = node
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
                pairs = zip(node.value.keys, node.value.values, strict=True)
                rows = {k.value: v for k, v in pairs if isinstance(k, ast.Constant)}
                self.tables[ast.unparse(node.targets[0])] = rows
            elif isinstance(node, ast.Assign):
                try:
                    value = ast.literal_eval(node.value)
                except ValueError:
                    continue
                target = node.targets[0]
                names = target.elts if isinstance(target, ast.Tuple) else [target]
                values = value if isinstance(target, ast.Tuple) else [value]
                self.values.update(zip(map(ast.unparse, names), values, strict=True))

    def surface(self) -> dict[str, Any]:
        ops = {name: self.request(fn.id) for name, fn in self.tables["_OPS"].items()}
        ops["box"], ops["again"] = self.request("_box_read"), {}
        kinds = {k: set(v.value for v in d.keys) for k, d in self.tables["_SETTERS"].items()}
        for node in ast.walk(self.functions["_op_set"]):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "props.pop":
                kinds["mixer"].add(node.args[0].value)
        ops["set"]["sets"] = {k: sorted(v) for k, v in kinds.items()}
        ops["ui"]["sets"] = {"key": sorted(self.tables["_KEYS"])}
        finish = self.functions["_finish"]
        return {
            "request": sorted({f for f in map(_reads("req"), ast.walk(finish)) if f}),
            "answer": sorted(_keys(finish) | _keys(self.functions["_box_write"])),
            "handshake": sorted(_keys(self.functions["_op_ping"])),
            "modules": sorted(self.tables["_MODS"]),
            "ops": dict(sorted(ops.items())),
        }

    def request(self, name: str) -> dict[str, Any]:
        """What a command reads from its request, and the words it tells apart in a field."""
        words: dict[str, set[str]] = {}
        first = self.functions[name].args.args[0].arg
        seen, todo = set(), [(name, first)]
        while todo:
            step = todo.pop()
            if step in seen:
                continue
            seen.add(step)
            fn, req = self.functions[step[0]], step[1]
            read = _reads(req)
            held: dict[str, str] = {}  # a local name -> the field whose value it has

            def field(x: ast.AST, read: Any = read, held: dict[str, str] = held) -> str | None:
                """The field whose value an expression is, also inside str(), .lower() or `or`."""
                if isinstance(x, ast.Name):
                    return held.get(x.id)
                if isinstance(x, ast.BoolOp):
                    return field(x.values[0])
                if isinstance(x, ast.Call) and not read(x):
                    if isinstance(x.func, ast.Attribute) and not x.args:
                        return field(x.func.value)
                    return field(x.args[0]) if ast.unparse(x.func) == "str" else None
                return read(x)

            nodes = sorted(
                (n for n in ast.walk(fn) if hasattr(n, "lineno")),
                key=lambda n: (n.lineno, n.col_offset),
            )
            for node in nodes:
                pairs = []
                if isinstance(node, ast.Assign):
                    to, value = node.targets[0], node.value
                    both = isinstance(to, ast.Tuple) and isinstance(value, ast.Tuple)
                    pairs = list(zip(to.elts, value.elts, strict=True)) if both else [(to, value)]
                elif isinstance(node, ast.For):
                    pairs = [(node.target, node.iter)]
                for to, value in pairs:
                    if isinstance(to, ast.Name):
                        held.pop(to.id, None)
                        if got := field(value):
                            held[to.id] = got
                if got := read(node):
                    words.setdefault(got, set())
                if isinstance(node, ast.Compare) and (got := field(node.left)):
                    words.setdefault(got, set()).update(_strings(node.comparators[0]))
                table = self._looked_up(node)
                if table and (got := field(table[1])):
                    words.setdefault(got, set()).update(self.tables[table[0]])
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    for i, arg in enumerate(node.args):
                        if ast.unparse(arg) == req and node.func.id in self.functions:
                            callee = self.functions[node.func.id]
                            todo.append((callee.name, callee.args.args[i].arg))
        sure = [n for n in _always(self.functions[name].body) if isinstance(n, ast.Subscript)]
        needs = {f for f in map(_reads(first), sure) if f}
        out = {"needs": sorted(needs), "reads": sorted(words)}
        out["words"] = {k: sorted(v) for k, v in sorted(words.items()) if v}
        return {k: v for k, v in out.items() if v}

    def _looked_up(self, node: ast.AST) -> tuple[str, ast.expr] | None:
        """The table and the key of `TABLE[key]` or `TABLE.get(key)`."""
        if isinstance(node, ast.Subscript):
            name, key = node.value, node.slice
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr != "get":
                return None
            name, key = node.func.value, node.args[0]
        else:
            return None
        return (name.id, key) if isinstance(name, ast.Name) and name.id in self.tables else None


def _reads(req: str) -> Any:
    """A function that names the field when a node is `req["field"]` or `req.get("field")`."""

    def read(node: ast.AST) -> str | None:
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            of, key = node.value, node.slice
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            of, key = node.func.value, node.args[0]
            if node.func.attr != "get":
                return None
        else:
            return None
        ours = isinstance(of, ast.Name) and of.id == req and isinstance(key, ast.Constant)
        return key.value if ours else None

    return read


def _strings(node: ast.AST) -> set[str]:
    parts = node.elts if isinstance(node, ast.Tuple) else [node]
    found = {p.value for p in parts if isinstance(p, ast.Constant)}
    return {v for v in found if v and isinstance(v, str)}


def _keys(fn: ast.FunctionDef) -> set[str]:
    """The fields of the answers a function builds."""
    out = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Dict):
            out |= {k.value for k in node.keys if isinstance(k, ast.Constant)}
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            if ast.unparse(node.value) == "out":
                out |= _strings(node.slice)
    return out


def _always(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """The nodes that run on every call, up to the first early return."""

    def sure(node: ast.AST) -> Iterator[ast.AST]:
        yield node
        if isinstance(node, ast.IfExp):
            yield from sure(node.test)
        elif isinstance(node, ast.BoolOp):
            yield from sure(node.values[0])
        elif not isinstance(node, ast.Lambda):
            for child in ast.iter_child_nodes(node):
                yield from sure(child)

    for stmt in body:
        if isinstance(stmt, ast.If):
            yield from sure(stmt.test)
            if any(isinstance(n, ast.Return) for n in ast.walk(stmt)):
                return
        elif isinstance(stmt, ast.For):
            yield from sure(stmt.iter)
        elif not isinstance(stmt, (ast.Try, ast.While, ast.With)):
            yield from sure(stmt)


def _read_script() -> _Script:
    source = resources.files("fl_mcp").joinpath("fl", "device_FLMCP.py")
    return _Script(source.read_text(encoding="utf-8"))


def sides_differ() -> list[str]:
    """Where the server and the script it ships do not speak the same protocol."""
    script = _read_script().values
    pairs = {
        "PROTO": (bridge.PROTO, script["PROTO"]),
        "script version": (bridge.SCRIPT_VERSION, script["VERSION"]),
        "channels": ([bridge.REQ_CH, bridge.RES_CH], [script["_IN"], script["_OUT"]]),
        "controllers": (
            [bridge.BEGIN, bridge.DATA, bridge.SUM_A, bridge.SUM_B],
            [script[k] for k in ("_BEGIN", "_DATA", "_SUM_A", "_SUM_B")],
        ),
        "files": ([bridge.BOX_IN, bridge.BOX_OUT], [script["_BOX_IN"], script["_BOX_OUT"]]),
        "largest file": (bridge.BOX_MAX, script["_BOX_MAX"]),
    }
    out = [f"{k}: the server has {a}, the script {b}" for k, (a, b) in pairs.items() if a != b]
    if script["_MAX_IN"] < bridge.MAX_REQ:
        out.append(f"a request of {bridge.MAX_REQ} bytes is over the script's {script['_MAX_IN']}")
    return out


# ---------------------------------------------------------------- the frozen copy


def _path() -> Path:
    return Path(str(resources.files("fl_mcp").joinpath("data", "contract.json")))


def frozen_contract() -> dict[str, Any]:
    return json.loads(_path().read_text(encoding="utf-8"))


def next_version(version: str, level: str) -> str:
    """The lowest version that may follow `version` after a change of this level."""
    major, minor, patch = parse_version(version)
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}" if level == "patch" else version


def version_problems(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Changes that need a higher version than the code has."""
    diff, out = diff_contract(old, new), []
    for part, name in (("schema", "SCHEMA_VERSION"), ("protocol", "PROTOCOL_VERSION")):
        level, have = diff.level(part), new[part]["version"]
        need = next_version(old[part]["version"], level)
        if parse_version(have) < parse_version(need):
            out.append(f"{name} is {have}: a {level} change needs {need} or higher")
    return out


def contract_problems(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Why the code may not be frozen or released as it is; empty when it may."""
    out = sides_differ() + version_problems(old, new)
    size, most = schema_chars(new), new["schema"]["max_chars"]
    if size > most:
        out.append(f"the always-on tools take {size} characters, {most} at most")
    return out


def as_text(value: Any, indent: int = 0, width: int = 100) -> str:
    """JSON with everything on one line that fits, so that a change is one line in a diff."""
    flat = json.dumps(value, ensure_ascii=False)
    if len(flat) + indent <= width or not isinstance(value, (dict, list)) or not value:
        return flat
    pad = " " * (indent + 2)
    if isinstance(value, dict):
        rows = [f"{pad}{json.dumps(k)}: {as_text(v, indent + 2, width)}" for k, v in value.items()]
        return "{\n" + ",\n".join(rows) + "\n" + " " * indent + "}"
    rows = [pad + as_text(v, indent + 2, width) for v in value]
    return "[\n" + ",\n".join(rows) + "\n" + " " * indent + "]"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m fl_mcp.contract",
        description="Compare the tool schemas and the bridge protocol with the frozen contract.",
    )
    parser.add_argument("--update", action="store_true", help="write data/contract.json")
    parser.add_argument("--against", metavar="FILE", help="a contract.json of another version")
    args = parser.parse_args(argv)
    path = Path(args.against) if args.against else _path()
    new = live_contract()
    if args.update and not path.is_file():
        old = new
    else:
        old = json.loads(path.read_text(encoding="utf-8"))
    diff = diff_contract(old, new)
    for change in diff.changes:
        print(f"{change.level:5}  {change.part:8}  {change.where}: {change.what}")
    problems = contract_problems(old, new)
    for problem in problems:
        print(problem, file=sys.stderr)
    versions = ", ".join(f"{part} {new[part]['version']}" for part in ("schema", "protocol"))
    level = diff.level() if diff.changes else "no"
    print(f"{versions}: {level} change, {schema_chars(new)} characters of tools")
    if problems:
        return 1
    if args.update:
        _path().write_text(as_text(new) + "\n", encoding="utf-8", newline="\n")
        return 0
    if not args.against and old != new:
        print("data/contract.json is behind the code: run with --update", file=sys.stderr)
        return 1
    return 0


__all__ = [
    "PROTOCOL_VERSION",
    "SCHEMA_VERSION",
    "Change",
    "Diff",
    "compatible",
    "contract_problems",
    "diff_contract",
    "frozen_contract",
    "live_contract",
]

if __name__ == "__main__":
    raise SystemExit(main())
