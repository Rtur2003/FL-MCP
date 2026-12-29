"""Work that outlasts a call: progress, an answer in between, picking it up again, cancelling."""

import json
import threading
import time

import anyio
import pytest
from mcp import Client

from fl_mcp import jobs, server
from fl_mcp.bridge import Bridge

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def no_jobs_left(monkeypatch):
    monkeypatch.setattr(jobs, "_JOBS", {})


@pytest.fixture
def song(monkeypatch, tmp_path):
    """A project whose render goes on until `more` is set, and is counted."""
    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    more, starts = threading.Event(), []

    def fake_render(project, fmt, **how):
        starts.append(how)
        bar = 0
        while not more.wait(0.02):
            bar = min(bar + 1, 40)
            jobs.say(f"FL Studio renders bar {bar} of 40", bar / 40)
        return {"audio": "song.ogg", "fmt": fmt}

    monkeypatch.setattr(server, "bridge", Bridge("__offline__"))
    monkeypatch.setattr(server.render, "render", fake_render)
    monkeypatch.setattr(server.audio, "report", lambda *_, **__: {})
    yield {"action": "render", "project": str(flp), "fmt": "ogg"}, more, starts
    more.set()


async def test_a_client_that_listens_hears_how_far_the_render_is(song, monkeypatch):
    args, more, starts = song
    monkeypatch.setattr(jobs, "WAIT_S", 0.0)
    heard = []

    async def progress(at, total, message):
        heard.append((at, total, message))
        if len(heard) == 3:
            more.set()

    async with Client(server.mcp) as client:
        result = await client.call_tool(
            "fl_audio", args, progress_callback=progress, meta={"progressToken": 1}
        )
    assert json.loads(result.content[0].text)["render"]["fmt"] == "ogg"
    assert len(starts) == 1 and len(heard) >= 3
    assert all(total == 100 for _, total, _ in heard)
    assert [at for at, _, _ in heard] == sorted({at for at, _, _ in heard})
    assert heard[0][2].startswith("FL Studio renders bar")


async def test_a_client_that_does_not_gets_an_answer_in_time_and_asks_again(song, monkeypatch):
    args, more, starts = song
    monkeypatch.setattr(jobs, "WAIT_S", 0.5)
    async with Client(server.mcp) as client:
        first = json.loads((await client.call_tool("fl_audio", args)).content[0].text)["render"]
        assert first["running"] is True and 0 < first["percent"] <= 100
        assert "same call again" in first["next"] and first["doing"].startswith("FL Studio renders")
        more.set()
        second = json.loads((await client.call_tool("fl_audio", args)).content[0].text)["render"]
        assert second["audio"] == "song.ogg" and len(starts) == 1
        await client.call_tool("fl_audio", args)
    assert len(starts) == 2  # an answer is given once; then it is a new render


async def test_a_cancelled_render_can_be_picked_up_and_ends_when_nobody_does(song, monkeypatch):
    args, more, starts = song
    async with Client(server.mcp) as client:
        with anyio.move_on_after(0.4):
            await client.call_tool("fl_audio", args)
        (job,) = jobs._JOBS.values()
        with anyio.fail_after(3):
            while job.left is None:  # the server hears of it a moment later
                await anyio.sleep(0.02)
        assert job.is_alive()
        monkeypatch.setattr(jobs, "WAIT_S", 0.2)
        again = json.loads((await client.call_tool("fl_audio", args)).content[0].text)
        assert again["render"]["running"] and job.left is None and len(starts) == 1
    monkeypatch.setattr(jobs, "GRACE_S", 0.1)
    jobs.join(job.key, lambda: None)
    jobs.leave(job)
    assert job.left is None  # it answered "running": the work goes on
    jobs.join(job.key, lambda: None)
    jobs.leave(job, cancelled=True)
    job.join(3)
    assert isinstance(job.error, jobs.Stopped)


async def test_an_error_of_the_work_reaches_the_call(monkeypatch, tmp_path):
    def fails(project, fmt, **how):
        raise ValueError("FL Studio exited with code 3")

    flp = tmp_path / "song.flp"
    flp.write_bytes(b"FLhd")
    monkeypatch.setattr(server, "bridge", Bridge("__offline__"))
    monkeypatch.setattr(server.render, "render", fails)
    async with Client(server.mcp) as client:
        for _ in range(2):  # and is not kept for the next one
            result = await client.call_tool("fl_audio", {"action": "render", "project": str(flp)})
            assert result.is_error and "code 3" in result.content[0].text
    assert not jobs._JOBS


async def test_say_does_nothing_outside_a_job_and_old_answers_are_forgotten(monkeypatch):
    jobs.say("nothing", 0.5)
    first = jobs.join("a", lambda: 1)
    first.join(3)
    assert jobs.join("a", lambda: 2) is first
    monkeypatch.setattr(jobs, "KEEP_S", 0.01)
    time.sleep(0.05)
    second = jobs.join("a", lambda: 2)
    second.join(3)
    assert second is not first and jobs.finish(second) == 2


def test_a_job_that_has_ended_does_not_say_it_runs():
    job = jobs.Job("ended", lambda: 42)
    assert job.progress()["running"] is True
    job.run()
    assert job.progress()["running"] is False and job.answer == 42
