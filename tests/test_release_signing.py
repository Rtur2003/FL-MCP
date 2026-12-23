"""The checksums of a release, the signing steps of its workflow and the document about both."""

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import minyaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
ON_TAG = "startsWith(github.ref, 'refs/tags/v')"
FILES = {"fl-mcp-1.0.0.mcpb": b"bundle", "fl_mcp-1.0.0.tar.gz": b"source", "x.zip": b"zip"}


def load(name):
    spec = importlib.util.spec_from_file_location(
        f"{name}_tested", ROOT / "packaging" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load("verify_release")


def line(name, data=None):
    return f"{hashlib.sha256(FILES[name] if data is None else data).hexdigest()}  {name}"


@pytest.fixture
def folder(tmp_path):
    out = tmp_path / "release"
    out.mkdir()
    for name, data in FILES.items():
        (out / name).write_bytes(data)
    sums = "\n".join(line(name) for name in sorted(FILES)) + "\n"
    (out / "SHA256SUMS.txt").write_bytes(sums.encode())
    return out


def add(folder, text):
    sums = folder / "SHA256SUMS.txt"
    sums.write_bytes(sums.read_bytes() + text.encode())


def test_a_whole_release_passes(folder, capsys):
    assert check.verify(folder) == (sorted(FILES), [])
    (folder / "RELEASE_NOTES.md").write_text("notes")  # the text of the page, not a download
    assert check.verify(folder) == (sorted(FILES), [])
    assert check.main([str(folder)]) == 0
    assert "3 file(s) match SHA256SUMS.txt." in capsys.readouterr().out


def test_a_list_written_by_windows_or_in_binary_mode_passes(folder):
    sums = folder / "SHA256SUMS.txt"
    sums.write_bytes(sums.read_bytes().replace(b"\n", b"\r\n").replace(b"  x.zip", b" *x.zip"))
    assert check.verify(folder) == (sorted(FILES), [])


def test_changed_missing_and_unlisted_files_are_refused(folder, capsys):
    (folder / "x.zip").write_bytes(b"ziP")
    (folder / "fl_mcp-1.0.0.tar.gz").unlink()
    (folder / "extra.exe").write_bytes(b"?")
    (folder / ".gitignore").write_bytes(b"*")
    (folder / "more").mkdir()
    good, problems = check.verify(folder)
    assert good == ["fl-mcp-1.0.0.mcpb"]
    assert problems == [
        "fl_mcp-1.0.0.tar.gz: missing",
        "x.zip: does not match its checksum",
        ".gitignore: not in SHA256SUMS.txt",
        "extra.exe: not in SHA256SUMS.txt",
        "more: not in SHA256SUMS.txt",
    ]
    assert check.main([str(folder)]) == 1
    out = capsys.readouterr().out
    assert "Do not use this folder: 5 problem(s)." in out and "match SHA256SUMS" not in out


def test_one_changed_byte_in_a_large_file_is_found(folder):
    data = bytearray(3 * (1 << 20) + 5)
    (folder / "big.zip").write_bytes(data)
    add(folder, line("big.zip", bytes(data)) + "\n")
    assert check.verify(folder)[1] == []
    data[-1] = 1
    (folder / "big.zip").write_bytes(data)
    assert check.verify(folder)[1] == ["big.zip: does not match its checksum"]


@pytest.mark.parametrize("twin", ["x.zip", "X.ZIP"])
def test_a_file_listed_twice_is_refused(folder, twin):
    add(folder, f"{'0' * 64}  {twin}\n")
    assert check.verify(folder)[1] == [f"SHA256SUMS.txt line 4: {twin} is listed twice"]


@pytest.mark.parametrize(
    "name",
    [
        "../secret.zip",
        "..",
        ".",
        "a/../x.zip",
        "sub/x.zip",
        "..\\secret.zip",
        "\\\\host\\share\\x.zip",
        "/etc/passwd",
        "C:\\x.zip",
        "C:x.zip",
        "x.zip:stream",
        "~/x.zip",
        ".hidden",
        "x.zip.",
        "x.zip ",
        " x.zip",
        "x\x00.zip",
        "x\u202egnp.zip",
        "SHA256SUMS.txt",
    ],
)
def test_a_name_that_is_no_plain_file_name_is_refused(folder, name, monkeypatch):
    (folder.parent / "secret.zip").write_bytes(b"secret")
    opened = []
    real = check.digest_of
    monkeypatch.setattr(check, "digest_of", lambda path: opened.append(path) or real(path))
    add(folder, f"{hashlib.sha256(b'secret').hexdigest()}  {name}\n")
    _, problems = check.verify(folder)
    assert problems == [f"SHA256SUMS.txt line 4: {name!r} is not the name of a release file"]
    assert {path.name for path in opened} == set(FILES)
    assert {path.parent for path in opened} == {folder}


@pytest.mark.parametrize(
    "bad",
    ["", "x.zip", f"{'0' * 63}  y.zip", f"{'A' * 64}  y.zip", f"{'0' * 64} y.zip", f"{'0' * 64}  "],
)
def test_a_line_that_is_no_checksum_is_refused(folder, bad):
    add(folder, bad + "\n")
    assert check.verify(folder)[1] == ["SHA256SUMS.txt line 4: not a checksum line"]


def test_a_folder_without_a_usable_list_is_refused(folder, tmp_path):
    sums = folder / "SHA256SUMS.txt"
    sums.write_bytes(b"")
    assert "SHA256SUMS.txt is empty" in check.verify(folder)[1]
    sums.write_bytes(b"\xff\xfe")
    assert check.verify(folder) == ([], ["SHA256SUMS.txt is not a text file"])
    sums.unlink()
    assert check.verify(folder) == ([], [f"SHA256SUMS.txt is not in {folder}"])
    sums.mkdir()
    assert check.verify(folder) == ([], [f"SHA256SUMS.txt is not in {folder}"])
    assert check.main([str(tmp_path / "nowhere")]) == 1


def test_links_and_folders_do_not_stand_in_for_files(folder):
    (folder / "x.zip").unlink()
    (folder / "x.zip").mkdir()
    (folder / "RELEASE_NOTES.md").mkdir()
    assert check.verify(folder)[1] == [
        "x.zip: a link or a folder, not a file",
        "RELEASE_NOTES.md: not in SHA256SUMS.txt",
    ]
    (folder / "x.zip").rmdir()
    (folder / "RELEASE_NOTES.md").rmdir()
    (folder.parent / "x.zip").write_bytes(FILES["x.zip"])
    try:
        (folder / "x.zip").symlink_to(folder.parent / "x.zip")
    except OSError:
        pytest.skip("this account may not make links")
    assert check.verify(folder)[1] == ["x.zip: a link or a folder, not a file"]


def test_a_part_of_a_release_needs_the_option(folder, capsys):
    (folder / "x.zip").unlink()
    assert check.main([str(folder)]) == 1
    assert check.main([str(folder), "--partial"]) == 0
    (folder / "extra.exe").write_bytes(b"?")
    assert check.main([str(folder), "--partial"]) == 1
    for name in ("extra.exe", *list(FILES)[:2]):
        (folder / name).unlink()
    capsys.readouterr()
    assert check.main([str(folder), "--partial"]) == 1  # nothing was checked, so nothing is proven
    assert "none of the files" in capsys.readouterr().out


def test_what_the_build_writes_passes_the_check(tmp_path, monkeypatch):
    pytest.importorskip("tomllib")
    build = load("build_release")

    def uv(command, **_):
        out = Path(command[command.index("--out-dir") + 1])
        (out / f"fl_mcp-{build.__version__}.tar.gz").write_bytes(b"source")
        (out / f"fl_mcp-{build.__version__}-py3-none-any.whl").write_bytes(b"wheel")
        (out / ".gitignore").write_text("*")

    monkeypatch.setattr(build.shutil, "which", lambda name: name)
    monkeypatch.setattr(build.subprocess, "run", uv)
    built = build.build_release(tmp_path / "dist")
    good, problems = check.verify(tmp_path / "dist")
    assert problems == []
    assert len(good) == 5 == len(built) - 2
    sums = (tmp_path / "dist" / "SHA256SUMS.txt").read_bytes()
    assert b"\r" not in sums  # sha256sum -c would look for "name\r"
    assert "docs/VERIFY.md" in (tmp_path / "dist" / "RELEASE_NOTES.md").read_text(encoding="utf-8")


def test_the_build_keeps_an_ignore_file_that_is_not_uvs(tmp_path, monkeypatch):
    pytest.importorskip("tomllib")
    build = load("build_release")
    (tmp_path / ".gitignore").write_text("dist/\n")
    monkeypatch.setattr(build.shutil, "which", lambda name: name)
    monkeypatch.setattr(build.subprocess, "run", lambda *a, **k: None)
    build.build_python_dists(tmp_path)
    assert (tmp_path / ".gitignore").read_text() == "dist/\n"


# The workflow


@pytest.fixture(scope="module")
def release():
    return minyaml.load(WORKFLOWS / "release.yml")


@pytest.fixture(scope="module")
def steps(release):
    return release["jobs"]["publish-release"]["steps"]


def position(steps, word):
    found = [i for i, s in enumerate(steps) if word in (s.get("uses") or "") + (s.get("run") or "")]
    assert len(found) == 1, (word, found)
    return found[0]


def patterns(text):
    return {Path(part).name for part in re.findall(r"release-assets/[^\s;\\\"]+", text)}


def test_only_the_publishing_job_may_write_and_only_what_it_needs(release):
    assert release["permissions"] == {"contents": "read"}
    assert release["on"]["push"]["tags"] == ["v*"]
    jobs = release["jobs"]
    assert jobs["publish-release"]["permissions"] == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }
    assert jobs["mcp-registry"]["permissions"] == {"id-token": "write", "contents": "read"}
    assert jobs["mcp-registry"]["needs"] == "publish-release"
    assert all("permissions" not in jobs[j] for j in ("build-universal", "build-native-apps"))


