import http.client
import json
import os
import threading

import pytest
from conftest import wait

from syncyard import cli
from syncyard.app import App
from syncyard.runner import Runner
from syncyard.web import serve


@pytest.fixture
def web(store):
    runner = Runner(f"syncyard-test-{os.getpid()}.service")
    server = serve(App(store, runner), 0)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()
    runner.stop()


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


def test_refusal_is_readable(web):
    r = post(web, "/api/start", {"model": "zz", "version": "First"})
    assert r.status == 400 and "zz" in json.loads(r.text)["error"]


@pytest.mark.parametrize("body,status", [(b"nope", 400), ([], 400), ({"model": 1, "version": "x"}, 400), ({"model": "a"}, 400), (b"x" * 2_000_000, 413)])
def test_bad_body(web, body, status):
    assert post(web, "/api/start", body).status == status


def test_start_follows_to_running_without_help(web):
    assert post(web, "/api/start", {"model": "a", "version": "First"}).status == 200
    wait(lambda: json.loads(ask(web, "GET", "/api/state").text)["state"] == "running")
    assert post(web, "/api/stop", {}).status == 200
    assert json.loads(ask(web, "GET", "/api/state").text)["state"] == "off"


def test_every_action_is_reachable(web):
    common = {"model": "a", "runtime": "fake", "settings": {"context": 4096}, "extra": ""}
    assert json.loads(post(web, "/api/preview", common).text)["errors"] == {}
    assert json.loads(post(web, "/api/versions", common | {"name": "Big"}).text) == {"name": "Big"}
    assert post(web, "/api/versions/rename", {"model": "a", "old": "Big", "new": "Large"}).status == 200
    port = web.app.store.data["runtimes"]["fake"]["port"]
    assert post(web, "/api/runtimes", {"name": "fake", "program": "x", "port": port}).status == 200
    assert post(web, "/api/runtimes/add", {"name": "n", "command": "x {file}", "port": port + 1, "opens": "*.n", "ready": "/h"}).status == 200
    assert post(web, "/api/model-directory", {"path": web.app.store.data["modelDirectory"]}).status == 200
    assert post(web, "/api/config/restore", {}).status == 200
    for path, body in (("put", {"model": "a"}), ("remove", {"name": "a"}), ("update-all", {})):
        r = post(web, "/api/harness/" + path, body)
        assert r.status in (200, 400) and "unexpected" not in r.text


def test_install_writes_the_unit(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_systemctl", lambda *a: calls.append(a))
    monkeypatch.setattr("sys.argv", ["/some where/100%/syncyard", "install"])
    cli.main()
    unit = tmp_path / "systemd/user/syncyard.service"
    assert 'ExecStart="/some where/100%%/syncyard"' in unit.read_text()
    assert calls == [("daemon-reload",), ("enable", "syncyard.service"), ("restart", "syncyard.service")]
    assert "http://127.0.0.1:9930" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["syncyard", "uninstall"])
    cli.main()
    assert not unit.exists() and calls[3] == ("disable", "--now", "syncyard.service")


def test_port_in_use_is_explained(web, tmp_path, monkeypatch):
    port = web.server_address[1]
    monkeypatch.setattr("sys.argv", ["syncyard", "--port", str(port), "--config", str(tmp_path / "c.json"), "--state", str(tmp_path / "s")])
    with pytest.raises(SystemExit, match=f"Port {port} is already in use"):
        cli.main()
