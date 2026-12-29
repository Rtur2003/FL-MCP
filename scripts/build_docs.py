"""Build the documentation site from the documents of the repository.

Usage:
    python scripts/build_docs.py --out site    write the site
    python scripts/build_docs.py --check       build it in memory and fail on any fault

Every page comes from a file that is read elsewhere too: the Markdown documents, the guides that
the server hands to a model, and the frozen tool contract. Nothing is written for the site alone,
so nothing on it can say something else than the project does. Needs no package and no network,
and the same sources always give the same bytes."""

import argparse
import json
import posixpath
import re
import struct
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from md_html import Markdown, escape  # noqa: E402

from fl_mcp import __version__, guides  # noqa: E402

REPO = "https://github.com/Rtur2003/FL-MCP"
CONTRACT = "src/fl_mcp/data/contract.json"
GUIDES = "src/fl_mcp/data/guides"
OPT_IN = "fl_desk"
INDEX = "assets/search-index.js"
INDEX_START = "globalThis.SEARCH_INDEX = "
STEPS = 20  # cells in a row of the rack, in groups of four

# Source, page, name in the contents and the line that describes it, in reading order.
SECTIONS = {
    "Start": (
        ("README.md", "index.html", "Overview", "What FL-MCP is, how to set it up and what the "
         "tools do."),
        ("docs/CAPABILITIES.md", "capabilities.html", "What it can do", "Every job, the route it "
         "takes into FL Studio and how far it is tested."),
        ("docs/COMPARISON.md", "comparison.html", "Other servers", "FL-MCP beside the other MCP "
         "servers for FL Studio."),
        ("docs/ROADMAP.md", "roadmap.html", "Roadmap", "What each release adds and the rules the "
         "project is built by."),
    ),
    "Use it": (
        (CONTRACT, "tools.html", "Tools", "Every tool with its parameters, values, limits and "
         "defaults."),
        (GUIDES, "guides.html", "Guides", "Which calls to make for a job, in what order, and "
         "which numbers to check."),
    ),
    "Build on it": (
        ("docs/ARCHITECTURE.md", "architecture.html", "Architecture", "The parts of the server "
         "and how a request reaches FL Studio."),
        ("docs/CONTRACT.md", "contract.html", "Contract", "Which parts are frozen and what each "
         "version step means."),
        ("docs/MIGRATION.md", "migration.html", "Migration", "What to do when you move from one "
         "release to the next."),
        ("docs/FL_STUDIO_NOTES.md", "fl-studio-notes.html", "FL Studio notes", "What was measured "
         "about FL Studio, its scripting API and the .flp format."),
    ),
    "Releases": (
        ("CHANGELOG.md", "changelog.html", "Changelog", "What changed in each release."),
        ("docs/VERIFY.md", "verify.html", "Verify a download", "How to check that a release file "
         "is whole and was built by this project."),
    ),
}  # fmt: skip
# Documents that stay in the repository: how the project earns, and notes for its own work.
NOT_ON_SITE = {"docs/COMMERCE.md", "docs/RESEARCH.md", "docs/CROWNCODE.md"}

FONTS = (
    "inter-400.woff2",
    "inter-500.woff2",
    "inter-600.woff2",
    "jetbrains-mono-400.woff2",
    "jetbrains-mono-500.woff2",
)
POLICY = (
    "default-src 'none'; img-src 'self'; style-src 'self'; font-src 'self'; script-src 'self'; "
    "base-uri 'none'; form-action 'none'"
)


@dataclass
class Page:
    path: str
    name: str  # in the contents
    about: str
    source: str
    body: str = ""
    headings: list[tuple[int, str, str]] = field(default_factory=list)
    entries: list[list[str]] | None = None  # what the search finds, when not the headings


# Images


def image_size(data: bytes) -> tuple[int, int] | None:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    if data[:4] == b"GIF8":
        return struct.unpack("<HH", data[6:10])
    return None


