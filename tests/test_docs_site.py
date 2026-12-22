"""The documentation site: complete, whole, offline, the same every time, and safe to open."""

import hashlib
import html
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from fl_mcp import guides

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_docs.py"
SPEC = importlib.util.spec_from_file_location("build_docs_tested", SCRIPT)
docs = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = docs  # dataclasses look their module up
SPEC.loader.exec_module(docs)
docs.read = lru_cache(maxsize=None)(docs.read)  # the tests check one built site many times


@pytest.fixture(scope="module")
def site():
    return docs.build()


@pytest.fixture(scope="module")
def tools():
    return json.loads((ROOT / docs.CONTRACT).read_text(encoding="utf-8"))["schema"]["tools"]


def text_of(site, page):
    return html.unescape(re.sub(r"<[^>]*>", " ", site[page].decode("utf-8")))


def words(text):
    return " ".join(text.split())


def test_the_site_has_no_fault(site):
    assert list(docs.faults(site)) == []


def test_every_tool_parameter_value_and_default_is_on_the_reference_page(site, tools):
    assert len(tools) == 15
    page = docs.read(site["tools.html"].decode("utf-8"))
    shown = words(text_of(site, "tools.html"))
    for name, tool in tools.items():
        assert name in page.ids
        assert words(tool["description"]) in shown
        for key, spec in tool["inputSchema"]["properties"].items():
            assert f"{name}.{key}" in page.ids
            assert words(spec.get("description", "")) in shown
            for value in spec.get("enum", ()):
                assert f"{name}.{key}.{value}" in page.ids
    row = site["tools.html"].decode("utf-8").split('id="fl_mix.seconds"')[1].split("</tr>")[0]
    assert "number, 1 to 30" in row and "<code>6.0</code>" in row
    row = site["tools.html"].decode("utf-8").split('id="fl_list.kind"')[1].split("</tr>")[0]
    assert "<td>required</td>" in row


def test_the_rack_leads_to_every_call(site, tools):
    home = docs.read(site["index.html"].decode("utf-8"))
    for name, tool in tools.items():
        assert f"tools.html#{name}" in home.links
        for value in tool["inputSchema"]["properties"].get("action", {}).get("enum", ()):
            assert f"tools.html#{name}.action.{value}" in home.links


def test_every_guide_is_there_with_its_tables_filled_in(site):
    links = docs.read(site["guides.html"].decode("utf-8")).links
    for key in guides.TOPICS:
        assert f"guide-{key}.html" in links
        shown = words(text_of(site, f"guide-{key}.html"))
        assert "{{" not in shown
        first = guides.body(key).split("\n\n")[1]
        assert words(re.sub(r"[`*]", "", first))[:60] in shown.replace(" ,", ",") or "|" in first


def test_no_markdown_is_left_in_the_text(site):
    for name, data in site.items():
        if name.endswith(".html"):
            text = re.sub(r"<(pre|code)\b.*?</\1>", "", data.decode("utf-8"), flags=re.S)
            text = html.unescape(re.sub(r"<[^>]*>", "", text))
            assert not re.search(r"\*\*|\]\(|`|\ue000|^\s*\|", text, flags=re.M), name


def test_the_page_can_load_nothing_from_another_server(site):
    for name, data in site.items():
        if name.endswith(".html"):
            page = docs.read(data.decode("utf-8"))
            assert page.loads and all(address in site for address in page.loads)
            assert page.policy.startswith("default-src 'none';")
            assert "http" not in page.policy and "unsafe" not in page.policy
        elif name.endswith(".css"):
            assert not re.search(r"https?:|//|@import", data.decode("utf-8"))


