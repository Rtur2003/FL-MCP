"""The part of YAML our workflow files use, read without a package.

Maps, lists, block text (|), quoted and plain words, [lists] on one line and comments. Every plain
value stays text. Anything else raises ValueError instead of being read wrongly."""

import re
from pathlib import Path

KEY = re.compile(r"([\w.-]+):(?: +(.*))?")


def load(path: Path):
    lines = path.read_text(encoding="utf-8").split("\n")
    value, at = _node(lines, _skip(lines, 0), 0)
    if _skip(lines, at) != len(lines):
        raise ValueError(f"line {at + 1}: {lines[at]!r}")
    return value


def _skip(lines, at):
    while at < len(lines) and (not lines[at].strip() or lines[at].lstrip().startswith("#")):
        at += 1
    return at


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _scalar(text):
    text = text.strip()
    if text[:1] in "\"'" and text:
        end = text.index(text[0], 1)
        if text[end + 1 :].strip()[:1] not in ("", "#"):
            raise ValueError(text)
        return text[1:end]
    text = re.split(r" +#", text)[0]
    if text.startswith("["):
        return [_scalar(part) for part in text.removeprefix("[").removesuffix("]").split(",")]
    if text[:1] in "{&*!>%@`" and text:
        raise ValueError(text)
    return text


def _node(lines, at, indent):
    """The map or list that starts at a line, and the line after it."""
    if lines[at].lstrip().startswith("- "):
        out = []
        while at < len(lines) and _indent(lines[at]) == indent and lines[at][indent:][:2] == "- ":
            rest = lines[at][indent + 2 :]
            if KEY.fullmatch(rest):
                lines[at] = " " * (indent + 2) + rest
                value, at = _node(lines, at, indent + 2)
            else:
                value, at = _scalar(rest), at + 1
            out.append(value)
            at = _skip(lines, at)
        return out, at
    out = {}
    while at < len(lines) and _indent(lines[at]) == indent:
        match = KEY.fullmatch(lines[at][indent:])
        if not match or match[1] in out:
            raise ValueError(f"line {at + 1}: {lines[at]!r}")
        key, rest = match[1], (match[2] or "").strip()
        at += 1
        if rest == "|":
            block = []
            while at < len(lines) and (not lines[at].strip() or _indent(lines[at]) > indent):
                block.append(lines[at])
                at += 1
            inner = _indent(block[0])
            out[key] = "\n".join(line[inner:] for line in block).rstrip("\n") + "\n"
        elif rest and not rest.startswith("#"):
            out[key] = _scalar(rest)
        else:
            below = _skip(lines, at)
            deeper = below < len(lines) and (
                _indent(lines[below]) > indent
                or (_indent(lines[below]) == indent and lines[below].lstrip().startswith("- "))
            )
            out[key] = None
            if deeper:
                out[key], at = _node(lines, below, _indent(lines[below]))
        at = _skip(lines, at)
    return out, at
