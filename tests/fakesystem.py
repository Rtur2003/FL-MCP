"""Makes the code under test believe it runs on another operating system, and leaves nothing behind
for the tests that follow in the same process."""

import contextlib
import importlib
import platform
import sys

# each of them picks its files by sys.platform once, the first time it is imported
LIBRARIES = ("numpy", "scipy.signal", "scipy.ndimage", "soundfile")


def pretend(monkeypatch, name):
    for library in LIBRARIES:
        with contextlib.suppress(ImportError, OSError):
            importlib.import_module(library)
    platform.platform()  # it remembers its first answer for good
    monkeypatch.setattr(sys, "platform", name)
