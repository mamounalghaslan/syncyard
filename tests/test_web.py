import http.client
import json
import os
import socket
import subprocess
import threading

import pytest
from conftest import put, wait
from fake_hub import FakeHub
from test_theme import NIGHT

from syncyard import cli
from syncyard.app import App
from syncyard.runner import Runner
from syncyard.web import caller, serve


def ask(web, method, path, body=None, headers={}):
    port = web.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.putrequest(method, path, skip_host="Host" in headers)
    for key, value in headers.items():
        connection.putheader(key, value.format(port=port))
    data = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
    connection.putheader("Content-Length", str(len(data)))
    try:
        connection.endheaders(data)
    except (BrokenPipeError, ConnectionResetError):
        pass
    answer = connection.getresponse()
    answer.text = answer.read().decode()
    connection.close()
    return answer


def post(web, path, body, headers={"X-Syncyard": "1"}):
    return ask(web, "POST", path, body, headers)


@pytest.mark.parametrize("headers,status", [
    ({"Host": "evil.example", "X-Syncyard": "1"}, 403),
    ({"Origin": "https://evil.example", "X-Syncyard": "1"}, 403),
    ({"Origin": "null", "X-Syncyard": "1"}, 403),
    ({}, 403),
    ({"X-Syncyard": "1"}, 200),
    ({"X-Syncyard": "1", "Origin": "http://127.0.0.1:{port}"}, 200),
    ({"X-Syncyard": "1", "Host": "localhost:{port}"}, 200)])
def test_guard(web, headers, status):
    assert post(web, "/api/rescan", {}, headers).status == status


def test_get_refuses_foreign_host(web):
    assert ask(web, "GET", "/api/state", headers={"Host": "evil.example"}).status == 403
    assert ask(web, "GET", "/api/state", headers={"Origin": "https://evil.example"}).status == 403
    assert ask(web, "GET", "/api/state").status == 200


def test_loopback_only(web):
    assert web.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize("path", ["/../pyproject.toml", "/%2e%2e/cli.py", "/nope", "/api/nope"])
def test_no_path_tricks(web, path):
    assert ask(web, "GET", path).status == 404


def test_state_and_overview(web):
    s = ask(web, "GET", "/api/state")
    assert json.loads(s.text)["state"] == "off" and s.getheader("Cache-Control") == "no-store"
    assert [m["name"] for m in json.loads(ask(web, "GET", "/api/overview").text)["models"]] == ["a", "b"]


def test_state_without_the_gpu(web, monkeypatch):
    looks = []
    monkeypatch.setattr("syncyard.app.gpu_memory", lambda: looks.append(1) or (1, 2))
    assert json.loads(ask(web, "GET", "/api/state?gpu=no").text)["gpu"] is None and not looks
    assert json.loads(ask(web, "GET", "/api/state").text)["gpu"] == {"used": 1, "total": 2} and looks


def test_theme_is_served(web, tmp_path):
    def look():
        r = ask(web, "GET", "/theme.css")
        assert r.status == 200 and r.getheader("Content-Type").startswith("text/css")
        return r.text, json.loads(ask(web, "GET", "/api/state").text)["theme"]
    assert look() == ("", "")
    web.app.theme = tmp_path / "colors.toml"
    assert look() == ("", "")
    put(web.app.theme, NIGHT)
    css, stamp = look()
    assert "--bg: #121212;" in css and stamp
    os.utime(web.app.theme, ns=(1, 1))
    assert look()[1] not in ("", stamp)


def test_refusal_is_readable(web):
    r = post(web, "/api/start", {"model": "zz", "version": "First"})
    assert r.status == 400 and "zz" in json.loads(r.text)["error"]


@pytest.mark.parametrize("body,status", [(b"nope", 400), ([], 400), ({"model": 1, "version": "x"}, 400), ({"model": "a"}, 400), (b"x" * 2_000_000, 413)])
def test_bad_body(web, body, status):
    assert post(web, "/api/start", body).status == status


@pytest.mark.parametrize("favorite", [1, "true", None])
def test_yes_or_no_is_nothing_else(web, favorite):
    assert post(web, "/api/favorite", {"model": "a", "version": "", "favorite": favorite}).status == 400


def test_a_yes_is_not_a_number(web):
    assert post(web, "/api/runtimes", {"name": "fake", "program": "x", "port": True}).status == 400


def test_start_follows_to_running_without_help(web):
    assert post(web, "/api/start", {"model": "a", "version": "First"}).status == 200
    wait(lambda: json.loads(ask(web, "GET", "/api/state").text)["state"] == "running")
    assert post(web, "/api/stop", {}).status == 200
    assert json.loads(ask(web, "GET", "/api/state").text)["state"] == "off"


