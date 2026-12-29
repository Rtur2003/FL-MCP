"""The Studio's web server answers this computer's programs and its own page, no other web page."""

import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest
from starlette.testclient import TestClient

from fl_mcp import cli, dashboard, localonly, server, service_daemon

HERE = "http://127.0.0.1:8765"


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FL_MCP_DESKTOP", raising=False)
    stopped = []
    app = service_daemon.create_asgi_app(poll=False, stop_callback=lambda: stopped.append(1))
    with TestClient(app, base_url=HERE) as client:
        client.stopped = stopped
        yield client


def test_a_web_page_cannot_act_through_the_studio(studio, tmp_path):
    body = json.dumps({"action": "desktop_mode", "mode": "stealth"})
    for origin in ("https://example.com", "null", "http://127.0.0.1:3000", "http://["):
        got = studio.post(
            "/api/action", content=body, headers={"Origin": origin, "Content-Type": "text/plain"}
        )
        assert got.status_code == 403 and "web pages" in got.json()["error"], origin
    assert not (tmp_path / "data" / "desktop.on").exists()
    assert studio.post("/api/service/stop", headers={"Origin": "http://a.b"}).status_code == 403
    assert not studio.stopped
    own = studio.post("/api/action", content=body, headers={"Origin": HERE})
    assert own.json()["desktop_enabled"] is True


def test_a_domain_pointed_at_this_computer_reads_nothing(studio):
    for path in ("/", "/api/state", "/api/paths", "/mcp", "/sse"):
        got = studio.get(path, headers={"Host": "rebound.example:8765"})
        assert got.status_code == 421, path
    for host in ("localhost:8765", "LOCALHOST", "[::1]:8765", "127.0.0.1"):
        assert studio.get("/api/service", headers={"Host": host}).status_code == 200, host


