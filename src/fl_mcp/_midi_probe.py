"""Isolated subprocess helper for enumerating RtMidi ports on macOS.

Runs a single-threaded line-delimited JSON loop over stdin/stdout reusing one
``rtmidi.MidiIn`` and one ``rtmidi.MidiOut`` pair. Isolating enumeration in a
child process prevents a native abort in RtMidi 5.0.0's ``throw()``-marked
``CoreMidiClientSingleton`` initializer from terminating the parent service.
"""

from __future__ import annotations

import contextlib
import json
import sys
from typing import Any, TextIO

_MAX_REQ_CHARS = 65_536


def resolve_rtapi(rtmidi_mod: Any, api_name: str | None) -> int:
    """Resolve a mido backend API name (e.g. 'MACOSX_CORE') to an rtmidi API constant."""
    if not api_name:
        return int(rtmidi_mod.API_UNSPECIFIED)
    attr = f"API_{api_name}"
    if not hasattr(rtmidi_mod, attr):
        raise ValueError(f"unknown API {api_name}")
    rtapi = int(getattr(rtmidi_mod, attr))
    if rtapi not in rtmidi_mod.get_compiled_api():
        raise ValueError(f"API {api_name} not compiled in")
    return rtapi


def _delete_pair(pair: tuple[Any, Any, int] | None) -> None:
    if pair is None:
        return
    mi, mo, _ = pair
    for client in (mi, mo):
        if client is not None:
            with contextlib.suppress(Exception):
                client.delete()


def serve(
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    *,
    rtmidi_mod: Any | None = None,
) -> int:
    """Serve port-listing requests until stdin EOF, reusing one RtMidi client pair."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    probe: tuple[Any, Any, int] | None = None
    try:
        while True:
            raw = in_stream.readline(_MAX_REQ_CHARS + 1)
            if not raw:
                return 0
            if len(raw) > _MAX_REQ_CHARS and not raw.endswith("\n"):
                reply: dict[str, Any] = {"ok": False, "error": "request line too large"}
                out_stream.write(json.dumps(reply) + "\n")
                out_stream.flush()
                return 1
            text = raw.strip()
            if not text:
                continue
            try:
                req = json.loads(text)
                if not isinstance(req, dict):
                    raise ValueError("request must be a JSON object")
                if req.get("op") == "quit":
                    return 0
                api_name = req.get("api")
                if api_name is not None and not isinstance(api_name, str):
                    raise ValueError("api must be a string or null")
                mod = rtmidi_mod
                if mod is None:
                    import rtmidi as mod  # type: ignore[no-redef]
                rtapi = resolve_rtapi(mod, api_name)
                if probe is None or probe[2] != rtapi:
                    old, probe = probe, None
                    _delete_pair(old)
                    mi = mod.MidiIn(rtapi=rtapi)
                    try:
                        mo = mod.MidiOut(rtapi=rtapi)
                    except Exception:
                        with contextlib.suppress(Exception):
                            mi.delete()
                        raise
                    probe = (mi, mo, rtapi)
                mi, mo, _ = probe
                try:
                    ins = [str(n) for n in mi.get_ports()]
                    outs = [str(n) for n in mo.get_ports()]
                except Exception:
                    old, probe = probe, None
                    _delete_pair(old)
                    raise
                reply = {"ok": True, "inputs": ins, "outputs": outs}
            except Exception as exc:
                reply = {"ok": False, "error": str(exc)}
            try:
                out_stream.write(json.dumps(reply) + "\n")
                out_stream.flush()
            except (BrokenPipeError, OSError):
                return 0
    finally:
        _delete_pair(probe)


def main(argv: list[str] | None = None) -> int:
    _ = argv
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