def test_every_tag_signs_every_file_it_publishes(steps):
    signing = steps[position(steps, "actions/attest@")]
    publishing = steps[position(steps, "action-gh-release@")]
    assert signing["if"] == publishing["if"] == ON_TAG
    signed = patterns(signing["with"]["subject-path"])
    assert signed == patterns(publishing["with"]["files"])
    assert signed == {"*.whl", "*.tar.gz", "*.mcpb", "*.zip", "SHA256SUMS.txt"}
    checking = steps[position(steps, "--bundle")]
    assert patterns(checking["run"]) == signed
    assert signing["id"] == "attest"
    assert checking["env"]["BUNDLE"] == "${{ steps.attest.outputs.bundle-path }}"
    for step in steps:
        assert "continue-on-error" not in step


def test_nothing_is_published_before_it_is_checked(steps):
    order = [
        "actions/checkout@",
        "actions/download-artifact@",
        "sha256sum *.whl",
        "verify_release.py release-assets",
        "actions/attest@",
        "--bundle",
        "action-gh-release@",
        "gh release download",
    ]
    places = [position(steps, word) for word in order]
    assert places == sorted(places) and len(places) == len(steps)
    after = steps[-1]["run"]
    assert "verify_release.py published" in after and "gh attestation verify" in after


def test_the_signature_check_names_this_workflow_and_this_tag(steps):
    script = steps[position(steps, "--bundle")]["run"]
    assert '--repo "$GITHUB_REPOSITORY"' in script
    assert '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/release.yml"' in script
    assert '--source-ref "$GITHUB_REF"' in script
    assert "--deny-self-hosted-runners" in script