def test_the_same_sources_give_the_same_bytes_in_every_process(site, tmp_path):
    runs = [
        subprocess.Popen(
            [sys.executable, str(SCRIPT), "--out", str(tmp_path / seed)],
            env={"PYTHONHASHSEED": seed, "SYSTEMROOT": "C:\\Windows", "PYTHONUTF8": utf8},
            cwd=tmp_path,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        for seed, utf8 in (("1", "0"), ("2", "1"))
    ]
    for run in runs:
        out = run.communicate(timeout=60)[0]
        assert run.returncode == 0, out
    for seed in ("1", "2"):
        folder = tmp_path / seed
        written = {
            p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*")
            if p.is_file()
        }
        assert written == {name: hashlib.sha256(data).hexdigest() for name, data in site.items()}


def test_other_files_in_the_folder_are_named_and_kept(site, tmp_path):
    (tmp_path / "mine.txt").write_text("mine")
    assert docs.write(site, tmp_path) == [tmp_path / "mine.txt"]
    assert (tmp_path / "mine.txt").read_text() == "mine"


def test_the_check_fails_and_writes_nothing_when_something_is_wrong(
    site, tmp_path, monkeypatch, capsys
):
    broken = {**site, "index.html": site["index.html"].replace(b"tools.html#fl_mix", b"gone.html")}
    monkeypatch.setattr(docs, "build", lambda: broken)
    assert docs.main(["--check"]) == 1
    assert "link to gone.html does not exist" in capsys.readouterr().out
    assert docs.main(["--out", str(tmp_path / "site")]) == 1
    assert not (tmp_path / "site").exists()
    builds = iter([site, {**site, "x": b""}])
    monkeypatch.setattr(docs, "build", lambda: next(builds))
    assert docs.main(["--check"]) == 1
    assert "differ" in capsys.readouterr().out


END = b"</main>"
PAGE_FAULTS = {
    "missing page": (b'<a href="nowhere.html">x</a>', "nowhere.html does not exist"),
    "missing place": (b'<a href="tools.html#fl_nothing">x</a>', "no such place"),
    "missing place here": (b'<a href="#nothing">x</a>', "no such place"),
    "script link": (b'<a href="javascript:alert(1)">x</a>', "link to javascript:"),
    "bare host": (b'<a href="//evil.example/x">x</a>', "link to //evil.example"),
    "no noopener": (b'<a href="https://a.example/">x</a>', "without rel=noopener"),
    "outside image": (b'<img alt="" src="https://a.example/x.png">', "loads https://a.example"),
    "outside set": (b'<img alt="" srcset="https://a.example/x.png">', "loads https://a.example"),
    "outside style": (b'<link rel="stylesheet" href="//cdn.example/a.css">', "loads //cdn"),
    "outside script": (b'<script src="https://cdn.example/a.js"></script>', "loads https://cdn"),
    "absolute path": (b'<img alt="" src="/assets/logo.svg">', "loads /assets"),
    "script in page": (b"<script>1</script>", "a script in the page"),
    "handler": (b'<b onclick="x()">x</b>', "onclick"),
    "style in page": (b'<b style="color:red">x</b>', "has style"),
    "frame": (b'<iframe src="index.html"></iframe>', "<iframe> is not allowed"),
    "no alt": (b'<img src="assets/logo.svg">', "without alt"),
    "twice the id": (b'<b id="main">x</b>', "id main is used twice"),
    "open tag": (b"<b>x", "closes b"),
    "second title": (b"<h1>x</h1>", "2 <h1>"),
    "link in link": (b'<a href="#main"><a href="#main">x</a></a>', "a link inside a link"),
}


@pytest.mark.parametrize("case", PAGE_FAULTS)
def test_a_fault_on_a_page_is_found(site, case):
    extra, said = PAGE_FAULTS[case]
    page = site["contract.html"].replace(END, extra + END)
    found = list(docs.faults({**site, "contract.html": page}))
    assert any(said in fault for fault in found), found


def changed(site, name, old, new):
    assert old in site[name]
    return {**site, name: site[name].replace(old, new)}


@pytest.mark.parametrize(
    ("name", "old", "new", "said"),
    [
        ("assets/site.css", b'url("inter-400.woff2")', b"url(https://a.example/i)", "loads https:"),
        ("assets/site.css", b":root {", b'@import "x.css";\n:root {', "@import"),
        ("assets/site.js", b'"use strict";', b'fetch("x");', "uses fetch"),
        ("assets/site.js", b"textContent = text", b"innerHTML = text", "uses innerHTML"),
        ("assets/search.js", b'"use strict";', b'"https://a.example";', "uses https:"),
        ("contract.html", b"default-src 'none'", b"default-src *", "no policy"),
        ("tools.html", b'id="fl_mix.seconds"', b"", "fl_mix.seconds is not described"),
        ("tools.html", b'id="fl_desk"', b"", "fl_desk is not described"),
        ("assets/search-index.js", b'tools.html#fl_mix"', b'tools.html#fl_mux"', "no such place"),
        ("assets/search-index.js", b'"roadmap.html"', b'"index.html"', "roadmap.html cannot be"),
        ("assets/search-index.js", b'"tool"', b'"gadget"', "without a title or kind"),
    ],
)
def test_a_fault_in_another_file_is_found(site, name, old, new, said):
    found = list(docs.faults(changed(site, name, old, new)))
    assert any(said in fault for fault in found), found


def test_a_file_nobody_uses_and_a_document_nobody_placed_are_found(site, monkeypatch):
    assert "assets/x.png: no page uses it" in docs.faults({**site, "assets/x.png": b""})
    monkeypatch.setattr(docs, "NOT_ON_SITE", docs.NOT_ON_SITE - {"docs/RESEARCH.md"})
    assert any("docs/RESEARCH.md: put it into" in fault for fault in docs.faults(site))


# Sources


def render(text, source="docs/CONTRACT.md"):
    site = docs.Site()
    page = site.by_source[source]
    site._fill_document(page, text)
    return page.body


@pytest.mark.parametrize(
    "address",
    [
        "nowhere.md",
        "../../outside.md",
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "data:text/html,x",
        "file:///etc/passwd",
        "//evil.example/x",
        "vbscript:x",
        "/etc/passwd",
        "/",
    ],
)
def test_a_document_cannot_link_to_a_missing_file_or_run_something(address):
    said = "no web address" if ":" in address or address.startswith("//") else "not in the repos"
    with pytest.raises(ValueError, match=said):
        render(f"[x]({address})")
    with pytest.raises((ValueError, OSError)):
        render(f"![x]({address})")


def test_a_fault_names_the_document(monkeypatch):
    site = docs.Site()
    real = site._read
    monkeypatch.setattr(
        site, "_read", lambda path: "[x](gone.md)" if path == "docs/ROADMAP.md" else real(path)
    )
    with pytest.raises(ValueError, match="docs/ROADMAP.md: link to gone.md"):
        site.files()


def test_links_lead_to_pages_and_everything_else_to_the_repository():
    out = render(
        "[a](MIGRATION.md#after) [b](../CHANGELOG.md) [c](RESEARCH.md) [d](../src) "
        "`docs/ROADMAP.md` `fl_mix` `fl_mix(x)`"
    )
    assert '<a href="migration.html#after">a</a>' in out
    assert '<a href="changelog.html">b</a>' in out
    assert f'<a href="{docs.REPO}/blob/main/docs/RESEARCH.md" rel="noopener noreferrer">c' in out
    assert f'<a href="{docs.REPO}/tree/main/src" rel="noopener noreferrer">d</a>' in out
    assert '<a href="roadmap.html"><code>docs/ROADMAP.md</code></a>' in out
    assert '<a href="tools.html#fl_mix"><code>fl_mix</code></a> <code>fl_mix(x)</code>' in out


HOSTILE = '<script>alert(1)</script><img src=x onerror="x()"> & \'s\' " onfocus="x()'


@pytest.mark.parametrize(
    "text",
    [
        "{}",
        "# {}",
        "- {}",
        "> {}",
        "**{}**",
        "`{}`",
        "```\n{}\n```",
        "| a |\n| --- |\n| {} |",
        "| {} |\n| --- |\n| a |",
        "[{}](#x)",
        "![{}](assets/fl-mcp-bridge-speed.png)",
        "[x](https://a.example/{})",
    ],
)
def test_html_in_a_document_is_shown_and_never_run(text):
    hostile = HOSTILE.replace(" ", "+") if "example" in text else HOSTILE
    page = docs.read(render(text.replace("{}", hostile)))
    assert page.faults == []
    assert set(page.count) <= set("p h1 ul li strong code pre div table thead tbody tr th td a img "
                                  "blockquote".split())  # fmt: skip
    assert page.count.get("img", 0) == text.startswith("!")


def test_html_in_a_code_fence_language_or_the_contract_is_shown_and_never_run(monkeypatch):
    with pytest.raises(ValueError, match="without an end"):
        render("```py\nx")
    site = docs.Site()
    bad = '"><script>alert(1)</script>'
    tool = {
        "description": bad,
        "annotations": site.tools["fl_mix"]["annotations"],
        "inputSchema": {
            "properties": {"action": {"enum": [bad], "default": bad, "description": bad}}
        },
    }
    site.tools = {**site.tools, "fl_bad": tool}
    files = site.files()
    for name in ("tools.html", "index.html"):
        page = docs.read(files[name].decode("utf-8"))
        assert page.faults == [] and page.count["script"] == 3
    assert b"<script" not in files[docs.INDEX]
    assert [bad in entry[4] for entry in docs.search_entries(files) if entry[0] == "fl_bad"] == [
        True
    ]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("| a | b |\n| --- | --- |\n| 1 |", "1 cells instead of 2"),
        ("| a | b |\n| --- | --- |\n| 1 | 2 | 3 |", "3 cells instead of 2"),
        ("```\nopen", "without an end"),
        ("x \ue000 y", "needs for itself"),
        ("![](assets/fl-mcp-bridge-speed.png)", "no description"),
    ],
)
def test_what_github_would_show_differently_stops_the_build(text, said):
    with pytest.raises(ValueError, match=said):
        render(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a\nb", "<p>a\nb</p>"),
        ("- a\n  226. b", "<ul>\n<li>a\n226. b</li>\n</ul>"),
        ("3. a\n4. b", '<ol start="3">\n<li>a</li>\n<li>b</li>\n</ol>'),
        ("- a\n  - b\n- c", "<ul>\n<li>a\n<ul>\n<li>b</li>\n</ul></li>\n<li>c</li>\n</ul>"),
        ("- a\n\n- b", "<ul>\n<li><p>a</p></li>\n<li><p>b</p></li>\n</ul>"),
        ("*a* _b_ **c**", "<p><em>a</em> <em>b</em> <strong>c</strong></p>"),
        ("a*b*c d_e_f 2 * 3 * 4", "<p>a*b*c d_e_f 2 * 3 * 4</p>"),
        ("[a](https://a.example/b_(c))", '<p><a href="https://a.example/b_(c)" '
         'rel="noopener noreferrer">a</a></p>'),
        ("`` a ` b `` \\*c\\*", "<p><code>a ` b</code> *c*</p>"),
        ("`**a**` **`b`**", "<p><code>**a**</code> <strong><code>b</code></strong></p>"),
        ("---", "<hr>"),
        ("## A b\n## A b", '<h2 id="a-b"><a href="#a-b">A b</a></h2>\n'
         '<h2 id="a-b-1"><a href="#a-b-1">A b</a></h2>'),
        ("see https://a.example/x, ok", '<p>see <a href="https://a.example/x" '
         'rel="noopener noreferrer">https://a.example/x</a>, ok</p>'),
        ("[![Badge](https://a.example/b.svg)](https://a.example/)",
         '<p><a href="https://a.example/" rel="noopener noreferrer">Badge</a></p>'),
    ],
)  # fmt: skip
def test_markdown_reads_as_on_github(text, expected):
    assert render(text) == expected