def test_every_action_is_reachable(web, tmp_path):
    common = {"model": "a", "runtime": "fake", "settings": {"context": 4096}, "extra": ""}
    assert json.loads(post(web, "/api/preview", common).text)["errors"] == {}
    assert json.loads(post(web, "/api/versions", common | {"name": "Big"}).text) == {"name": "Big"}
    assert post(web, "/api/versions/update", common | {"name": "Big"}).status == 200
    assert json.loads(post(web, "/api/versions", common | {"name": "Short-lived"}).text) == {"name": "Short-lived"}
    assert post(web, "/api/versions/delete", {"model": "a", "name": "Short-lived"}).status == 200
    assert post(web, "/api/versions/rename", {"model": "a", "old": "Big", "new": "Large"}).status == 200
    port = web.app.store.data["runtimes"]["fake"]["port"]
    assert post(web, "/api/runtimes", {"name": "fake", "program": "x", "port": port}).status == 200
    assert post(web, "/api/runtimes/add", {"name": "n", "command": "x {file}", "port": port + 1, "opens": "*.n", "ready": "/h"}).status == 200
    (tmp_path / "more").mkdir()
    assert post(web, "/api/model-directories/add", {"path": str(tmp_path / "more")}).status == 200
    assert post(web, "/api/config/restore", {}).status == 200
    web.app.store.refresh()
    listed = web.app.store.data["modelDirectories"][0]
    os.rename(listed, tmp_path / "moved")
    for path, body in (("change", {"old": listed, "new": str(tmp_path / "moved")}), ("remove", {"path": str(tmp_path / "moved")})):
        assert post(web, "/api/model-directories/" + path, body).status == 200
        r = post(web, "/api/model-directories/" + path, body)
        assert r.status == 400 and "isn't one of your model folders" in json.loads(r.text)["error"]
    assert post(web, "/api/favorite", {"model": "a", "version": "", "favorite": True}).status == 200
    assert post(web, "/api/favorite", {"model": "a", "version": "Large", "favorite": False}).status == 200
    assert post(web, "/api/ratings/refresh", {}).status == 200
    for path, body in (("put", {"model": "a"}), ("remove", {"name": "a", "provider": "fake"}), ("update-all", {})):
        r = post(web, "/api/harness/" + path, body)
        assert r.status in (200, 400) and "unexpected" not in r.text


def test_goes_online_only_when_asked(web):
    with FakeHub() as hub:
        web.app.ratings.hub = hub.url
        assert post(web, "/api/start", {"model": "a", "version": "First"}).status == 200
        wait(lambda: json.loads(ask(web, "GET", "/api/state").text)["state"] == "running")
        assert post(web, "/api/rescan", {}).status == ask(web, "GET", "/api/overview").status == 200
        for _ in range(10):
            web.app.tick()
        assert post(web, "/api/ratings/refresh", {}, {}).status == 403
        assert hub.asked == []


def test_other_accounts_are_refused(web, monkeypatch):
    me = os.getuid()
    monkeypatch.setattr("os.getuid", lambda: me + 1)
    for r in (ask(web, "GET", "/api/state"), ask(web, "GET", "/"), post(web, "/api/rescan", {})):
        assert r.status == 403 and "account" in r.text
    monkeypatch.setattr("os.getuid", lambda: me)
    assert ask(web, "GET", "/api/state").status == 200


def test_whose_connection(web):
    with socket.create_connection(web.server_address) as mine:
        assert caller(mine.getsockname(), web.server_address) == os.getuid()
    assert caller(("127.0.0.1", 1), web.server_address) is None


def test_without_the_page(store):
    server = serve(App(store, Runner(f"syncyard-test-{os.getpid()}.service"), page=False), 0)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        assert [ask(server, "GET", path).status for path in ("/", "/index.html", "/app.js")] == [404, 404, 404]
        state = ask(server, "GET", "/api/state")
        assert state.status == 200 and json.loads(state.text)["frontend"] is False
        assert post(server, "/api/rescan", {}).status == 200
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def service(tmp_path, monkeypatch):
    """`syncyard install` with a systemctl that only takes notes."""
    calls = []
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_systemctl", lambda *a: calls.append(a[0]) or subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(cli, "listening", lambda port: False)
    monkeypatch.setattr(cli, "ready", lambda port, path: True)

    def run(*arguments):
        monkeypatch.setattr("sys.argv", ["/some where/100%/syncyard", *arguments])
        cli.main()
    run.calls, run.unit = calls, tmp_path / "systemd/user/syncyard.service"
    return run


def test_install_writes_the_unit(service, capsys):
    service("install")
    assert 'ExecStart="/some where/100%%/syncyard"' in service.unit.read_text()
    assert service.calls == ["daemon-reload", "stop", "enable", "restart"] and "http://127.0.0.1:9930" in capsys.readouterr().out
    service("uninstall")
    assert not service.unit.exists() and service.calls[4:] == ["disable", "daemon-reload"]


def test_install_never_claims_too_much(service, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        service("install", "--port", "9000")
    assert "--port" in capsys.readouterr().err and not service.calls
    monkeypatch.setattr(cli, "listening", lambda port: True)
    with pytest.raises(SystemExit, match="9930 is already in use"):
        service("install")
    assert "restart" not in service.calls
    monkeypatch.setattr(cli, "listening", lambda port: False)
    monkeypatch.setattr(cli, "ready", lambda port, path: False)
    monkeypatch.setattr(cli, "PATIENCE", 0.1)
    with pytest.raises(SystemExit, match="journalctl --user -u syncyard"):
        service("install")
    monkeypatch.setattr(cli, "_systemctl", lambda *a: subprocess.CompletedProcess(a, 1, "", "no session bus"))
    with pytest.raises(SystemExit, match="no session bus"):
        service("install")


def test_install_can_leave_the_page_out(service, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ready", lambda port, path: path == "/api/state")  # all that answers without the page
    monkeypatch.setattr(cli, "PATIENCE", 0.1)
    service("install", "--no-page")
    start = next(line for line in service.unit.read_text().splitlines() if line.startswith("ExecStart="))
    assert start.endswith(" --no-page")
    with pytest.raises(SystemExit):
        service("install", "--port", "1")
    assert "--port" in capsys.readouterr().err


def test_uninstall_without_an_install(service):
    with pytest.raises(SystemExit, match="isn't installed"):
        service("uninstall")
    assert service.calls == []


def test_port_in_use_is_explained(web, tmp_path, monkeypatch):
    port = web.server_address[1]
    monkeypatch.setattr("sys.argv", ["syncyard", "--port", str(port), "--config", str(tmp_path / "c.json"), "--state", str(tmp_path / "s")])
    with pytest.raises(SystemExit, match=f"Port {port} is already in use"):
        cli.main()