def test_the_workflows_need_no_stored_key_and_put_no_outside_text_into_a_shell():
    for path in (WORKFLOWS / "release.yml", WORKFLOWS / "docs.yml"):
        assert "secrets." not in path.read_text(encoding="utf-8")
        for job in minyaml.load(path)["jobs"].values():
            for step in job.get("steps", ()):
                assert set(re.findall(r"\$\{\{ *(\w+)", step.get("run") or "")) <= {"matrix"}
                owner, _, version = (step.get("uses") or "actions/@v0").partition("@")
                if not owner.startswith("actions/"):  # others are held to one commit
                    assert re.fullmatch(r"[0-9a-f]{40}", version), owner


# "bash" on Windows can be the one of WSL, which GitHub's machines have without a Linux in it
needs_bash = pytest.mark.skipif(
    os.name == "nt" and "FL_MCP_BASH" not in os.environ, reason="needs bash"
)


@needs_bash
@pytest.mark.parametrize(("bad", "code"), [("", 0), ("x.zip", 1), ("SHA256SUMS.txt", 1)])
def test_one_bad_signature_stops_the_release(steps, tmp_path, bad, code):
    """Runs the step itself with a gh that refuses one file."""
    assets = tmp_path / "release-assets"
    assets.mkdir()
    for name in ("a.whl", "b.tar.gz", "c.mcpb", "x.zip", "z.zip", "SHA256SUMS.txt"):
        (assets / name).write_bytes(b"")
    script = f'gh() {{ echo "$3"; [ "$3" != "release-assets/{bad}" ]; }}\n'
    script += steps[position(steps, "--bundle")]["run"]
    (tmp_path / "step.sh").write_text(script, encoding="utf-8", newline="\n")
    bash = os.environ.get("FL_MCP_BASH") or "bash"
    done = subprocess.run([bash, "-e", "step.sh"], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == code, done.stderr
    assert bad or len(done.stdout.split()) == 6


def test_the_docs_workflow_checks_before_it_uploads_and_deploys_only_main():
    docs = minyaml.load(WORKFLOWS / "docs.yml")
    assert docs["on"] == {
        "push": {"branches": ["main"]},
        "pull_request": None,
        "workflow_dispatch": None,
    }
    assert docs["permissions"] == {"contents": "read"}
    build, deploy = docs["jobs"]["build"], docs["jobs"]["deploy"]
    assert "permissions" not in build
    runs = [step.get("run") or step.get("uses") for step in build["steps"]]
    assert runs == [
        "actions/checkout@v4",
        "python3 scripts/build_docs.py --check",
        "python3 scripts/build_docs.py --out site",
        "actions/upload-pages-artifact@v5",
    ]
    assert build["steps"][-1]["with"]["path"] == "site"
    assert deploy["needs"] == "build"
    assert deploy["if"] == "github.ref == 'refs/heads/main'"
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    assert deploy["environment"]["name"] == "github-pages"
    asks, publishes = deploy["steps"]
    assert asks["id"] == "pages" and publishes["uses"] == "actions/deploy-pages@v5"
    assert publishes["if"] == "steps.pages.outputs.on == 'true'"


@needs_bash
@pytest.mark.parametrize(
    ("answer", "code", "on"),
    [
        ('echo "{}"', 0, "on=true\n"),
        ('echo "gh: Not Found (HTTP 404)" >&2; return 1', 0, ""),
        ('echo "gh: Bad gateway (HTTP 502)" >&2; return 1', 1, ""),
    ],
)
def test_the_site_waits_for_github_pages_without_a_failure(tmp_path, answer, code, on):
    ask = minyaml.load(WORKFLOWS / "docs.yml")["jobs"]["deploy"]["steps"][0]
    script = f"gh() {{ {answer}; }}\n{ask['run']}"
    (tmp_path / "step.sh").write_text(script, encoding="utf-8", newline="\n")
    (tmp_path / "out").write_text("", encoding="utf-8")
    done = subprocess.run(
        [os.environ.get("FL_MCP_BASH") or "bash", "-e", "step.sh"],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_REPOSITORY": "a/b", "GITHUB_OUTPUT": "out"},
        capture_output=True,
        text=True,
    )
    assert done.returncode == code, done.stdout + done.stderr
    assert (tmp_path / "out").read_text(encoding="utf-8") == on
    assert ("::notice::" in done.stdout) == (code == 0 and not on)


# The document


def blocks(language):
    text = (ROOT / "docs" / "VERIFY.md").read_text(encoding="utf-8")
    found = re.findall(r"^```(\w*)\n(.*?)^```$", text, flags=re.M | re.S)
    return [body for name, body in found if name == language]


def test_the_document_checks_against_the_workflow_that_signs():
    commands = " ".join(blocks(""))
    assert "gh attestation verify FILE --repo Rtur2003/FL-MCP" in commands
    signer = re.search(r"--signer-workflow Rtur2003/FL-MCP/(\S+)", commands)[1]
    assert (ROOT / signer).is_file()
    assert "python packaging/verify_release.py FOLDER" in commands
    assert "docs/VERIFY.md" in (ROOT / "README.md").read_text(encoding="utf-8")


def run_document(folder, command):
    # Windows PowerShell finds none of its commands on the module path of a PowerShell 7 around it
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=60, env=env)
    return done.returncode, done.stdout + done.stderr


@pytest.mark.skipif(not shutil.which("powershell"), reason="needs Windows PowerShell")
def test_the_powershell_check_works_as_written(folder):
    (folder / "x.zip").write_bytes(b"changed")
    (folder / "fl_mcp-1.0.0.tar.gz").unlink()
    [script] = blocks("powershell")
    code, out = run_document(folder, ["powershell", "-NoProfile", "-Command", script])
    assert code == 0
    assert out.split("\n")[:2] == ["ok      fl-mcp-1.0.0.mcpb", "FAILED  x.zip"], out


@pytest.mark.parametrize("tool", ["sha256sum", "shasum"])
def test_the_shell_checks_work_as_written(folder, tool):
    [command] = [b.split() for b in blocks("bash") if b.startswith(tool + " ")]
    if not shutil.which(tool):
        pytest.skip(f"needs {tool}")
    (folder / "fl_mcp-1.0.0.tar.gz").unlink()
    command[0] = shutil.which(tool)
    assert run_document(folder, command)[0] == 0
    (folder / "x.zip").write_bytes(b"changed")
    code, out = run_document(folder, command)
    assert code == 1 and "x.zip: FAILED" in out
