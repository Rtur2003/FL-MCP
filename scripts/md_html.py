"""Markdown to HTML for scripts/build_docs.py: the part of GitHub's Markdown our documents use.

Headings, paragraphs, lists, tables, quotes, fenced code, links, images, bold, italics and code.
HTML inside a document is shown as text, never passed on. Anything a reader on GitHub would see
differently (a table row with a wrong number of cells, an open code fence) raises ValueError, so
that a build fails instead of publishing it."""

import html
import re
from collections.abc import Callable

FENCE = re.compile(r"( *)(`{3,}|~{3,})\s*([\w+-]*)\s*")
HEADING = re.compile(r"(#{1,6}) +(.+?)(?: +#+)? *")
RULE = re.compile(r" {0,3}([-*_])(?: *\1){2,} *")
ITEM = re.compile(r"( *)([-*+]|\d{1,9}[.)])( +)(?=\S)")
DIVIDER = re.compile(r" *\|?(?: *:?-+:? *\|)+(?: *:?-+:? *)?")
TARGET = r"\[([^\[\]]*)\]\(((?:[^()\s]|\([^()\s]*\))+)\)"
LINK = re.compile(TARGET)
IMAGE = re.compile("!" + TARGET)
BARE = re.compile(r"(?<![\w/])https?://[^\s<>\ue000\ue001]+")
HELD = re.compile("\ue000(\\d+)\ue001")
TAG = re.compile(r"<[^>]*>")


def escape(text: str) -> str:
    return html.escape(text, quote=True)


def plain(markup: str) -> str:
    """What a reader sees of a piece of our own HTML."""
    return html.unescape(TAG.sub("", markup))


def slug(text: str, taken: dict[str, int]) -> str:
    """The anchor GitHub gives a heading, so that links written for GitHub work here too."""
    base = re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")
    count = taken.get(base, 0)
    taken[base] = count + 1
    return f"{base}-{count}" if count else base