@pytest.mark.parametrize(
    "text", ["[`fl_mix` *x*](MIGRATION.md)", "## `fl_mix` [x](MIGRATION.md)", "# `fl_mix`"]
)
def test_a_link_never_stands_inside_a_link(text):
    page = docs.read(render(text))
    assert page.faults == [] and page.count.get("a", 0) == (not text.startswith("# "))
    assert page.count["code"] == 1


def test_a_table_keeps_pipes_in_cells_and_the_side_of_a_column():
    out = render("| a | b |\n| :-: | --: |\n| `x\\|y` | 1 |")
    assert '<td class="middle"><code>x|y</code></td><td class="right">1</td>' in out


def test_somebody_who_asked_for_less_motion_gets_a_still(site):
    moving = site["assets/fl-mcp-rollback-demo.gif"]
    still = site["assets/fl-mcp-rollback-demo-still.gif"]
    assert still[:-1] == moving[: len(still) - 1] and still.endswith(b";")
    assert docs.image_size(still) == docs.image_size(moving)
    assert len(still) < len(moving) / 5
    assert b'media="(prefers-reduced-motion: reduce)"' in site["index.html"]


# Search


def test_the_search_index_is_data_that_cannot_end_its_script(site):
    text = site[docs.INDEX].decode("utf-8")
    assert text.startswith("globalThis.SEARCH_INDEX = [[") and text.endswith("]];\n")
    assert "<" not in text and "\u2028" not in text and "\u2029" not in text
    entries = docs.search_entries(site)
    assert all(len(entry) == 5 and all(isinstance(x, str) for x in entry) for entry in entries)
    assert len({(entry[0], entry[2]) for entry in entries}) == len(entries)


