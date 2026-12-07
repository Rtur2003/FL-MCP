"""The tools the server offers: one place, so a new tool is added here and nowhere else."""

import os


class NtOs:
    """A module's `os` that reports Windows. Patching os.name itself breaks pathlib on POSIX."""

    name = "nt"

    def __getattr__(self, item):
        return getattr(os, item)


NAMES = [
    "fl_status",
    "fl_produce",
    "fl_mix",
    "fl_list",
    "fl_transport",
    "fl_set",
    "fl_steps",
    "fl_notes",
    "fl_param",
    "fl_call",
    "fl_library",
    "fl_ui",
    "fl_audio",
    "fl_api",
]