def first_frame(gif: bytes) -> bytes:
    """The GIF cut off after its first picture: what somebody sees who asked for less motion."""

    def after_blocks(at: int) -> int:
        while gif[at]:
            at += gif[at] + 1
        return at + 1

    def table(flags: int) -> int:
        return 3 << ((flags & 7) + 1) if flags & 0x80 else 0

    at = 13 + table(gif[10])
    while gif[at] == 0x21:  # an extension: timing, looping, comments
        at = after_blocks(at + 2)
    if gif[at] != 0x2C:
        raise ValueError("a GIF without a picture")
    at += 10 + table(gif[at + 9])
    return gif[: after_blocks(at + 1)] + b";"


# The site


class Site:
    def __init__(self, root: Path = ROOT):
        self.root = root
        self.assets: dict[str, bytes] = {}
        self.tools = json.loads(self._read(CONTRACT))["schema"]["tools"]
        self.pages: list[Page] = []
        self.groups: dict[str, list[Page]] = {}
        for group, rows in SECTIONS.items():
            self.groups[group] = [
                Page(path, name, about, source) for source, path, name, about in rows
            ]
            self.pages += self.groups[group]
            if group == "Use it":
                self.guides = [
                    Page(f"guide-{key}.html", topic.title, topic.description, f"{GUIDES}/{key}.md")
                    for key, topic in guides.TOPICS.items()
                ]
                self.pages += self.guides
        self.by_source = {page.source: page for page in self.pages}

    def _read(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def files(self) -> dict[str, bytes]:
        """Every file of the site by its path."""
        for page in self.pages:
            try:
                self._fill(page)
            except (ValueError, KeyError) as fault:
                raise ValueError(f"{page.source}: {fault}") from fault
        kit = self.root / "src" / "fl_mcp" / "assets"
        for name in (*FONTS, "logo.svg", "favicon.png"):
            self.assets[f"assets/{name}"] = (kit / name).read_bytes()
        for name in ("site.css", "site.js", "search.js"):
            text = (self.root / "scripts" / "docs_site" / name).read_text(encoding="utf-8")
            self.assets[f"assets/{name}"] = text.encode("utf-8")
        self.assets[INDEX] = self._index().encode("utf-8")
        built = {page.path: self._html(page).encode("utf-8") for page in self.pages}
        return dict(sorted({**built, **self.assets}.items()))

    # Content

    def _fill(self, page: Page) -> None:
        if page.source == CONTRACT:
            self._fill_tools(page)
        elif page.source == GUIDES:
            self._fill_guides(page)
        elif page in self.guides:
            key = Path(page.source).stem
            topic = guides.TOPICS[key]
            self._fill_document(page, guides.body(key))
            when = (
                f'<p class="lead">For when {escape(topic.when)} A model opens it with '
                f"<code>fl_api(module=&quot;guide&quot;, query=&quot;{key}&quot;)</code>.</p>"
            )
            page.body = page.body.replace("</h1>", f"</h1>\n{when}", 1)
        else:
            self._fill_document(page, self._read(page.source))
        if page.path == "index.html":
            head, lead, rest = page.body.partition("</p>")
            page.body = f"{head}{lead}\n{self._rack()}{rest}"

    def _fill_document(self, page: Page, text: str) -> None:
        document = Markdown(
            link=lambda address: self._target(page, address),
            image=lambda address, alt: self._image(page, address, alt),
            code=self._mention,
        )
        page.body = document.render(text)
        page.headings = document.headings

    def _path(self, page: Page, address: str) -> str:
        path = posixpath.normpath(posixpath.join(posixpath.dirname(page.source), unquote(address)))
        if path.startswith(("..", "/")) or not (self.root / path).exists():
            raise ValueError(f"link to {address}, which is not in the repository")
        return path

    def _target(self, page: Page, address: str) -> str:
        parts = urlsplit(address)
        if parts.scheme in ("http", "https") and parts.netloc:
            return address
        if parts.scheme or parts.netloc:
            raise ValueError(f"link to {address}, which is no web address")
        if not parts.path:
            return address
        path = self._path(page, parts.path)
        anchor = f"#{parts.fragment}" if parts.fragment else ""
        if path in self.by_source:
            return self.by_source[path].path + anchor
        return f"{REPO}/{'tree' if (self.root / path).is_dir() else 'blob'}/main/{path}{anchor}"

    def _mention(self, code: str) -> str | None:
        """A document or a tool that is only named in the text still leads there."""
        if code in self.tools:
            return f"tools.html#{code}"
        return (
            self.by_source[code].path if code.endswith(".md") and code in self.by_source else None
        )

    def _image(self, page: Page, address: str, alt: str) -> str:
        if not alt:
            raise ValueError(f"image {address} has no description")
        # A badge from another server becomes its text, so that nothing is loaded.
        if urlsplit(address).scheme in ("http", "https"):
            return escape(alt)
        path = self._path(page, address)
        data = (self.root / path).read_bytes()
        name = f"assets/{posixpath.basename(path)}"
        self.assets[name] = data
        size = image_size(data)
        room = f' width="{size[0]}" height="{size[1]}"' if size else ""
        image = f'<img src="{escape(name)}" alt="{escape(alt)}"{room} loading="lazy">'
        if data[:4] != b"GIF8":
            return image
        still = name.removesuffix(".gif") + "-still.gif"
        self.assets[still] = first_frame(data)
        return (
            f'<picture><source media="(prefers-reduced-motion: reduce)" srcset="{escape(still)}">'
            f"{image}</picture>"
        )

    # Tools

    @staticmethod
    def _effect(tool: dict) -> tuple[str, str]:
        hints = tool["annotations"]
        if hints.get("readOnlyHint"):
            return "reads", "Only reads"
        if hints.get("destructiveHint", True):
            return "deletes", "Can delete or overwrite"
        return "edits", "Makes changes"

    @staticmethod
    def _choice(tool: dict) -> str | None:
        """The parameter that says what a tool shall do, if it does more than one thing."""
        schema = tool["inputSchema"]
        options = [name for name, spec in schema["properties"].items() if "enum" in spec]
        needed = [name for name in options if name in schema.get("required", ())]
        return next(iter([n for n in options if n == "action"] + needed), None)

    def _rack(self) -> str:
        rows = []
        for name, tool in self.tools.items():
            light, effect = self._effect(tool)
            choice = self._choice(tool)
            steps = []
            if choice:
                for value in tool["inputSchema"]["properties"][choice]["enum"]:
                    call = f'{name}({choice}="{value}")'
                    steps.append(
                        f'<a class="step" href="tools.html#{name}.{choice}.{escape(value)}" '
                        f'data-hint="{escape(call)}"><span>{escape(value)}</span></a>'
                    )
            else:
                steps.append(
                    f'<a class="step" href="tools.html#{name}.parameters" '
                    f'data-hint="{name}()"><span>parameters</span></a>'
                )
            if len(steps) > STEPS:
                raise ValueError(f"{name} has {len(steps)} steps and a row holds {STEPS}")
            steps += ['<span class="step off"></span>'] * (STEPS - len(steps))
            rows.append(
                f'<li><a class="channel" href="tools.html#{name}" '
                f'data-hint="{escape(tool["description"])}"><span class="led {light}"></span>{name}'
                f'<span class="unseen">, {effect.lower()}</span></a>'
                f'<div class="steps">{"".join(steps)}</div></li>'
            )
        return (
            '<section class="rack" aria-label="Tools">\n<ul>\n' + "\n".join(rows) + "\n</ul>\n"
            "<p>One row for each tool, one lit step for each thing it does.</p>\n<p>"
            '<span class="key"><span class="led reads"></span>Only reads</span> '
            '<span class="key"><span class="led edits"></span>Makes changes</span> '
            '<span class="key"><span class="led deletes"></span>Can delete or overwrite</span>'
            "</p>\n</section>\n"
        )

    @staticmethod
    def _takes(spec: dict) -> str:
        """The type of a parameter and its limits in words."""
        names = {"boolean": "true or false", "string": "text", "integer": "whole number"}

        def kind(part: dict, many: bool = False) -> str:
            if part.get("type") == "array":
                inner = kind(part.get("items") or {}, many=True)
                return f"list{'s' if many else ''} of {inner}"
            plural = {"string": "texts", "integer": "whole numbers", "number": "numbers"}
            if many:
                return plural.get(part.get("type"), "values")
            return names.get(part.get("type"), part.get("type", "any value"))

        text = kind(spec)
        low, high = spec.get("minimum"), spec.get("maximum")
        if low is not None and high is not None:
            text += f", {low} to {high}"
        elif low is not None:
            text += f", at least {low}"
        elif high is not None:
            text += f", at most {high}"
        return text

    def _fill_tools(self, page: Page) -> None:
        always = len(self.tools) - (OPT_IN in self.tools)
        parts = [
            '<h1 id="tools">Tools</h1>',
            f'<p class="lead">{always} tools are always there. One more, '
            f'<a href="#{OPT_IN}"><code>{OPT_IN}</code></a>, appears after '
            "<code>fl-mcp desktop on</code>. This page is made from the frozen "
            f'<a href="contract.html">contract</a>, so it lists what a client is given.</p>',
        ]
        page.headings = [(1, "Tools", "tools")]
        page.entries = [["Tools", "", page.path, "page", page.about]]
        for name, tool in self.tools.items():
            light, effect = self._effect(tool)
            schema = tool["inputSchema"]
            choice = self._choice(tool)
            facts = effect
            if tool["annotations"].get("idempotentHint") and light != "reads":
                facts += ". The same call twice does nothing more"
            page.headings.append((2, name, name))
            page.entries.append([name, "Tool", f"{page.path}#{name}", "tool", tool["description"]])
            rows = []
            for key, spec in schema["properties"].items():
                here = f"{name}.{key}"
                values = "".join(
                    f'<li id="{here}.{escape(str(v))}"><code>{escape(str(v))}</code></li>'
                    for v in spec.get("enum", ())
                )
                takes = f'<ul class="values">{values}</ul>' if values else escape(self._takes(spec))
                if key in schema.get("required", ()):
                    default = "required"
                elif "default" in spec:
                    default = (
                        f"<code>{escape(json.dumps(spec['default'], ensure_ascii=False))}</code>"
                    )
                else:
                    default = ""
                rows.append(
                    f'<tr><th scope="row" id="{here}"><code>{key}</code></th><td>{takes}</td>'
                    f"<td>{default}</td><td>{escape(spec.get('description', ''))}</td></tr>"
                )
                told = " ".join([spec.get("description", ""), *map(str, spec.get("enum", ()))])
                page.entries.append(
                    [f"{name} {key}", "Parameter", f"{page.path}#{here}", "parameter", told.strip()]
                )
                if key == choice:
                    page.entries += [
                        [f"{name} {key}={v}", "Call", f"{page.path}#{here}.{v}", "call", ""]
                        for v in spec["enum"]
                    ]
            parts.append(
                f'<section class="tool">\n<h2 id="{name}"><a href="#{name}"><code>{name}</code></a>'
                f'</h2>\n<p class="facts"><span class="led {light}"></span>{facts}.</p>\n'
                f"<p>{escape(tool['description'])}</p>\n"
                f'<div class="table" id="{name}.parameters" tabindex="0" role="region" '
                f'aria-label="Parameters of {name}">\n<table>\n<thead><tr>'
                '<th scope="col">Parameter</th><th scope="col">Takes</th>'
                '<th scope="col">Default</th><th scope="col">Meaning</th></tr></thead>\n<tbody>\n'
                + "\n".join(rows)
                + "\n</tbody>\n</table>\n</div>\n</section>"
            )
        page.body = "\n".join(parts)

    def _fill_guides(self, page: Page) -> None:
        rows = "\n".join(
            f'<li><a href="{guide.path}">{escape(guide.name)}</a><p>{escape(guide.about)}</p></li>'
            for guide in self.guides
        )
        page.headings = [(1, "Guides", "guides")]
        page.body = (
            f'<h1 id="guides">Guides</h1>\n<p class="lead">{len(self.guides)} guides tell a model '
            "how a job is done with the tools. They ship with the server, so an assistant reads "
            f'the same text as you do here.</p>\n<ul class="guides">\n{rows}\n</ul>'
        )

    # Search

    def _index(self) -> str:
        entries = []
        for page in self.pages:
            if page.entries is not None:
                entries += page.entries
                continue
            kind = "guide" if page in self.guides else "page"
            title, parent = page.headings[0][1], ""
            texts = section_texts(page.body)
            entries.append(
                [page.name, "Guide" if kind == "guide" else "", page.path, kind, page.about]
            )
            for level, text, anchor in page.headings[1:]:
                if level == 2:
                    parent = ""
                crumb = f"{page.name}, {parent}" if parent else page.name
                entries.append(
                    [text, crumb, f"{page.path}#{anchor}", "section", texts.get(anchor, "")[:160]]
                )
                if level == 2:
                    parent = text
            if not title:
                raise ValueError(f"{page.source} has no title")
        text = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
        for sign in "<\u2028\u2029":  # what could end the script or a line in it
            text = text.replace(sign, f"\\u{ord(sign):04x}")
        return f"{INDEX_START}{text};\n"

    # Frame

    def _contents(self, current: Page) -> str:
        def entry(page: Page) -> str:
            here = ' aria-current="page"' if page is current else ""
            return f'<a href="{page.path}"{here}>{escape(page.name)}</a>'

        out = []
        for group, pages in self.groups.items():
            rows = []
            for page in pages:
                inner = ""
                if page.source == GUIDES and (current is page or current in self.guides):
                    inner = "<ul>" + "".join(f"<li>{entry(g)}</li>" for g in self.guides) + "</ul>"
                rows.append(f"<li>{entry(page)}{inner}</li>")
            out.append(f"<h2>{group}</h2>\n<ul>\n" + "\n".join(rows) + "\n</ul>")
        return "\n".join(out)

    def _html(self, page: Page) -> str:
        at = self.pages.index(page)
        near = []
        if at:
            before = self.pages[at - 1]
            near.append(f'<a href="{before.path}">Previous: {escape(before.name)}</a>')
        if at + 1 < len(self.pages):
            following = self.pages[at + 1]
            near.append(
                f'<a class="next" href="{following.path}">Next: {escape(following.name)}</a>'
            )
        inner = [h for h in page.headings if h[0] in (2, 3)]
        if len(inner) > 30:
            inner = [h for h in inner if h[0] == 2]
        outline = "".join(
            f'<li class="level{level}"><a href="#{escape(anchor)}">{escape(text)}</a></li>'
            for level, text, anchor in inner
        )
        if outline:
            outline = f"<h2>On this page</h2>\n<ul>{outline}</ul>"
        title = "FL-MCP" if page.path == "index.html" else f"{page.name} | FL-MCP"
        kind = "tree" if page.source == GUIDES else "blob"
        return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{POLICY}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="{escape(page.about)}">
<title>{escape(title)}</title>
<link rel="icon" type="image/png" href="assets/favicon.png">
<link rel="stylesheet" href="assets/site.css">
<script defer src="{INDEX}"></script>
<script defer src="assets/search.js"></script>
<script defer src="assets/site.js"></script>
</head>
<body>
<a class="skip" href="#main">Skip to the text</a>
<header id="top">
<a class="brand" href="index.html">\
<img src="assets/logo.svg" alt="" width="28" height="28">FL-MCP</a>
<p class="hint" id="hint" aria-hidden="true">{escape(page.about)}</p>
<div class="search" role="search">
<input id="search" type="search" aria-label="Search" placeholder="Search" autocomplete="off" \
spellcheck="false" role="combobox" aria-autocomplete="list" aria-expanded="false" \
aria-controls="results">
<kbd>/</kbd>
<div id="results" role="listbox" aria-label="Results" hidden></div>
</div>
<a class="open" href="#contents">Contents</a>
</header>
<nav id="contents" aria-label="Contents">
<a class="close" href="#top">Close</a>
{self._contents(page)}
</nav>
<main id="main" tabindex="-1">
{page.body}
<footer>
<nav class="near" aria-label="Next and previous page">{"".join(near)}</nav>
<p>Made from \
<a href="{REPO}/{kind}/main/{page.source}" rel="noopener noreferrer">{page.source}</a> \
at version {__version__}. What is not released yet stands under Unreleased in the \
<a href="changelog.html">changelog</a>.</p>
</footer>
</main>
<nav class="outline" aria-label="On this page">
{outline}
</nav>
</body>
</html>
"""


def build(root: Path = ROOT) -> dict[str, bytes]:
    return Site(root).files()


# Checks

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
LOADS = {"src", "srcset", "poster", "data", "action", "formaction", "background", "ping"}
NETWORK = re.compile(
    r"https?:|//[a-z0-9-]+\.[a-z]|\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|"
    r"importScripts|Worker|eval|Function|innerHTML|outerHTML|insertAdjacentHTML)\b|\bimport\b"
)


class Reader(HTMLParser):
    """What a page loads, links to and calls its parts, with every fault in its markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[str] = []
        self.ids: list[str] = []
        self.links: list[str] = []
        self.loads: list[str] = []
        self.faults: list[str] = []
        self.count: dict[str, int] = {}
        self.policy = ""
        self.texts: dict[str, list[str]] = {}
        self._section = ""
        self._quiet = 0  # inside a heading, whose words are the title and not the text

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        got = dict(attrs)
        self.count[tag] = self.count.get(tag, 0) + 1
        if len(got) != len(attrs):
            self.faults.append(f"<{tag}> has an attribute twice")
        if "id" in got:
            self.ids.append(got["id"] or "")
        for name, value in got.items():
            if name.startswith("on") or name == "style":
                self.faults.append(f"<{tag}> has {name} in the page")
            if name in LOADS or (name == "href" and tag == "link"):
                self.loads.append(value or "")
        if tag == "a":
            if "a" in self.open:
                self.faults.append("a link inside a link")
            self.links.append(got.get("href") or "")
            if "://" in (got.get("href") or "") and "noopener" not in (got.get("rel") or ""):
                self.faults.append(f"link to {got['href']} without rel=noopener")
        if tag == "img" and "alt" not in got:
            self.faults.append(f"image {got.get('src')} without alt")
        if tag == "script" and "src" not in got:
            self.faults.append("a script in the page")
        if tag == "meta" and got.get("http-equiv") == "Content-Security-Policy":
            self.policy = got.get("content") or ""
        if tag in ("style", "iframe", "object", "embed", "base", "form"):
            self.faults.append(f"<{tag}> is not allowed")
        if re.fullmatch("h[1-6]", tag):
            self._quiet += 1
            self._section = got.get("id") or self._section
        if tag not in VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.open or self.open[-1] != tag:
            self.faults.append(f"</{tag}> closes {self.open[-1] if self.open else 'nothing'}")
        if tag in self.open:
            while self.open.pop() != tag:
                pass
        if re.fullmatch("h[1-6]", tag):
            self._quiet -= 1

    def handle_data(self, data: str) -> None:
        if not self._quiet:
            self.texts.setdefault(self._section, []).append(data)


def read(markup: str) -> Reader:
    reader = Reader()
    reader.feed(markup)
    reader.close()
    if reader.open:
        reader.faults.append(f"never closed: {', '.join(reader.open)}")
    return reader


def section_texts(body: str) -> dict[str, str]:
    """The words under each heading, by its anchor."""
    return {key: " ".join("".join(t).split()) for key, t in read(body).texts.items()}


def search_entries(files: dict[str, bytes]) -> list[list[str]]:
    text = files[INDEX].decode("utf-8")
    return json.loads(text.removeprefix(INDEX_START).removesuffix(";\n"))


def faults(files: dict[str, bytes], root: Path = ROOT) -> Iterator[str]:
    """Everything that is wrong with a built site."""
    pages = {
        name: read(data.decode("utf-8")) for name, data in files.items() if name.endswith(".html")
    }
    used = set()

    def missing(page: str, address: str) -> str | None:
        parts = urlsplit(address)
        target = unquote(parts.path) or page
        if target not in files:
            return f"{address} does not exist"
        if parts.fragment and unquote(parts.fragment) not in pages[target].ids:
            return f"{address}: no such place on the page"
        return None

    for name, page in pages.items():
        for fault in page.faults:
            yield f"{name}: {fault}"
        for one in ("h1", "title", "main", "html"):
            if page.count.get(one) != 1:
                yield f"{name}: {page.count.get(one, 0)} <{one}> instead of one"
        for twice in sorted({i for i in page.ids if page.ids.count(i) > 1}):
            yield f"{name}: id {twice} is used twice"
        if page.policy != POLICY:
            yield f"{name}: no policy that keeps the browser from other servers"
        for address in page.links:
            parts = urlsplit(address)
            if parts.scheme in ("http", "https") and parts.netloc:
                continue
            if parts.scheme or parts.netloc:
                yield f"{name}: link to {address}"
            elif fault := missing(name, address):
                yield f"{name}: link to {fault}"
        for address in page.loads:
            used.add(address)
            if urlsplit(address).scheme or address.startswith("/") or address not in files:
                yield f"{name}: loads {address}, which is not a file of the site"

    for name, data in files.items():
        if name.endswith(".css"):
            text = data.decode("utf-8")
            if "@import" in text:
                yield f"{name}: @import"
            for address in re.findall(r"""url\(\s*["']?([^"')]+)""", text):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), address))
                used.add(target)
                if target not in files:
                    yield f"{name}: loads {address}, which is not a file of the site"
        elif name.endswith(".js") and name != INDEX:
            for word in sorted(set(NETWORK.findall(data.decode("utf-8")))):
                yield f"{name}: uses {word}"
    for name in sorted(files.keys() - used - pages.keys()):
        yield f"{name}: no page uses it"

    found = set()
    for title, _, address, kind, _ in search_entries(files):
        found.add(address)
        if not title.strip() or kind not in KINDS:
            yield f"search: entry without a title or kind for {address}"
        if fault := missing("", address):
            yield f"search: {fault}"
    for name in pages:
        if name not in found:
            yield f"search: {name} cannot be found"

    tools = json.loads((root / CONTRACT).read_text(encoding="utf-8"))["schema"]["tools"]
    here = set(pages["tools.html"].ids)
    for tool, spec in tools.items():
        for part in ["", *(f".{key}" for key in spec["inputSchema"]["properties"])]:
            if tool + part not in here:
                yield f"tools.html: {tool + part} is not described"
    placed = {source for rows in SECTIONS.values() for source, *_ in rows}
    for path in sorted((root / "docs").glob("*.md")):
        source = f"docs/{path.name}"
        if (source in placed) == (source in NOT_ON_SITE):
            yield f"{source}: put it into SECTIONS or into NOT_ON_SITE"


KINDS = ("tool", "call", "parameter", "guide", "page", "section")


def write(files: dict[str, bytes], out: Path) -> list[Path]:
    """Write the site and return what else is in the folder."""
    for name, data in files.items():
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return [
        path
        for path in sorted(out.rglob("*"))
        if path.is_file() and path.relative_to(out).as_posix() not in files
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    todo = parser.add_mutually_exclusive_group(required=True)
    todo.add_argument("--out", type=Path, help="folder to write the site to")
    todo.add_argument("--check", action="store_true", help="write nothing, fail on any fault")
    args = parser.parse_args(argv)
    try:
        files = build()
    except ValueError as fault:
        print(fault)
        return 1
    bad = list(faults(files))
    if args.check and build() != files:
        bad.append("two builds of the same sources differ")
    for fault in bad:
        print(fault)
    if bad:
        print(f"{len(bad)} fault(s)")
        return 1
    size = sum(map(len, files.values()))
    pages = sum(name.endswith(".html") for name in files)
    print(f"{pages} pages, {len(search_entries(files))} search entries, {size / 1e6:.1f} MB")
    if args.out:
        for path in write(files, args.out):
            print(f"not part of the site, delete it if it is from an older build: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