QUERIES = {
    "fl_mix": "tools.html#fl_mix",
    "MIX": "tools.html#fl_mix",
    "sidechain": "tools.html#fl_mix.action.sidechain",
    "rollback": "tools.html#fl_transport.action.rollback",
    "fl_audio path": "tools.html#fl_audio.path",
    "drums groov": "guide-drums.html",
    "vocal": "guide-vocal.html",
    "verify": "verify.html",
    "changelog": "changelog.html",
    "frozen parts": "contract.html",
    "": None,
    " / ": None,
    "zzzqqq": None,
    "<img onerror=x>": None,
}


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_the_search_finds_what_is_asked_for(site):
    program = "\n".join(
        [
            site[docs.INDEX].decode("utf-8"),
            site["assets/search.js"].decode("utf-8"),
            f"const asked = {json.dumps(list(QUERIES))};",
            "const start = performance.now();",
            "const found = asked.map((q) => findEntries(globalThis.SEARCH_INDEX, q, 12));",
            "const took = (performance.now() - start) / asked.length;",
            "console.log(JSON.stringify({ found, took }));",
        ]
    )
    done = subprocess.run(["node", "-"], input=program.encode(), capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr.decode()
    answer = json.loads(done.stdout)
    for (query, expected), entries in zip(QUERIES.items(), answer["found"], strict=True):
        assert len(entries) <= 12
        if expected is None:
            assert entries == [], query
        else:
            top = [entry[2] for entry in entries[:3]]
            assert any(t.startswith(expected) for t in top), (query, top)
    assert answer["took"] < 50  # ms


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("name", ["site.js", "search.js"])
def test_the_scripts_are_valid(name):
    path = ROOT / "scripts" / "docs_site" / name
    done = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# Look


def test_the_colours_are_the_studios_and_text_can_be_read():
    css = (ROOT / "scripts" / "docs_site" / "site.css").read_text(encoding="utf-8")
    colours = dict(re.findall(r"--(\w+): (#[0-9a-f]{6});", css))
    assert colours["bg"] == "#0e1013" and colours["panel"] == "#16181d"
    assert colours["line"] == "#2a2d34" and colours["accent"] == "#ff7a2f"
    assert "gradient" not in css and "tabular-nums" in css and ":focus-visible" in css

    def light(colour):
        parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    for front in ("ink", "text", "muted", "accent"):
        for back in ("well", "bg", "panel", "raised"):
            assert (light(colours[front]) + 0.05) / (light(colours[back]) + 0.05) >= 4.5, front


def test_the_built_site_is_not_committed():
    assert "site/" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()