class Markdown:
    """One document. link and image turn an address in the source into one on the site."""

    def __init__(
        self,
        link: Callable[[str], str],
        image: Callable[[str, str], str],
        code: Callable[[str], str | None] = lambda text: None,
    ):
        self.link, self.image, self.code = link, image, code
        self.headings: list[tuple[int, str, str]] = []  # level, text, anchor
        self._taken: dict[str, int] = {}

    def render(self, text: str) -> str:
        if "\ue000" in text or "\ue001" in text:
            raise ValueError("the document uses a character the converter needs for itself")
        return self._blocks(text.replace("\r\n", "\n").expandtabs(4).split("\n"))

    # Blocks

    def _blocks(self, lines: list[str], tight: bool = False) -> str:
        out = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if not line.strip():
                i += 1
            elif match := FENCE.fullmatch(line):
                i = self._fence(lines, i, match, out)
            elif match := HEADING.fullmatch(line):
                out.append(self._heading(len(match[1]), match[2]))
                i += 1
            elif RULE.fullmatch(line):
                out.append("<hr>")
                i += 1
            elif line.lstrip().startswith(">"):
                start = i
                while i < len(lines) and lines[i].lstrip().startswith(">"):
                    i += 1
                quoted = [re.sub(r"^ *> ?", "", q) for q in lines[start:i]]
                out.append(f"<blockquote>\n{self._blocks(quoted)}\n</blockquote>")
            elif self._is_table(lines, i):
                i = self._table(lines, i, out)
            elif ITEM.match(line):
                i = self._list(lines, i, out)
            else:
                start = i
                i += 1
                while i < len(lines) and not self._ends_paragraph(lines, i):
                    i += 1
                text = self._inline("\n".join(part.strip() for part in lines[start:i]))
                out.append(text if tight else f"<p>{text}</p>")
        return "\n".join(out)

    def _ends_paragraph(self, lines: list[str], i: int) -> bool:
        line = lines[i]
        if not line.strip() or FENCE.fullmatch(line) or HEADING.fullmatch(line):
            return True
        if RULE.fullmatch(line) or line.lstrip().startswith(">") or self._is_table(lines, i):
            return True
        item = ITEM.match(line)
        # A line that happens to start with "226." goes on with the sentence, as on GitHub.
        return bool(item) and item[2] in ("-", "*", "+", "1.", "1)")

    def _fence(self, lines: list[str], i: int, opening: re.Match, out: list[str]) -> int:
        indent, mark, language = len(opening[1]), opening[2], opening[3]
        body = []
        for end in range(i + 1, len(lines)):
            closing = FENCE.fullmatch(lines[end])
            if closing and closing[2].startswith(mark) and not closing[3]:
                break
            line = lines[end]
            body.append(line[min(indent, len(line) - len(line.lstrip())) :])
        else:
            raise ValueError(f"code fence without an end: {lines[i].strip()}")
        kind = f' data-language="{escape(language)}"' if language else ""
        text = escape("\n".join(body))
        out.append(f'<pre tabindex="0"{kind}><code>{text}\n</code></pre>')
        return end + 1

    def _heading(self, level: int, source: str) -> str:
        text = self._inline(source, links=False)
        words = plain(text)
        anchor = slug(words, self._taken)
        self.headings.append((level, words, anchor))
        if level == 1:
            return f'<h1 id="{escape(anchor)}">{text}</h1>'
        return f'<h{level} id="{escape(anchor)}"><a href="#{escape(anchor)}">{text}</a></h{level}>'

    @staticmethod
    def _is_table(lines: list[str], i: int) -> bool:
        return "|" in lines[i] and i + 1 < len(lines) and bool(DIVIDER.fullmatch(lines[i + 1]))

    def _table(self, lines: list[str], i: int, out: list[str]) -> int:
        def cells(line: str) -> list[str]:
            line = line.strip().removeprefix("|")
            parts = re.split(r"(?<!\\)\|", line)
            if len(parts) > 1 and not parts[-1].strip():
                parts.pop()
            return [part.strip().replace(r"\|", "|") for part in parts]

        def side(mark: str) -> str:
            if mark.endswith(":"):
                return ' class="middle"' if mark.startswith(":") else ' class="right"'
            return ""

        head = cells(lines[i])
        sides = [side(mark) for mark in cells(lines[i + 1])]
        rows = []
        i += 2
        while i < len(lines) and "|" in lines[i]:
            rows.append(cells(lines[i]))
            i += 1
        for row in [sides, *rows]:
            if len(row) != len(head):
                raise ValueError(f"table row with {len(row)} cells instead of {len(head)}: {row}")
        titles = "".join(
            f'<th scope="col"{s}>{self._inline(c)}</th>' for c, s in zip(head, sides, strict=True)
        )
        body = "\n".join(
            "<tr>"
            + "".join(f"<td{s}>{self._inline(c)}</td>" for c, s in zip(row, sides, strict=True))
            + "</tr>"
            for row in rows
        )
        out.append(
            '<div class="table" tabindex="0" role="region" aria-label="Table">\n<table>\n'
            f"<thead><tr>{titles}</tr></thead>\n<tbody>\n{body}\n</tbody>\n</table>\n</div>"
        )
        return i

    def _list(self, lines: list[str], i: int, out: list[str]) -> int:
        first = ITEM.match(lines[i])
        left, ordered = len(first[1]), first[2][0].isdigit()
        items: list[list[str]] = []
        loose = blank = False
        inner = 0
        while i < len(lines):
            line = lines[i]
            indent = len(line) - len(line.lstrip())
            item = ITEM.match(line)
            if not line.strip():
                blank = True
                items[-1].append("")
            elif items and indent >= inner:
                loose = loose or blank
                items[-1].append(line[inner:])
                blank = False
            elif item and indent <= left + 1 and item[2][0].isdigit() == ordered:
                loose = loose or blank
                inner = item.end()
                items.append([line[inner:]])
                blank = False
            elif blank or (item and indent <= left + 1) or self._ends_paragraph(lines, i):
                break
            else:  # the sentence goes on without its indent
                items[-1].append(line.strip())
            i += 1
        body = "\n".join(f"<li>{self._blocks(item, tight=not loose)}</li>" for item in items)
        start = f' start="{int(first[2][:-1])}"' if ordered and first[2][:-1] != "1" else ""
        out.append(f"<ol{start}>\n{body}\n</ol>" if ordered else f"<ul>\n{body}\n</ul>")
        return i

    # Text inside a block

    def _inline(self, source: str, links: bool = True) -> str:
        held: list[str] = []

        def hold(markup: str) -> str:
            held.append(markup)
            return f"\ue000{len(held) - 1}\ue001"

        def release(text: str) -> str:
            while HELD.search(text):
                text = HELD.sub(lambda m: held[int(m[1])], text)
            return text

        def code(match: re.Match) -> str:
            text = match[2]
            if len(text) > 2 and text[0] == text[-1] == " ":
                text = text[1:-1]
            markup = f"<code>{escape(text)}</code>"
            target = self.code(text) if links else None
            return hold(f'<a href="{escape(target)}">{markup}</a>' if target else markup)

        def anchor(address: str, inside: str) -> str:
            if not links:
                return inside
            target = self.link(html.unescape(address))
            away = ' rel="noopener noreferrer"' if "://" in target else ""
            opening = hold(f'<a href="{escape(target)}"{away}>')
            return opening + inside + hold("</a>")

        def linked(match: re.Match) -> str:
            # No link inside a link: a code span that would be one keeps only its text.
            inside = HELD.sub(
                lambda m: hold(re.sub(r"</?a\b[^>]*>", "", held[int(m[1])])), match[1]
            )
            return anchor(match[2], inside)

        def bare(match: re.Match) -> str:
            address = re.sub(r"(?:&(?:quot|#x27|gt);|[.,;:!?)*_])+$", "", match[0])
            return anchor(address, hold(address)) + match[0][len(address) :]

        def picture(match: re.Match) -> str:
            return hold(self.image(html.unescape(match[2]), plain(release(match[1]))))

        text = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", code, source, flags=re.S)
        text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda m: hold(escape(m[1])), text)
        text = re.sub(r"<(https?://[^\s<>]+)>", lambda m: anchor(m[1], hold(escape(m[1]))), text)
        text = escape(text)
        text = IMAGE.sub(picture, text)
        text = LINK.sub(linked, text)
        text = BARE.sub(bare, text)
        text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", text, flags=re.S)
        text = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*]+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", text)
        text = re.sub(r"(?<!\w)_(?=[^\s_])([^_]+?)(?<=\S)_(?!\w)", r"<em>\1</em>", text)
        return release(text)
