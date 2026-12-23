"""Check the files of a release folder against its SHA256SUMS.txt.

Usage:
    python packaging/verify_release.py [folder] [--partial]

Every file in the folder has to be listed and every listed file has to be there, byte for byte.
Only RELEASE_NOTES.md may stand beside them unlisted: the build writes it as the text of the
release page and it is not a download. With --partial the folder may hold some of the files
instead of all, for a download of one or two.

The sums prove that the files belong together, not who made them: docs/VERIFY.md has both checks.
Needs only Python 3.10 or later, and never opens a path that is not a plain file of the folder.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
from pathlib import Path

SUMS = "SHA256SUMS.txt"
UNLISTED = "RELEASE_NOTES.md"
# What sha256sum writes: two spaces for text mode, a space and a star for binary mode.
LINE = re.compile(r"([0-9a-f]{64}) [ *](.+)")
# The names our builds give. No separator, drive, leading dot or trailing dot can match.
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._+-]*[A-Za-z0-9])?")


def read_sums(text: str) -> tuple[dict[str, str], list[str]]:
    """The digest of each name, and what is wrong with the list itself."""
    sums: dict[str, str] = {}
    problems = []
    seen: set[str] = set()
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    for number, line in enumerate(lines, 1):
        match = LINE.fullmatch(line.removesuffix("\r"))
        if not match:
            problems.append(f"{SUMS} line {number}: not a checksum line")
            continue
        digest, name = match.groups()
        if not NAME.fullmatch(name) or name == SUMS:
            problems.append(f"{SUMS} line {number}: {name!r} is not the name of a release file")
        elif name.lower() in seen:  # one file on Windows and macOS, whatever the case
            problems.append(f"{SUMS} line {number}: {name} is listed twice")
        else:
            sums[name] = digest
        seen.add(name.lower())
    if not lines:
        problems.append(f"{SUMS} is empty")
    return sums, problems


def digest_of(path: Path) -> str:
    total = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1 << 20):
            total.update(block)
    return total.hexdigest()


def verify(folder: Path, *, partial: bool = False) -> tuple[list[str], list[str]]:
    """The names that match, and every problem found, both in a fixed order."""
    folder = Path(folder)
    if not folder.is_dir():
        return [], [f"{folder} is not a folder"]
    with os.scandir(folder) as entries:
        plain = {e.name: e.is_file(follow_symlinks=False) for e in entries}
    if not plain.get(SUMS):
        return [], [f"{SUMS} is not in {folder}"]
    try:
        text = (folder / SUMS).read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return [], [f"{SUMS} is not a text file"]
    sums, problems = read_sums(text)

    good = []
    for name in sorted(sums):
        if name not in plain:
            if not partial:
                problems.append(f"{name}: missing")
        elif not plain[name]:
            problems.append(f"{name}: a link or a folder, not a file")
        elif digest_of(folder / name) != sums[name]:
            problems.append(f"{name}: does not match its checksum")
        else:
            good.append(name)
    for name in sorted(plain.keys() - sums.keys() - {SUMS}):
        if name != UNLISTED or not plain[name]:
            problems.append(f"{name}: not in {SUMS}")
    if not good and not problems:
        problems.append(f"none of the files in {SUMS} is in {folder}")
    return good, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("folder", nargs="?", default="dist", help="release folder (default: dist)")
    parser.add_argument(
        "--partial", action="store_true", help="accept a folder that lacks some of the files"
    )
    args = parser.parse_args(argv)
    good, problems = verify(Path(args.folder), partial=args.partial)
    for name in good:
        print(f"ok       {name}")
    for problem in problems:
        print(f"PROBLEM  {problem}")
    if problems:
        print(f"Do not use this folder: {len(problems)} problem(s).")
        return 1
    print(f"{len(good)} file(s) match {SUMS}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