def test_a_page_cannot_reach_the_api_without_an_origin_header(studio):
    for site in ("cross-site", "same-site"):
        got = studio.get("/api/state", headers={"Sec-Fetch-Site": site})
        assert got.status_code == 403
    assert studio.get("/", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200  # a link
    assert studio.get("/api/service", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_no_other_site_can_frame_the_page(studio):
    assert studio.get("/").headers["content-security-policy"] == "frame-ancestors 'self'"


def test_the_plain_server_draws_the_same_line(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    srv = dashboard.start_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def ask(method, path, **headers):
        con = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=60)
        body = json.dumps({"action": "desktop_mode"}) if method == "POST" else None
        con.request(method, path, body, headers)
        got = con.getresponse()
        got.read()
        con.close()
        return got

    try:
        assert ask("POST", "/api/action", Origin="https://example.com").status == 403
        assert ask("GET", "/api/state", Host="rebound.example").status == 421
        assert not (tmp_path / "data" / "desktop.on").exists()
        page = ask("GET", "/")
        assert page.status == 200 and page.headers["X-Frame-Options"] == "SAMEORIGIN"
        own = f"http://127.0.0.1:{srv.server_port}"
        assert ask("POST", "/api/action", Origin=own).status == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_server_opened_to_the_network_answers_addresses_but_not_domains(monkeypatch):
    monkeypatch.setattr(localonly.socket, "gethostname", lambda: "Studio-PC")
    monkeypatch.setenv("FL_MCP_ALLOWED_HOSTS", "fl.lan, other.lan")

    def status(host, bound="0.0.0.0"):
        refused = localonly.refusal("/api/state", {"host": host}, bound)
        return refused[0] if refused else 200

    for host in ("192.168.1.5:8765", "studio-pc:8765", "studio-pc.local", "fl.lan", "[fe80::1]"):
        assert status(host) == 200, host
    assert status("rebound.example:8765") == 421 and status("") == 421
    assert status("192.168.1.5:8765", bound="127.0.0.1") == 421


def test_a_proxy_that_rewrites_the_host_and_a_server_bound_to_a_name(monkeypatch):
    refusal = localonly.refusal
    proxied = [
        {"host": "127.0.0.1:8765", "origin": "https://fl.lan"},
        {"host": "fl.lan", "origin": "https://fl.lan:8443"},
    ]
    assert all(refusal("/api/action", h, "127.0.0.1") for h in proxied)
    monkeypatch.setenv("FL_MCP_ALLOWED_HOSTS", "fl.lan")
    assert not any(refusal("/api/action", h, "127.0.0.1") for h in proxied)
    assert refusal("/api/action", {**proxied[0], "origin": "https://a.b"}, "127.0.0.1")[0] == 403
    assert refusal("/", {"host": "mypc.example:8765"}, "MyPC.example") is None
    assert refusal("/", {"host": "other.example:8765"}, "mypc.example")[0] == 421
    assert refusal("/", {}, "")[0] == 421


def test_another_page_may_link_to_the_studio_but_not_load_it():
    here = {"host": "127.0.0.1:8765", "sec-fetch-site": "cross-site"}
    linked = {**here, "sec-fetch-dest": "document"}
    assert localonly.refusal("/", linked, "127.0.0.1") is None
    assert localonly.refusal("/api/state", linked, "127.0.0.1")[0] == 403
    for part in ("/", "/mcp", "/sse"):
        for dest in ("iframe", "script", "empty"):
            asked = {**here, "sec-fetch-dest": dest}
            assert localonly.refusal(part, asked, "127.0.0.1")[0] == 403, (part, dest)
    own = {**here, "sec-fetch-site": "same-origin", "sec-fetch-dest": "script"}
    assert localonly.refusal("/assets/x.js", own, "127.0.0.1") is None


def test_mcp_is_guarded_by_the_same_rule(studio, monkeypatch):
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }

    def status(**headers):
        accept = {"Accept": "application/json, text/event-stream"}
        return studio.post("/mcp", json=hello, headers={**accept, **headers}).status_code

    assert status() == 200
    for origin in ("https://example.com", "http://localhost:6274"):
        assert status(Origin=origin) == 403
    assert status(Host="fl.lan") == 421
    monkeypatch.setenv("FL_MCP_ALLOWED_HOSTS", "fl.lan")  # a proxy in front of the service
    assert status(Host="fl.lan") == 200


@pytest.mark.parametrize("transport, path", [("streamable-http", "/mcp"), ("sse", "/messages/")])
def test_serve_on_the_network_has_the_rule_of_the_service(transport, path, monkeypatch):
    made = {}
    monkeypatch.setattr(server.mcp, "run", lambda **kw: pytest.fail("served without the rule"))
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: made.update(kw, app=app))
    cli.main(["serve", "--transport", transport, "--host", "0.0.0.0", "--port", "8799"])
    assert made["host"] == "0.0.0.0" and made["port"] == 8799
    with TestClient(made["app"], base_url="http://192.168.1.5:8799") as client:
        rebound = {"Host": "evil.example:8799", "Origin": "http://evil.example:8799"}
        assert client.post(path, json={}, headers=rebound).status_code == 421
        assert client.post(path, json={}, headers={"Origin": "http://a.b"}).status_code == 403
        assert client.post(path, json={}).status_code not in (403, 421)  # a program is answered


def test_a_huge_body_from_another_page_is_not_read(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    srv = dashboard.start_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with socket.create_connection(("127.0.0.1", srv.server_port), timeout=60) as con:
            con.sendall(
                b"POST /api/action HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: https://a.b\r\n"
                b"Content-Length: 5000000000\r\n\r\n{"
            )
            assert b" 403 " in con.recv(200)  # it does not wait for the rest
    finally:
        srv.shutdown()
        srv.server_close()


def test_stopping_the_service_spares_a_program_that_got_its_number(tmp_path, monkeypatch):
    monkeypatch.setenv("FL_MCP_DIR", str(tmp_path / "data"))
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        created = service_daemon._created_at(other.pid)
        if created is None:
            pytest.skip("this system does not tell when a process was started")
        assert abs(created - time.time()) < 30
        service_daemon.pid_path().parent.mkdir(parents=True, exist_ok=True)

        def left_behind(started_at):
            service_daemon.pid_path().write_text(f"{other.pid}\n", encoding="utf-8")
            state = {"pid": other.pid, "port": 1, "started_at": started_at}
            service_daemon.state_path().write_text(json.dumps(state), encoding="utf-8")

        left_behind(created + 1)  # a service writes its state down after it was started
        assert service_daemon.service_status()["running"] is True
        left_behind(created - 3600)
        assert service_daemon.stop_daemon() == {"stopped": True, "was_running": False, "pid": None}
        assert other.poll() is None and not service_daemon.pid_path().exists()
        left_behind(None)  # nothing tells whose number it is
        assert service_daemon.stop_daemon()["was_running"] is False
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()
    assert service_daemon._is_service(os.getpid(), 0)
