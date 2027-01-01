import json
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import FAKE_SERVER, NO_HUB, free_port, put, wait
from fake_hub import FakeHub
from test_ratings import REV, downloaded, page
from test_scan import MODEL, gguf, old

from syncyard.app import App, Refused
from syncyard.config import Broken, Store
from syncyard.command import progress_pattern, shipped
from syncyard.runner import Runner, listening, share


@pytest.fixture
def app(store):
    file = Path(store.data["harnesses"]["pi"]["file"])
    file.parent.mkdir()
    file.write_text('{"providers": {}}')
    runner = Runner(f"syncyard-test-{os.getpid()}.service")
    yield App(store, runner, hub=NO_HUB)
    runner.stop()


def pi(app) -> dict:
    return {e.name: e for e in app.pi.entries()}


def settle(app) -> dict:
    def done():
        app.tick()
        return app.state()["state"] != "loading"
    wait(done)
    return app.state()


def edit(app, change) -> None:
    data = json.loads(app.store.path.read_text())
    change(data)
    put(app.store.path, json.dumps(data))
    app.tick()


def model(app, name: str) -> dict:
    return next(m for m in app.overview()["models"] if m["name"] == name)


def entry(app, name: str) -> dict:
    return next(e for e in app.overview()["harnesses"]["pi"]["entries"] if e["name"] == name)


def test_start_updates_current_and_pi(app):
    app.harness_put("a")
    app.save_version("a", "Big", "fake", {"context": 4096}, "")
    assert pi(app)["a"].context == 2048
    app.start("a", "Big")
    s = app.state()
    assert (s["state"], s["title"], s["version"], s["runtime"]) == ("loading", "A", "Big", "fake") and pi(app)["a"].context == 2048
    s = settle(app)
    assert s["state"] == "running" and not s["older"] and s["port"] == app.store.data["runtimes"]["fake"]["port"] and s["page"] == "/"
    assert app.store.data["models"]["a"]["current"] == "Big" and pi(app)["a"].context == 4096


def test_state_tells_the_context(app):
    assert (app.state()["context"], app.state()["frontend"]) == (0, True)
    app.start("a", "First")
    s = settle(app)
    assert (s["context"], s["frontend"]) == (2048, True)
    app.stop()
    assert app.state()["context"] == 0


def test_no_context_for_a_version_edited_since_its_start(app):
    app.start("a", "First")
    assert settle(app)["context"] == 2048
    edit(app, lambda d: d["models"]["a"]["versions"][0]["settings"].update(context=8192))
    s = app.state()
    assert (s["state"], s["older"], s["context"]) == ("running", True, 0)


def test_start_never_adds_to_pi(app):
    app.start("a", "First")
    settle(app)
    assert "a" not in pi(app) and app.state()["notice"] is None


def test_never_started_model_uses_newest_version(app):
    app.save_version("a", "Big", "fake", {"context": 4096}, "")
    app.harness_put("a")
    assert pi(app)["a"].context == 4096


def test_second_model_replaces_first(app):
    app.start("a", "First")
    first = settle(app)
    app.start("b", "First")
    second = settle(app)
    assert (first["model"], second["model"], second["state"]) == ("a", "b", "running")


def test_failed_start_changes_nothing(app):
    app.harness_put("a")
    app.save_version("a", "Bad", "fake", {"context": 4096, "fail": 3}, "")
    app.start("a", "Bad")
    s = settle(app)
    assert s["state"] == "failed" and "boom" in s["log"] and s["version"] == "Bad"
    assert "current" not in app.store.data["models"]["a"] and pi(app)["a"].context == 2048
    app.stop()
    assert app.state()["state"] == "off"


def test_clean_exit_before_ready_is_a_failure(app):
    app.save_version("a", "Bad", "fake", {"fail": 0}, "")
    app.start("a", "Bad")
    s = settle(app)
    assert s["state"] == "failed" and s["model"] == "a"
    wait(lambda: "boom" in app.state()["log"])


def test_missing_program_leaves_the_running_model(app):
    app.start("a", "First")
    settle(app)
    edit(app, lambda d: d["runtimes"]["fake"]["command"].__setitem__(0, "no-such-program"))
    with pytest.raises(Refused, match="no-such-program"):
        app.start("b", "First")
    assert app.state()["model"] == "a" and app.state()["state"] == "running"


def test_missing_file_is_refused(app):
    Path(app.store.data["modelDirectories"][0], "a.fake").unlink()
    with pytest.raises(Refused, match="file is missing"):
        app.start("a", "First")


def test_double_start(app):
    app.save_version("a", "Slow", "fake", {"delay": 3}, "")
    with ThreadPoolExecutor() as pool:
        results = [f.exception() for f in [pool.submit(app.start, "a", "Slow") for _ in range(2)]]
    assert sum(r is None for r in results) == 1 and "already loading. Unload it first" in str(next(r for r in results if r))


def test_stop_while_loading(app):
    app.save_version("a", "Slow", "fake", {"delay": 30}, "")
    app.start("a", "Slow")
    app.tick()
    app.stop()
    app.tick()
    assert app.state()["state"] == "off" and "current" not in app.store.data["models"]["a"]


@pytest.fixture
def outside(app):
    port = app.store.data["runtimes"]["fake"]["port"]
    process = subprocess.Popen([sys.executable, FAKE_SERVER, "--file", "x", "--name", "theirs", "--port", str(port)], stdout=subprocess.DEVNULL)
    wait(lambda: listening(port))
    yield process
    process.kill()
    process.wait()


def test_outside_server_blocks_start(app, outside):
    s = app.state()
    assert (s["state"], s["model"], s["runtime"]) == ("outside", "theirs", "fake")
    with pytest.raises(Refused, match="theirs"):
        app.start("a", "First")
    app.stop()
    assert outside.poll() is None


@pytest.fixture
def elsewhere():
    """A server that Syncyard didn't start, on a port no runtime has."""
    port = free_port()
    process = subprocess.Popen([sys.executable, FAKE_SERVER, "--file", "x", "--name", "theirs", "--port", str(port)], stdout=subprocess.DEVNULL)
    wait(lambda: listening(port))
    yield process, port
    process.kill()
    process.wait()


def test_a_server_on_another_port_is_noticed_and_blocks_nothing(app, elsewhere):
    server, port = elsewhere
    fields = set(app.state())
    s = wait(lambda: app.state()["state"] == "outside" and app.state())
    assert (s["title"], s["runtime"], s["port"]) == ("theirs", "fake", port) and set(s) == fields
    app.start("a", "First")
    assert settle(app)["state"] == "running" and server.poll() is None
    app.stop()
    assert server.poll() is None


def test_a_server_on_another_port_goes_by_the_command_without_programs(app, elsewhere, tmp_path):
    def change(d):
        d["runtimes"]["fake"].pop("programs")
        d["runtimes"]["fake"]["command"][0] = str(tmp_path / "bin" / "fake_server.py")
    edit(app, change)
    assert app.state()["port"] == elsewhere[1]


def test_a_listener_on_another_port_without_a_model_is_not_shown(app, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as s:
        monkeypatch.setattr("syncyard.app.listeners", lambda names: [("fake_server.py", s.getsockname()[1])])
        monkeypatch.setattr("syncyard.app.served_name", lambda port: None)
        assert app.state()["state"] == "off"


def test_own_run_is_never_a_server_on_another_port(app):
    app.start("a", "First")
    settle(app)
    edit(app, lambda d: d["runtimes"]["fake"].update(port=free_port()))
    assert app._elsewhere(app.runner.status()) is None


def test_looks_at_other_ports_at_most_every_two_seconds(app, monkeypatch):
    looks, now = [], [1000.0]
    monkeypatch.setattr("syncyard.app.listeners", lambda names: looks.append(names) or [])
    monkeypatch.setattr("syncyard.app.time.monotonic", lambda: now[0])
    app.state(), app.state()
    assert looks == [{"fake_server.py"}]
    now[0] += 2
    app.state()
    assert len(looks) == 2


def test_a_listener_that_never_answers_holds_the_state_up_only_shortly(app, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as s:  # the system accepts for it, and nothing ever answers
        monkeypatch.setattr("syncyard.app.listeners", lambda names: [("fake_server.py", s.getsockname()[1])])
        began = time.monotonic()
        assert app.state()["state"] == "off"
        assert time.monotonic() - began < 1.5


def test_one_look_at_other_ports_at_a_time(app, elsewhere, monkeypatch):
    looks, inside, go = [], threading.Event(), threading.Event()

    def look(names):
        looks.append(names)
        if len(looks) == 1:
            return [("fake_server.py", elsewhere[1])]
        inside.set()
        go.wait(10)
        return []
    monkeypatch.setattr("syncyard.app.listeners", look)
    monkeypatch.setattr("syncyard.app.PORTS_EVERY", 0)
    assert app.state()["title"] == "theirs"
    with ThreadPoolExecutor() as pool:
        slow = pool.submit(app.state)
        try:
            assert inside.wait(5)
            meanwhile = pool.submit(app.state).result(5)
            assert (meanwhile["title"], len(looks), slow.done()) == ("theirs", 2, False)
        finally:
            go.set()
        assert slow.result(5)["state"] == "off"


def test_the_time_between_looks_counts_from_the_start_of_one(app, monkeypatch):
    looks, now = [], [1000.0]

    def look(names):
        looks.append(names)
        now[0] += 1.5  # how long it takes
        return []
    monkeypatch.setattr("syncyard.app.listeners", look)
    monkeypatch.setattr("syncyard.app.time.monotonic", lambda: now[0])
    app.state()
    now[0] += 0.5
    app.state()
    assert len(looks) == 2


def test_new_backend_finds_the_model(app):
    app.save_version("a", "Slow", "fake", {"delay": 1}, "")
    app.harness_put("b")
    app.harness_put("a")
    app.start("a", "Slow")
    again = App(Store(app.store.path, app.store.state), app.runner)
    assert again.state()["state"] == "loading"
    assert settle(again)["state"] == "running" and again.store.data["models"]["a"]["current"] == "Slow"


def test_json_edit_never_acts(app):
    app.start("a", "First")
    settle(app)
    before = app.runner.status().invocation

    def change(d):
        d["models"]["a"]["versions"][0]["settings"]["context"] = 8192
        d["harnesses"]["pi"]["models"].append("b")
    edit(app, change)
    s = app.state()
    assert app.runner.status().invocation == before and s["older"] and s["canRestart"] and "b" not in pi(app)
    assert entry(app, "b")["state"] == "not in Pi yet"
    app.start(s["model"], s["version"])
    assert not settle(app)["older"]


def test_running_version_removed(app):
    app.start("a", "First")
    settle(app)
    edit(app, lambda d: d["models"]["a"].update(current="X", versions=[{"name": "X", "runtime": "fake", "settings": {"context": 4096}}]))
    s = app.state()
    assert s["version"] == "First" and s["older"] and not s["canRestart"]
    edit(app, lambda d: d["models"].pop("a"))
    s = app.state()
    assert s["model"] == "a" and s["older"] and not s["canRestart"]
    app.stop()
    assert app.state()["state"] == "off"


def test_renaming_the_running_version(app):
    app.start("a", "First")
    settle(app)
    app.rename_version("a", "First", "Daily")
    s = app.state()
    assert s["version"] == "Daily" and not s["older"] and app.store.data["models"]["a"]["current"] == "Daily"


def test_pi_problem_after_start_is_a_notice(app):
    app.harness_put("a")
    app.start("a", "First")
    app.pi.file.write_text("{ nope")
    s = settle(app)
    assert s["state"] == "running" and "Pi" in s["notice"]
    assert "Pi" in app.overview()["harnesses"]["pi"]["error"]


def test_unknown_pi_entry(app):
    app.harness_put("a")
    app.harness_put("b")
    edit(app, lambda d: (d["models"].pop("b"), d["harnesses"]["pi"]["models"].remove("b")))
    assert entry(app, "b")["state"] == "no model file"
    app.harness_remove("b", entry(app, "b")["provider"])
    assert list(pi(app)) == ["a"]


def test_max_tokens_note(app):
    app.harness_put("a")
    d = json.loads(app.pi.file.read_text())
    d["providers"]["syncyard-fake"]["models"][0] |= {"maxTokens": 32768, "contextWindow": 65536}
    app.pi.file.write_text(json.dumps(d))
    e = entry(app, "a")
    assert e["state"] == "out of date" and e["differences"] == [{"field": "Context", "from": 65536, "to": 2048}]
    app.harness_update_all()
    e = entry(app, "a")
    assert pi(app)["a"].context == 2048 and pi(app)["a"].max_tokens == 32768 and e["state"] == "matches" and "32,768" in e["note"]


def test_entry_that_was_there_before(app):
    app.harness_put("a")
    edit(app, lambda d: d["harnesses"]["pi"].update(models=[]))
    assert entry(app, "a")["state"] == "not synced"
    app.harness_put("a")
    assert entry(app, "a")["state"] == "matches"


def test_harness_remove(app):
    app.harness_put("a")
    app.harness_remove("a", entry(app, "a")["provider"])
    assert pi(app) == {} and app.store.data["harnesses"]["pi"]["models"] == []


def test_nothing_reaches_pi_while_the_setup_is_broken(app):
    put(app.store.path, "{ nope")
    with pytest.raises(Broken):
        app.harness_put("a")
    assert pi(app) == {} and "line 1" in (app.tick() or app.state()["configError"])
    app.restore_config()
    assert app.state()["configError"] is None


def test_versions(app):
    assert app.save_version("a", "", "fake", {"context": 4096, "delay": ""}, "--x 'a b'") == "Version 2"
    assert app.store.data["models"]["a"]["versions"][1] == {
        "name": "Version 2", "runtime": "fake", "settings": {"context": 4096}, "extraArguments": ["--x", "a b"]}
    with pytest.raises(Refused, match="already"):
        app.save_version("a", "first", "fake", {}, "")
    with pytest.raises(Refused, match="Context: Must be a number"):
        app.save_version("a", "New", "fake", {"context": "x"}, "")
    app.rename_version("a", "First", "Daily")
    assert app.store.data["models"]["a"]["versions"][0]["name"] == "Daily"
    with pytest.raises(Refused, match="already"):
        app.rename_version("a", "Daily", "version 2")
    app.rename_version("a", "Daily", "daily")


def test_preview(app):
    good = app.preview("a", "fake", {"context": 4096}, "--x 1")
    assert good["command"][-4:] == ["--context", "4096", "--x", "1"] and good["errors"] == {}
    bad = app.preview("a", "fake", {"context": "x", "delay": 1}, "--x '")
    assert set(bad["errors"]) == {"context", "extraArguments"} and bad["command"][-2:] == ["--delay", "1"]


def test_unknown_names_are_refused(app):
    for act in (lambda: app.start("zz", "First"), lambda: app.start("a", "zz"), lambda: app.preview("zz", "fake", {}, ""),
                lambda: app.preview("a", "zz", {}, ""), lambda: app.save_version("zz", "x", "fake", {}, ""),
                lambda: app.rename_version("a", "zz", "x"), lambda: app.harness_put("zz"), lambda: app.save_runtime("zz", "x", 5000)):
        with pytest.raises(Refused, match="zz"):
            act()


def test_runtimes(app):
    port = app.store.data["runtimes"]["fake"]["port"]
    app.add_runtime("other", "srv --file '{file}' --port {port}", port + 1, "*.fake, *.x", "/ready")
    r = app.store.data["runtimes"]["other"]
    assert r["command"] == ["srv", "--file", "{file}", "--port", "{port}"] and r["opens"] == ["*.fake", "*.x"] and r["ready"] == "/ready"
    assert model(app, "a")["runtimes"] == ["fake", "other"]
    with pytest.raises(Refused, match="already"):
        app.add_runtime("other", "x {file}", port + 2, "*.y", "/")
    with pytest.raises(Refused, match="already used by fake"):
        app.add_runtime("third", "x {file}", port, "*.y", "/")
    with pytest.raises(Refused, match="{file}"):
        app.add_runtime("third", "x", port + 2, "*.y", "/")
    app.save_runtime("other", "srv2", port + 3)
    r = app.store.data["runtimes"]["other"]
    assert r["command"][0] == "srv2" and r["port"] == port + 3
    shown = app.overview()["runtimes"]
    assert shown["other"]["programFound"] is False and shown["fake"]["programFound"] is True


@pytest.mark.parametrize("text, lead", [
    ("llama-server", ["llama-server"]), ("llama serve", ["llama", "serve"]), ("'~/bin/my llama' serve", ["~/bin/my llama", "serve"]), ("'/a b/x' run", ["/a b/x", "run"])])
def test_program_is_everything_before_the_options(app, text, lead):
    edit(app, lambda d: d["runtimes"]["fake"].update(command=["llama", "serve", "-m", "{file}"]))
    assert app.overview()["runtimes"]["fake"]["program"] == "llama serve"
    app.save_runtime("fake", text, 7000)
    assert app.store.data["runtimes"]["fake"]["command"] == [*lead, "-m", "{file}"]
    assert app.overview()["runtimes"]["fake"]["program"] == text


def test_a_program_path_with_spaces(app, tmp_path):
    program = tmp_path / "my tools" / "srv"
    program.parent.mkdir()
    program.write_text("")
    program.chmod(0o755)
    app.save_runtime("fake", str(program), 7000)
    assert app.store.data["runtimes"]["fake"]["command"][:2] == [str(program), "--file"]
    with pytest.raises(Refused):
        app.save_runtime("fake", "  ", 7000)


def test_a_program_with_options_is_refused(app):
    before = app.store.data["runtimes"]["fake"]["command"]
    for text in ("python -m llama_cpp.server", "srv {file}"):
        with pytest.raises(Refused, match="options"):
            app.save_runtime("fake", text, 7000)
    assert app.store.data["runtimes"]["fake"]["command"] == before


def test_a_path_with_spaces_that_is_not_there_needs_quotes(app):
    with pytest.raises(Refused, match="quotes"):
        app.save_runtime("fake", "/not/my tools/srv", 7000)
    app.save_runtime("fake", "'/not/my tools/srv'", 7000)
    assert app.store.data["runtimes"]["fake"]["command"][:2] == ["/not/my tools/srv", "--file"]


def test_a_new_port_for_a_program_that_is_not_there(app):
    edit(app, lambda d: d["runtimes"]["fake"].update(command=["~/bin/llama", "serve", "-m", "{file}"]))
    app.save_runtime("fake", app.overview()["runtimes"]["fake"]["program"], 7001)
    runtime = app.store.data["runtimes"]["fake"]
    assert (runtime["command"], runtime["port"]) == (["~/bin/llama", "serve", "-m", "{file}"], 7001)


def test_version_text(app):
    edit(app, lambda d: d["runtimes"]["fake"].update(versionCommand=[sys.executable, "-c", "print('v1.2')"]))
    assert app.overview()["runtimes"]["fake"]["versionText"] == "v1.2"


def test_new_missing_and_hidden_models(app):
    folder = Path(app.store.data["modelDirectories"][0])
    (folder / "a.fake").unlink()
    (folder / "fresh.fake").touch()
    os.utime(folder / "fresh.fake", (1, 1))
    revision = app.state()["revision"]
    app.rescan()
    assert app.state()["revision"] > revision and model(app, "a")["missing"] and not model(app, "b")["missing"]
    assert model(app, "fresh")["new"] and "fresh" in json.loads(app.store.path.read_text())["models"]
    app.start("fresh", "Starting settings")
    settle(app)
    assert not model(app, "fresh")["new"]
    edit(app, lambda d: d["models"]["b"].update(hidden=True))
    assert "b" not in [m["name"] for m in app.overview()["models"]]


def test_unreadable_directory_keeps_everything(app):
    before = app.store.path.read_text()
    edit(app, lambda d: d.update(modelDirectories=["/no/such/place"]))
    app.rescan()
    shown = app.overview()
    assert [d["path"] for d in shown["modelDirectories"]] == ["/no/such/place"] and shown["modelDirectories"][0]["error"]
    assert shown["models"] == [] and len(app.store.data["models"]) == 2 and before  # none is under the listed folder


def test_add_model_directory(app, tmp_path):
    first = app.store.data["modelDirectories"][0]
    for missing in (str(tmp_path / "gone"), " "):
        with pytest.raises(Refused, match="isn't a folder"):
            app.add_model_directory(missing)
    (tmp_path / "other").mkdir()
    (tmp_path / "other/c.fake").touch()
    os.utime(tmp_path / "other/c.fake", (1, 1))
    app.add_model_directory(f" {tmp_path}/other/ ")
    assert app.store.data["modelDirectories"] == [first, str(tmp_path / "other")]
    c = model(app, "c")
    assert c["new"] and (c["file"], c["folder"]) == (f"{tmp_path}/other/c.fake", str(tmp_path / "other"))
    (tmp_path / "link").symlink_to(tmp_path / "other")
    for listed in ("other", "other/", "link"):
        with pytest.raises(Refused, match="already"):
            app.add_model_directory(f"{tmp_path}/{listed}")
    assert len(app.store.data["modelDirectories"]) == 2


def test_a_folder_that_goes_away_keeps_its_models(app, tmp_path):
    second = tmp_path / "second"
    second.mkdir()
    (second / "c.fake").touch()
    old(second / "c.fake")
    app.add_model_directory(str(second))
    saved = app.store.path.read_text()
    second.rename(tmp_path / "unplugged")
    app.rescan()
    shown = app.overview()
    assert [d["error"] != "" for d in shown["modelDirectories"]] == [False, True]
    c = model(app, "c")
    assert c["missing"] and c["away"] and c["folder"] == str(second) and not model(app, "a")["away"]
    assert app.store.path.read_text() == saved
    with pytest.raises(Refused, match="isn't connected"):
        app.start("c", "Starting settings")
    (tmp_path / "unplugged").rename(second)
    app.rescan()
    assert not model(app, "c")["missing"] and len(app.store.data["models"]) == 3


@pytest.fixture
def linked(app, tmp_path) -> tuple[Path, Path]:
    """Two listed folders: x is in the second, and its entry is written through a link in the first; y is only in the second."""
    first, second = Path(app.store.data["modelDirectories"][0]), tmp_path / "second"
    (second / "in").mkdir(parents=True)
    for file in (first / "a.fake", first / "b.fake", second / "in/x.fake", second / "y.fake"):
        file.touch()
        old(file)
    (first / "link").symlink_to(second / "in")
    app.rescan()
    app.add_model_directory(str(second))
    assert {name: m["file"] for name, m in app.store.data["models"].items()} == {
        "a": f"{first}/a.fake", "b": f"{first}/b.fake", "x": f"{first}/link/x.fake", "y": f"{second}/y.fake"}
    return first, second


@pytest.mark.parametrize("start", ["models", "shortcut"])
def test_a_model_whose_link_is_away_is_not_adopted_twice(app, linked, tmp_path, start):
    first, _ = linked
    (tmp_path / "shortcut").symlink_to(first)
    edit(app, lambda d: d["models"]["x"].update(file=f"{tmp_path}/{start}/link/x.fake"))
    saved = app.store.path.read_text()
    first.rename(tmp_path / "unplugged")
    app.rescan()
    assert app.store.path.read_text() == saved and model(app, "y")["missing"] is False
    (tmp_path / "unplugged").rename(first)
    app.rescan()
    assert app.store.path.read_text() == saved and [m["name"] for m in app.overview()["models"]] == ["a", "b", "x", "y"]


def test_a_new_file_is_adopted_while_another_folder_is_away(app, linked, tmp_path):
    first, second = linked
    first.rename(tmp_path / "unplugged")
    (second / "new.fake").touch()
    old(second / "new.fake")
    app.rescan()
    assert list(app.store.data["models"]) == ["a", "b", "x", "y", "new"] and model(app, "new")["file"] == f"{second}/new.fake"


def test_adding_the_new_place_of_a_folder_that_is_gone_adopts_nothing_twice(app, linked, tmp_path):
    first, _ = linked
    first.rename(tmp_path / "moved")
    app.add_model_directory(str(tmp_path / "moved"))
    assert list(app.store.data["models"]) == ["a", "b", "x", "y"]
    app.change_model_directory(str(first), str(tmp_path / "moved"))
    assert list(app.store.data["models"]) == ["a", "b", "x", "y"] and not any(m["missing"] for m in app.overview()["models"])


def test_a_model_is_away_when_the_folder_its_link_leads_to_is(app, linked, tmp_path):
    first, second = linked
    second.rename(tmp_path / "unplugged")
    app.rescan()
    x = model(app, "x")
    assert (x["missing"], x["away"], x["folder"]) == (True, True, str(first)) and not model(app, "a")["away"]
    with pytest.raises(Refused, match=f"x's folder isn't connected: {second}$"):
        app.start("x", "Starting settings")
    (tmp_path / "unplugged").rename(second)
    app.rescan()
    x = model(app, "x")
    assert (x["missing"], x["away"]) == (False, False)


def test_a_file_gone_from_a_folder_that_is_there_is_missing_and_not_away(app, linked, tmp_path):
    first, second = linked
    (second / "in/x.fake").unlink()
    (second / "y.fake").unlink()
    first.rename(tmp_path / "unplugged")
    app.rescan()
    assert (model(app, "x")["away"], model(app, "y")["missing"], model(app, "y")["away"]) == (True, True, False)


def test_a_running_model_outlives_its_folder(app, tmp_path):
    app.start("a", "First")
    settle(app)
    Path(app.store.data["modelDirectories"][0]).rename(tmp_path / "unplugged")
    app.rescan()
    app.tick()
    assert model(app, "a")["away"]
    assert (app.state()["state"], app.state()["model"]) == ("running", "a")


def test_a_file_found_under_another_name_is_not_adopted_twice(app, tmp_path):
    folder = Path(app.store.data["modelDirectories"][0])
    (tmp_path / "link").symlink_to(folder)
    edit(app, lambda d: d["models"]["a"].update(file=f"{tmp_path}/link/a.fake"))
    old(folder / "a.fake")
    old(folder / "b.fake")
    app.rescan()
    assert len(app._scan.models) == 2
    assert len(app.store.data["models"]) == 2


def test_change_keeps_versions_and_pi_links(app, tmp_path):
    folder, moved = Path(app.store.data["modelDirectories"][0]), tmp_path / "moved"
    app.harness_put("a")
    versions = app.store.data["models"]["a"]["versions"]
    folder.rename(moved)
    app.change_model_directory(f"{folder}/", str(moved))
    data = app.store.data
    assert data["modelDirectories"] == [str(moved)] and data["models"]["a"]["file"] == f"{moved}/a.fake"
    assert data["models"]["a"]["versions"] == versions and data["harnesses"]["pi"]["models"] == ["a"]
    assert not model(app, "a")["missing"] and len(data["models"]) == 2


def test_change_below_a_listed_folder(app, tmp_path):
    folder, other = Path(app.store.data["modelDirectories"][0]), tmp_path / "other"
    (folder / "sub").mkdir()
    (folder / "sub/c.fake").touch()
    gguf(folder / "sub/mmproj.gguf", **{"general.type": "mmproj"})
    old(folder / "sub/c.fake")
    old(folder / "sub/mmproj.gguf")
    app.rescan()
    assert app.store.data["models"]["c"]["companions"] == {"mmproj": f"{folder}/sub/mmproj.gguf"}
    other.mkdir()
    (folder / "sub").rename(other / "sub")
    app.change_model_directory(str(folder / "sub"), str(other / "sub"))
    entry = app.store.data["models"]["c"]
    assert app.store.data["modelDirectories"] == [str(folder)]
    assert entry["file"] == f"{other}/sub/c.fake" and entry["companions"]["mmproj"].startswith(f"{other}/sub/")
    assert "c" not in [m["name"] for m in app.overview()["models"]]
    app.add_model_directory(str(other))
    assert not model(app, "c")["missing"] and len(app.store.data["models"]) == 3


def test_change_goes_by_whole_folder_names(app, tmp_path):
    folder = app.store.data["modelDirectories"][0]
    edit(app, lambda d: d["models"]["b"].update(file=f"{folder}-old/b.fake"))
    Path(folder).rename(tmp_path / "moved")
    app.change_model_directory(folder, str(tmp_path / "moved"))
    assert app.store.data["models"]["a"]["file"] == f"{tmp_path}/moved/a.fake"
    assert app.store.data["models"]["b"]["file"] == f"{folder}-old/b.fake"


def test_change_onto_a_listed_folder_drops_the_old_one(app, tmp_path):
    folder, other = app.store.data["modelDirectories"][0], tmp_path / "other"
    other.mkdir()
    app.add_model_directory(str(other))
    for name in ("a.fake", "b.fake"):
        Path(folder, name).rename(other / name)
    app.change_model_directory(folder, f"{other}/")
    assert app.store.data["modelDirectories"] == [str(other)]
    assert app.store.data["models"]["a"]["file"] == f"{other}/a.fake"


def test_change_saves_a_home_path_as_written(app, tmp_path, monkeypatch):
    folder = app.store.data["modelDirectories"][0]
    monkeypatch.setenv("HOME", str(tmp_path))
    Path(folder).rename(tmp_path / "moved")
    app.change_model_directory(folder, "~/moved")
    assert app.store.data["modelDirectories"] == ["~/moved"] and app.store.data["models"]["a"]["file"] == "~/moved/a.fake"
    (tmp_path / "moved").rename(folder)
    app.change_model_directory(f"{tmp_path}/moved", folder)
    assert app.store.data["modelDirectories"] == [folder] and app.store.data["models"]["a"]["file"] == f"{folder}/a.fake"


def test_change_never_lands_on_a_model_that_moves_too(app):
    folder = Path(app.store.data["modelDirectories"][0])
    (folder / "sub").mkdir()
    (folder / "sub/a.fake").touch()
    old(folder / "sub/a.fake")
    app.rescan()
    before = app.store.path.read_text()
    with pytest.raises(Refused, match="already belongs to a-2"):
        app.change_model_directory(str(folder), str(folder / "sub"))
    assert app.store.path.read_text() == before


def test_change_refuses_while_the_files_are_still_in_the_old_folder(app, tmp_path):
    folder = app.store.data["modelDirectories"][0]
    before = app.store.path.read_text()
    with pytest.raises(Refused, match="a.fake is still in .* Move the folder first"):
        app.change_model_directory(folder, str(tmp_path))
    assert app.store.path.read_text() == before


def test_change_takes_along_a_file_that_is_at_neither_place(app, tmp_path):
    folder, moved = Path(app.store.data["modelDirectories"][0]), tmp_path / "moved"
    folder.rename(moved)
    (moved / "a.fake").unlink()
    app.change_model_directory(str(folder), str(moved))
    assert app.store.data["models"]["a"]["file"] == f"{moved}/a.fake"


def test_a_folder_listed_again_through_a_link_shows_its_cards(app, tmp_path):
    folder, link = Path(app.store.data["modelDirectories"][0]), tmp_path / "link"
    (folder / "a.fake").rename(tmp_path / "blob")
    (folder / "a.fake").symlink_to(tmp_path / "blob")  # a model file that is itself a link, as in a download cache
    link.symlink_to(folder)
    app.remove_model_directory(str(folder))
    app.add_model_directory(str(link))
    assert [(m["name"], m["folder"]) for m in app.overview()["models"]] == [("a", str(link)), ("b", str(link))]
    assert len(app.store.data["models"]) == 2


@pytest.mark.parametrize("typed", ["link", "models"])
def test_change_of_a_folder_listed_through_a_link_keeps_versions_and_pi_links(app, tmp_path, typed):
    folder, link, moved = Path(app.store.data["modelDirectories"][0]), tmp_path / "link", tmp_path / "moved"
    app.harness_put("a")
    versions = app.store.data["models"]["a"]["versions"]
    link.symlink_to(folder)
    app.remove_model_directory(str(folder))
    app.add_model_directory(str(link))
    folder.rename(moved)
    app.change_model_directory(str(tmp_path / typed), str(moved))
    data = app.store.data
    assert data["modelDirectories"] == [str(moved)] and data["models"]["a"]["file"] == f"{moved}/a.fake"
    assert data["models"]["a"]["versions"] == versions and data["harnesses"]["pi"]["models"] == ["a"]
    assert [m["name"] for m in app.overview()["models"]] == ["a", "b"] and len(data["models"]) == 2


@pytest.mark.parametrize("old,new,why", [("{tmp}/elsewhere", "{tmp}/moved", "isn't one of your model folders"),
                                         ("{folder}", "{tmp}/nowhere", "isn't a folder"), ("{folder}", "moved", "full path")])
def test_change_refuses(app, tmp_path, old, new, why):
    folder = app.store.data["modelDirectories"][0]
    (tmp_path / "moved").mkdir()
    before = app.store.path.read_text()
    with pytest.raises(Refused, match=why):
        app.change_model_directory(old.format(tmp=tmp_path, folder=folder), new.format(tmp=tmp_path, folder=folder))
    assert app.store.path.read_text() == before


@pytest.mark.parametrize("typed", ["", ".", "a.fake"])
def test_change_never_reads_a_relative_old_path_from_where_it_runs(app, tmp_path, monkeypatch, typed):
    (tmp_path / "moved").mkdir()
    monkeypatch.chdir(app.store.data["modelDirectories"][0])
    with pytest.raises(Refused, match="isn't one of your model folders"):
        app.change_model_directory(typed, str(tmp_path / "moved"))


def test_change_never_lands_on_another_model(app, tmp_path):
    folder, moved = app.store.data["modelDirectories"][0], tmp_path / "moved"
    moved.mkdir()
    (moved / "a.fake").touch()
    old(moved / "a.fake")
    app.add_model_directory(str(moved))
    assert len(app.store.data["models"]) == 3
    before = app.store.path.read_text()
    with pytest.raises(Refused, match="already belongs to"):
        app.change_model_directory(str(folder), str(moved))
    assert app.store.path.read_text() == before


@pytest.fixture
def adopted_again(app, tmp_path) -> tuple[Path, Path]:
    """Part of the first folder was moved into the second, and a scan gave the file there a fresh entry, c-2."""
    first, second = Path(app.store.data["modelDirectories"][0]), tmp_path / "second"
    (first / "part").mkdir()
    (first / "part/c.fake").touch()
    old(first / "part/c.fake")
    second.mkdir()
    app.add_model_directory(str(second))
    app.save_version("c", "Big", "fake", {"context": 4096}, "")
    app.harness_put("c")
    (first / "part").rename(second / "part")
    app.rescan()
    assert app.store.data["models"]["c-2"]["file"] == f"{second}/part/c.fake"
    return first / "part", second / "part"


def test_change_takes_a_file_over_from_an_untouched_entry(app, adopted_again):
    before, now = adopted_again
    versions, fresh = app.store.data["models"]["c"]["versions"], app.store.data["models"]["c-2"]
    app.change_model_directory(str(before), str(now))
    data = app.store.data
    assert data["models"]["c"]["file"] == f"{now}/c.fake" and data["models"]["c"]["versions"] == versions
    assert data["harnesses"]["pi"]["models"] == ["c"] and data["models"]["c-2"] == fresh | {"hidden": True}
    assert [m["name"] for m in app.overview()["models"]] == ["a", "b", "c"] and not model(app, "c")["missing"]


@pytest.mark.parametrize("touch", [
    lambda d: d["models"]["c-2"]["versions"].append({"name": "Mine", "runtime": "fake", "settings": {}}),
    lambda d: d["models"]["c-2"]["versions"][0].update(name="Mine"),
    lambda d: d["models"]["c-2"].update(current="Starting settings"),
    lambda d: d["harnesses"]["pi"]["models"].append("c-2"),
    lambda d: d["harnesses"].update(other={"models": ["c-2"]}),
    lambda d: d["models"]["c-2"].update(favorite=True),
    lambda d: d["models"]["c-2"]["versions"][0].update(favorite=True),
])
def test_change_takes_nothing_from_an_entry_that_was_used(app, adopted_again, touch):
    before, now = adopted_again
    edit(app, touch)
    saved = app.store.path.read_text()
    with pytest.raises(Refused, match="already belongs to c-2, which has been used or set up already. Remove c or c-2 from the setup file, then change the folder again"):
        app.change_model_directory(str(before), str(now))
    assert app.store.path.read_text() == saved


@pytest.mark.parametrize("removed", ["c", "c-2"])
def test_removing_one_of_the_two_entries_is_a_way_out(app, adopted_again, removed):
    before, now = adopted_again

    def change(d):
        d["models"]["c-2"]["versions"][0]["name"] = "Mine"
        d["models"].pop(removed)
        d["harnesses"]["pi"]["models"] = [name for name in ["c"] if name != removed]
    edit(app, change)
    app.rescan()
    app.change_model_directory(str(before), str(now))
    assert [m["name"] for m in app.overview()["models"] if m["file"] == f"{now}/c.fake"] == [{"c": "c-2", "c-2": "c"}[removed]]


def test_change_into_a_folder_below_takes_over_what_a_scan_adopted(app):
    folder = Path(app.store.data["modelDirectories"][0])
    (folder / "sub").mkdir()
    for name in ("a.fake", "b.fake"):
        (folder / name).rename(folder / "sub" / name)
        old(folder / "sub" / name)
    app.rescan()
    assert list(app.store.data["models"]) == ["a", "b", "a-2", "b-2"]
    app.change_model_directory(str(folder), str(folder / "sub"))
    assert [(m["name"], m["file"], m["missing"]) for m in app.overview()["models"]] == [
        ("a", f"{folder}/sub/a.fake", False), ("b", f"{folder}/sub/b.fake", False)]


def test_change_keeps_two_files_apart_while_both_are_there(app, adopted_again):
    before, now = adopted_again
    before.mkdir()
    (before / "c.fake").touch()
    saved = app.store.path.read_text()
    with pytest.raises(Refused, match=f"already belongs to c-2, and {before}/c.fake is still there too"):
        app.change_model_directory(str(before), str(now))
    assert app.store.path.read_text() == saved
    (before / "c.fake").unlink()  # what the message asks for
    app.change_model_directory(str(before), str(now))
    assert model(app, "c")["file"] == f"{now}/c.fake"


def test_remove_takes_the_cards_and_keeps_the_entries(app):
    folder = app.store.data["modelDirectories"][0]
    app.harness_put("a")
    app.remove_model_directory(folder)
    assert app.overview()["models"] == [] and app.overview()["modelDirectories"] == []
    assert len(app.store.data["models"]) == 2 and app.store.data["harnesses"]["pi"]["models"] == ["a"]
    with pytest.raises(Refused, match="isn't one of your model folders"):
        app.remove_model_directory(folder)
    app.add_model_directory(folder)
    assert len(app.overview()["models"]) == 2 and len(app.store.data["models"]) == 2


def test_the_folder_a_model_is_in(app):
    folder = app.store.data["modelDirectories"][0]

    def change(d):
        d["modelDirectories"] = [folder, f"{folder}/sub/"]
        d["models"]["b"]["file"] = f"{folder}/sub/b.fake"
        d["models"]["c"] = d["models"]["a"] | {"file": f"{folder}-2/c.fake"}
    edit(app, change)
    assert [model(app, name)["folder"] for name in "ab"] == [folder, f"{folder}/sub/"]
    assert "c" not in [m["name"] for m in app.overview()["models"]]  # not under a listed folder, only alike in name


def test_revision_follows_pi(app):
    revision = app.state()["revision"]
    assert app.state()["revision"] == revision
    put(app.pi.file, '{"providers": { }}')
    assert app.state()["revision"] > revision


def test_context_left_to_the_model(app):
    app.save_version("a", "Auto", "fake", {"context": ""}, "")
    app.harness_put("a")
    assert pi(app)["a"].context == 2048


def again(app) -> App:
    """Syncyard after a restart, while the model keeps running."""
    return App(Store(app.store.path, app.store.state), app.runner)


def test_restart_never_tells_pi_about_an_edit(app):
    app.harness_put("a")
    app.start("a", "First")
    settle(app)
    edit(app, lambda d: d["models"]["a"]["versions"][0]["settings"].update(context=8192))
    later = again(app)
    later.tick()
    assert pi(later)["a"].context == 2048 and later.state()["state"] == "running" and later.state()["older"]


def test_edit_while_loading_stays_out_of_pi(app):
    app.save_version("a", "Slow", "fake", {"context": 4096, "delay": 1}, "")
    app.harness_put("a")
    app.start("a", "Slow")
    edit(app, lambda d: d["models"]["a"]["versions"][1]["settings"].update(context=65536))
    assert settle(app)["older"] and pi(app)["a"].context == 4096


def test_own_context_survives_a_restart(app):
    file = Path(app.store.data["modelDirectories"][0], "big.gguf")
    gguf(file, **{"general.type": "model", "tokenizer.chat_template": "x", "general.architecture": "q", "q.context_length": 262144})
    old(file)
    edit(app, lambda d: d["runtimes"]["fake"]["opens"].append("*.gguf"))
    app.rescan()
    app.save_version("big", "Auto", "fake", {}, "")
    app.harness_put("big")
    app.start("big", "Auto")
    settle(app)
    later = again(app)
    later.tick()
    assert pi(later)["big"].context == 262144


def test_pi_keeps_the_context_of_a_model_that_is_away(app, tmp_path):
    folder = Path(app.store.data["modelDirectories"][0])
    gguf(folder / "big.gguf", **{"general.type": "model", "tokenizer.chat_template": "x", "general.architecture": "q", "q.context_length": 262144})
    edit(app, lambda d: d["runtimes"]["fake"]["opens"].append("*.gguf"))
    app.rescan()
    app.save_version("big", "Auto", "fake", {}, "")
    app.harness_put("big")
    app.harness_put("a")
    assert entry(app, "big")["state"] == "matches" and pi(app)["big"].context == 262144
    folder.rename(tmp_path / "unplugged")
    app.harness_update_all()  # also before a scan has noticed
    assert pi(app)["big"].context == 262144
    edit(app, lambda d: d["models"]["a"]["versions"][0]["settings"].update(context=4096))
    app.rescan()
    assert model(app, "big")["away"] and model(app, "big")["harness"]["differences"] == []
    assert (entry(app, "big")["state"], entry(app, "a")["state"]) == ("matches", "out of date")
    app.harness_update_all()
    assert (pi(app)["big"].context, pi(app)["a"].context) == (262144, 4096)


def test_start_looks_for_files_first(app):
    file = Path(app.store.data["modelDirectories"][0], "c.fake")
    file.touch()
    old(file)
    app.start("a", "First")
    assert "c" in app.store.data["models"]


def test_directory_without_access(app):
    directory = Path(app.store.data["modelDirectories"][0])
    directory.chmod(0)
    try:
        app.rescan()
        shown = app.overview()
        with pytest.raises(Refused, match="isn't connected"):
            app.start("a", "First")
    finally:
        directory.chmod(0o755)
    assert "can't be read" in shown["modelDirectories"][0]["error"] and all(m["missing"] and m["away"] for m in shown["models"])


def test_image_file_that_arrives_later(app):
    folder = Path(app.store.data["modelDirectories"][0], "m")
    edit(app, lambda d: d["runtimes"]["fake"]["opens"].append("*.gguf"))
    gguf(folder / "big.gguf", **{"general.type": "model", "tokenizer.chat_template": "x"})
    old(folder / "big.gguf")
    app.rescan()
    assert model(app, "big")["companions"] == {}
    gguf(folder / "mmproj.gguf", **{"general.type": "mmproj"})
    old(folder / "mmproj.gguf")
    app.rescan()
    assert model(app, "big")["companions"] == {"mmproj": f"{folder}/mmproj.gguf"}
    edit(app, lambda d: d["models"]["big"]["companions"].update(mmproj="/m/other.gguf"))
    app.rescan()
    assert model(app, "big")["companions"] == {"mmproj": "/m/other.gguf"}


def test_default_that_does_not_fit_a_new_model(app):
    edit(app, lambda d: d["runtimes"]["fake"]["settings"]["images"].update(default="on"))
    file = Path(app.store.data["modelDirectories"][0], "c.fake")
    file.touch()
    old(file)
    app.rescan()
    assert app.store.data["models"]["c"]["versions"][0]["settings"] == {"context": 2048}


def test_start_waits_for_a_look_at_the_state(app):
    look, inside, go = app.runner.status, threading.Event(), threading.Event()

    def slow():
        inside.set()
        go.wait(5)
        return look()
    app.runner.status = slow
    tick = threading.Thread(target=app.tick)
    tick.start()
    inside.wait()
    app.runner.status = look
    threading.Timer(0.3, go.set).start()
    app.start("a", "First")
    tick.join()
    assert settle(app)["state"] == "running"


def test_the_same_model_twice_in_pi(app):
    port = app.store.data["runtimes"]["fake"]["port"]
    app.pi.file.write_text(json.dumps({"providers": {
        "right": {"baseUrl": f"http://127.0.0.1:{port}/v1", "models": [{"id": "a", "contextWindow": 1}]},
        "old": {"baseUrl": "http://127.0.0.1:8080/v1", "models": [{"id": "a", "contextWindow": 1}]}}}))
    app.harness_put("a")
    assert model(app, "a")["harness"]["differences"] == []
    rows = {e["provider"]: e["state"] for e in app.overview()["harnesses"]["pi"]["entries"]}
    assert rows == {"right": "matches", "old": "another copy"}
    app.harness_remove("a", "old")
    assert [(e.provider, e.name) for e in app.pi.entries()] == [("right", "a")] and app.store.data["harnesses"]["pi"]["models"] == ["a"]


def test_update_all_makes_one_backup(app):
    app.harness_put("a")
    app.harness_put("b")
    def bigger(data):
        for m in data["models"].values():
            m["versions"][0]["settings"]["context"] = 4096
    edit(app, bigger)
    folder = app.store.state / "backups"
    before = len([f for f in folder.iterdir() if "models" in f.name])
    app.harness_update_all()
    assert {e.context for e in app.pi.entries()} == {4096}
    assert len([f for f in folder.iterdir() if "models" in f.name]) == before + 1


@pytest.mark.parametrize("change", [
    lambda d: d["harnesses"]["pi"].update(file=""),
    lambda d: d["harnesses"]["pi"].update(file="/"),
    lambda d: d["harnesses"].pop("pi"),
    lambda d: d["runtimes"]["fake"]["settings"]["context"].update(group="sampling"),
    lambda d: d["runtimes"]["fake"]["settings"]["context"].update(default=""),
    lambda d: d["runtimes"]["fake"]["settings"].update(context={"type": "text", "default": "32k", "arguments": []}),
    lambda d: d["runtimes"]["fake"]["settings"].pop("context"),
    lambda d: d["models"]["a"].update(title=None),
])
def test_an_odd_setup_is_explained_or_works(app, change):
    """Whatever the check lets through must not break the page."""
    def both(data):
        for m in data["models"].values():
            m["versions"][0]["settings"] = {}
        change(data)
    edit(app, both)
    app.state()
    app.overview()
    if not app.store.error:
        assert all(v["told"]["context"] > 0 for m in app.overview()["models"] for v in m["versions"])


@pytest.mark.parametrize("entry", [{"id": "a", "input": None, "contextWindow": None}, {"id": "a", "input": 3, "contextWindow": "32k", "maxTokens": "x"}])
def test_an_odd_pi_entry_is_shown(app, entry):
    app.pi.file.write_text(json.dumps({"providers": {"x": {"baseUrl": 5, "models": []}, "l": {"baseUrl": "http://127.0.0.1:1/v1", "models": [entry]}}}))
    assert app.overview()["harnesses"]["pi"]["entries"][0]["context"] == 0
    app.harness_put("a")
    assert pi(app)["a"].context == 2048


def test_pi_is_told_the_levels_of_the_model_file(app):
    gguf(Path(app.store.data["modelDirectories"][0]) / "t.gguf", **{"tokenizer.chat_template": "{{ enable_thinking }}{% if reasoning_effort not in ('low', 'high') %}"})
    edit(app, lambda d: d["models"]["a"].update(file=d["modelDirectories"][0] + "/t.gguf", thinking=True))
    app.harness_put("a")
    provider = next(iter(json.loads(Path(app.store.data["harnesses"]["pi"]["file"]).read_text())["providers"].values()))
    assert provider["models"][0]["thinkingLevelMap"] == {"off": "none", "minimal": None, "low": "low", "medium": None, "high": "high"}


def test_a_model_comes_back_to_pi_as_it_was(app):
    app.harness_put("a")
    file = Path(app.store.data["harnesses"]["pi"]["file"])
    file.write_text(file.read_text().replace('"name": "A"', '"name": "Mine"'))
    app.harness_remove("a", entry(app, "a")["provider"])
    app.harness_put("a")
    assert '"name": "Mine"' in file.read_text()


OPENAI = {"compat": {"thinkingFormat": "openai", "supportsReasoningEffort": True}}


def thinker(app, efforts: str = '["max", "high", "low", "none"]') -> None:
    """Model a thinks, and only its server knows how."""
    def change(d):
        d["runtimes"]["fake"]["pi"] = OPENAI
        d["models"]["a"]["thinking"] = True
        d["models"]["a"]["versions"][0]["extraArguments"] = ["--efforts", efforts]
    edit(app, change)


def in_pi(app, name: str) -> dict:
    return next(m for p in json.loads(app.pi.file.read_text())["providers"].values() for m in p["models"] if m["id"] == name)


LEVELS = {"off": "none", "minimal": None, "low": "low", "medium": None, "high": "high", "max": "max"}


def test_levels_come_from_the_server_once_it_runs(app):
    thinker(app)
    app.harness_put("a")
    assert "thinkingLevelMap" not in in_pi(app, "a")
    app.start("a", "First")
    settle(app)
    assert in_pi(app, "a")["thinkingLevelMap"] == LEVELS


def test_levels_when_the_running_model_is_added(app):
    thinker(app)
    app.start("a", "First")
    settle(app)
    app.harness_put("a")
    app.harness_put("b")
    assert in_pi(app, "a")["thinkingLevelMap"] == LEVELS and "thinkingLevelMap" not in in_pi(app, "b")


@pytest.mark.parametrize("own", [{"thinkingLevelMap": {"low": "low"}}, {"compat": {"x": 1}}, {"reasoning": False}])
def test_levels_set_by_hand_are_kept(app, own):
    thinker(app)
    app.harness_put("a")
    data = json.loads(app.pi.file.read_text())
    data["providers"]["syncyard-fake"]["models"][0] |= own
    app.pi.file.write_text(json.dumps(data))
    before = in_pi(app, "a")
    app.start("a", "First")
    settle(app)
    assert in_pi(app, "a") == before


def test_a_server_that_only_turns_thinking_on_and_off(app):
    thinker(app, '["none"]')
    app.harness_put("a")
    app.start("a", "First")
    settle(app)
    assert in_pi(app, "a")["thinkingLevelMap"] == {"off": "none", "minimal": None, "low": None, "medium": None, "high": "high"}


def default(app, provider: str, name: str) -> None:
    put(app.pi.file.with_name("settings.json"), json.dumps({"defaultProvider": provider, "defaultModel": name}))


def test_a_new_port_keeps_pis_default(app):
    app.harness_put("a")
    app.harness_put("b")
    default(app, "syncyard-fake", "a")
    port = free_port()
    app.save_runtime("fake", sys.executable + " " + FAKE_SERVER, port)
    app.harness_update_all()
    assert {(e.provider, e.port) for e in app.pi.entries()} == {("syncyard-fake", port)}
    shown = app.overview()["harnesses"]["pi"]
    assert shown["lostDefault"] == "" and [e["isDefault"] for e in shown["entries"]] == [True, False]


def test_a_lost_default_is_shown(app):
    app.harness_put("a")
    app.harness_put("b")
    default(app, "syncyard-fake", "a")
    app.add_runtime("other", f"{sys.executable} {FAKE_SERVER} --file {{file}} --name {{name}} --port {{port}}", free_port(), "*.fake", "/health")
    app.save_version("a", "Moved", "other", {}, "")
    app.start("a", "Moved")
    settle(app)
    assert pi(app)["a"].provider == "syncyard-other" and "default" in app.overview()["harnesses"]["pi"]["lostDefault"]
    default(app, "syncyard-other", "a")
    assert app.overview()["harnesses"]["pi"]["lostDefault"] == ""


def test_hand_made_values_stay_for_a_runtime_without_such_settings(app):
    app.add_runtime("other", "srv {file} --port {port}", free_port(), "*.fake", "/health")
    app.save_version("a", "Other", "other", {}, "--ctx 8192")
    app.harness_put("a")
    data = json.loads(app.pi.file.read_text())
    data["providers"]["syncyard-other"]["models"][0] |= {"contextWindow": 8192, "input": ["text", "image"]}
    app.pi.file.write_text(json.dumps(data))
    assert entry(app, "a")["state"] == "matches" and entry(app, "a")["note"] == ""
    app.harness_put("a")
    assert (pi(app)["a"].context, pi(app)["a"].images) == (8192, True)


def test_removing_the_tuned_copy_then_the_leftover(app):
    port = app.store.data["runtimes"]["fake"]["port"]
    app.pi.file.write_text(json.dumps({"providers": {
        "right": {"baseUrl": f"http://127.0.0.1:{port}/v1", "models": [{"id": "a", "name": "tuned", "contextWindow": 2048}]},
        "old": {"baseUrl": "http://127.0.0.1:8080/v1", "models": [{"id": "a", "name": "leftover"}]}}}))
    app.harness_remove("a", "right")
    app.harness_remove("a", "old")
    app.harness_put("a")
    assert in_pi(app, "a")["name"] == "tuned"


def test_removing_the_tuned_copy_then_another_on_the_same_port(app):
    port = app.store.data["runtimes"]["fake"]["port"]
    app.pi.file.write_text(json.dumps({"providers": {
        "right": {"baseUrl": f"http://127.0.0.1:{port}/v1", "models": [{"id": "a", "name": "tuned", "contextWindow": 2048}]},
        "copy": {"baseUrl": f"http://127.0.0.1:{port}/v1", "models": [{"id": "a", "name": "bare"}]}}}))
    app.harness_put("a")
    app.harness_remove("a", "right")
    app.harness_remove("a", "copy")
    app.harness_put("a")
    assert in_pi(app, "a")["name"] == "tuned"


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_new_port_leaves_another_local_server_alone(app, by_hand):
    other = {"baseUrl": "http://127.0.0.1:1234/v1", "models": [{"id": "a", "name": "theirs"}]}
    app.pi.file.write_text(json.dumps({"providers": {"lmstudio": other}}))
    app.harness_put("b")
    data = json.loads(app.pi.file.read_text())
    data["providers"]["syncyard-fake"]["models"].append({"id": "a", "name": "ours"})
    app.pi.file.write_text(json.dumps(data))
    app.harness_put("a")
    port = free_port()
    if by_hand:
        edit(app, lambda d: d["runtimes"]["fake"].update(port=port))
    else:
        app.save_runtime("fake", sys.executable + " " + FAKE_SERVER, port)
    assert [(e["provider"], e["state"]) for e in app.overview()["harnesses"]["pi"]["entries"] if e["name"] == "a"] == [
        ("lmstudio", "another copy"), ("syncyard-fake", "out of date")]
    app.harness_update_all()
    providers = json.loads(app.pi.file.read_text())["providers"]
    assert providers["lmstudio"] == other and providers["syncyard-fake"]["baseUrl"] == f"http://127.0.0.1:{port}/v1"
    assert [m["id"] for m in providers["syncyard-fake"]["models"]] == ["b", "a"]


def test_a_provider_made_by_hand_also_follows_a_new_port(app):
    old = app.store.data["runtimes"]["fake"]["port"]
    app.pi.file.write_text(json.dumps({"providers": {"mine": {"baseUrl": f"http://127.0.0.1:{old}/v1", "models": [{"id": "a"}]}}}))
    port = free_port()
    app.save_runtime("fake", sys.executable + " " + FAKE_SERVER, port)
    app.harness_put("a")
    assert [(e.provider, e.port) for e in app.pi.entries()] == [("mine", port)]


def test_an_output_limit_without_a_known_context(app):
    port = free_port()
    app.add_runtime("other", "srv {file} --port {port}", port, "*.fake", "/health")
    app.save_version("a", "Other", "other", {}, "")
    app.pi.file.write_text(json.dumps({"providers": {"x": {"baseUrl": f"http://127.0.0.1:{port}/v1", "models": [{"id": "a", "maxTokens": 4096}]}}}))
    assert entry(app, "a")["note"] == ""


def test_revision_notices_an_installed_program_and_a_restart(app, tmp_path):
    program = tmp_path / "srv"
    edit(app, lambda d: d["runtimes"]["fake"]["command"].__setitem__(0, str(program)))
    revision = app.state()["revision"]
    program.write_text("")
    program.chmod(0o755)
    assert app.state()["revision"] > revision
    later = app.state()["revision"]
    time.sleep(0.01)
    assert again(app).state()["revision"] > later


def test_add_a_relative_model_directory(app, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for path in ("models", "~nosuchuser/models"):
        with pytest.raises(Refused, match="full path"):
            app.add_model_directory(path)


def test_overview_lists_folders_nothing_opens(app):
    folder = Path(app.store.data["modelDirectories"][0])
    (folder / "speech").mkdir()
    (folder / "speech" / "s.onnx").write_bytes(b"1234")
    os.utime(folder / "speech" / "s.onnx", (0, 0))
    app.rescan()
    assert app.overview()["others"] == [{"folder": f"{folder}/speech", "title": "speech", "size": 4, "files": 1, "type": "", "root": str(folder)}]
    (folder / "speech" / "s.onnx").rename(folder / "speech" / "kokoro.onnx")
    app.rescan()
    assert [o["type"] for o in app.overview()["others"]] == ["tts"]


def test_overview_says_what_type_a_model_is(app):
    assert [(m["type"], m["context"], m["tools"]) for m in app.overview()["models"]] == [("llm", None, False)] * 2  # not looked at yet
    for name in ("a.fake", "b.fake"):
        os.utime(Path(app.store.data["modelDirectories"][0]) / name, (1, 1))  # long since arrived
    app.rescan()
    assert [(m["type"], m["context"], m["tools"]) for m in app.overview()["models"]] == [("llm", None, True)] * 2


def test_only_a_model_that_chats_calls_tools(app):
    folder = Path(app.store.data["modelDirectories"][0])
    edit(app, lambda d: d["runtimes"]["fake"]["opens"].append("*.gguf"))
    gguf(folder / "hears.gguf", **MODEL | {"tokenizer.chat_template": "{{ tools }}"})
    for name in ("a.fake", "b.fake"):
        os.utime(folder / name, (1, 1))
    app.rescan()
    edit(app, lambda d: [d["models"][name].update(type="asr") for name in ("a", "hears")])
    assert {m["name"]: (m["type"], m["tools"]) for m in app.overview()["models"]} == {"a": ("asr", False), "b": ("llm", True), "hears": ("asr", False)}


def test_a_type_set_right_in_the_setup_file_gives_the_tools_back(app):
    folder = Path(app.store.data["modelDirectories"][0])
    (folder / "whisper-x.fake").touch()
    os.utime(folder / "whisper-x.fake", (1, 1))
    app.rescan()
    assert (model(app, "whisper-x")["type"], model(app, "whisper-x")["tools"]) == ("asr", False)
    edit(app, lambda d: d["models"]["whisper-x"].update(type="llm"))  # it only has the name of one
    assert (model(app, "whisper-x")["type"], model(app, "whisper-x")["tools"]) == ("llm", True)


def test_overview_reads_context_and_tools_from_a_gguf_file(app):
    folder = Path(app.store.data["modelDirectories"][0])
    edit(app, lambda d: d["runtimes"]["fake"]["opens"].append("*.gguf"))
    gguf(folder / "chat.gguf", **MODEL | {"tokenizer.chat_template": "{{ tools }}"})
    gguf(folder / "plain.gguf", **MODEL)
    app.rescan()
    assert [(m["type"], m["context"], m["tools"]) for m in map(lambda n: model(app, n), ("chat", "plain"))] == [("llm", 8192, True), ("llm", 8192, False)]


def test_the_setup_file_can_say_the_type(app):
    edit(app, lambda d: d["models"]["a"].update(type="ocr"))
    app.rescan()
    assert model(app, "a")["type"] == "ocr" and model(app, "b")["type"] == "llm"


def test_a_wrong_type_in_the_setup_file_is_refused(app):
    edit(app, lambda d: d["models"]["a"].update(type="speech"))
    assert "models.a.type: Must be one of: llm, vlm, asr" in app.state()["configError"]
    assert model(app, "a")["type"] == "llm"  # the last good file is still used


def test_an_image_file_or_a_version_with_images_makes_a_vlm(app):
    def change(d):
        d["runtimes"]["fake"]["settings"]["images"]["choices"]["on"] = []  # like a runtime that needs no image file
        d["models"]["a"]["companions"]["mmproj"] = d["models"]["b"]["file"]
        d["models"]["b"]["versions"][0]["settings"]["images"] = "on"
    edit(app, change)
    for name in ("a.fake", "b.fake"):
        os.utime(Path(app.store.data["modelDirectories"][0]) / name, (1, 1))  # long since arrived, so the scan has them
    app.rescan()
    assert [m["type"] for m in app.overview()["models"]] == ["vlm", "vlm"]
    edit(app, lambda d: d["models"]["a"].update(type="llm"))
    assert model(app, "a")["type"] == "llm"


def test_a_model_whose_file_is_gone_keeps_the_type_its_name_gives(app):
    folder = Path(app.store.data["modelDirectories"][0])
    (folder / "whisper-x.fake").touch()
    os.utime(folder / "whisper-x.fake", (1, 1))
    app.rescan()
    assert model(app, "whisper-x")["type"] == "asr"
    for name in ("whisper-x.fake", "a.fake"):
        (folder / name).unlink()
    app.rescan()
    gone = {m["name"]: (m["missing"], m["type"], m["context"], m["tools"]) for m in app.overview()["models"]}
    assert gone["whisper-x"] == (True, "asr", None, False) and gone["a"] == (True, "llm", None, False)


# ---- Favorites and families

def test_favorite_belongs_to_the_card(app):
    edit(app, lambda d: d["models"]["b"].update(title="A"))
    app.set_favorite("a", "", True)
    assert model(app, "a")["favorite"] and model(app, "b")["favorite"]  # one card, two files
    app.set_favorite("b", "", False)
    assert not model(app, "a")["favorite"] and "favorite" not in app.store.data["models"]["a"]


def test_favorite_leaves_other_cards_alone(app):
    app.set_favorite("a", "", True)
    assert not model(app, "b")["favorite"] and "favorite" not in app.store.data["models"]["b"]


def test_favorite_version(app):
    app.set_favorite("a", "First", True)
    assert [v["favorite"] for v in model(app, "a")["versions"]] == [True] and not model(app, "a")["favorite"]
    app.rename_version("a", "First", "Best")
    assert model(app, "a")["versions"][0]["favorite"]
    app.save_version("a", "Next", "fake", {}, "")
    assert [v["favorite"] for v in model(app, "a")["versions"]] == [True, False]
    app.set_favorite("a", "Best", False)
    assert "favorite" not in app.store.data["models"]["a"]["versions"][0]
    with pytest.raises(Refused, match="no version called Nope"):
        app.set_favorite("a", "Nope", True)
    with pytest.raises(Refused, match="no model called nope"):
        app.set_favorite("nope", "", True)


def test_a_star_changes_nothing_that_runs(app):
    app.start("a", "First")
    settle(app)
    app.set_favorite("a", "First", True)
    app.set_favorite("a", "", True)
    app.tick()
    assert app.state()["state"] == "running" and not app.state()["older"]


def test_family_is_the_first_folder_below(app, tmp_path):
    folder = tmp_path / "models" / "birds" / "wren"
    folder.mkdir(parents=True)
    (folder / "wren-1b.fake").touch()
    old(folder / "wren-1b.fake")
    app.rescan()
    assert (model(app, "wren-1b")["family"], model(app, "a")["family"]) == ("birds", "")


# ---- Ratings

def test_ratings_in_the_overview(app, tmp_path):
    assert app.state()["ratings"] == {"checking": 0, "of": 0, "checked": 0, "error": ""} and model(app, "a")["rating"] is None
    file = downloaded(tmp_path / "models", "a.fake")
    downloaded(tmp_path / "models", "b.fake")
    edit(app, lambda d: d["models"]["b"].update(hidden=True))
    with FakeHub() as hub:
        hub.pages = {"right/a": page(1234, [file.name, "b.fake"], [REV])}
        app.ratings.hub, hub.gate = hub.url, threading.Event()
        app.refresh_ratings()
        assert app.state()["ratings"]["of"] == 1  # a hidden model isn't asked about
        with pytest.raises(Refused, match="Ratings are being checked already"):
            app.refresh_ratings()
        before = app.state()["revision"]
        hub.gate.set()
        wait(lambda: app.state()["ratings"]["of"] == 0)
    assert app.state()["revision"] != before
    assert model(app, "a")["rating"] == {"page": "right/a", "likes": 1234}


# ---- What a model holds in memory

def test_memory_is_measured_and_kept(app, monkeypatch):
    monkeypatch.setattr("syncyard.app.vram", lambda pids: 5 * 10**9 if pids else None)
    assert model(app, "a")["memory"] is None
    app.start("a", "First")
    before = app.state()["revision"]
    settle(app)
    assert app.state()["revision"] != before
    held = model(app, "a")["memory"]
    assert held["ram"] > 10**6 and held["vram"] == 5 * 10**9 and (held["version"], held["runtime"]) == ("First", "fake")
    assert abs(held["measured"] - time.time()) < 20 and set(held) == {"ram", "vram", "version", "runtime", "measured"}
    app.rename_version("a", "First", "Mine")
    assert model(app, "a")["memory"]["version"] == "Mine"
    app.stop()
    assert model(app, "a")["memory"]["vram"] == 5 * 10**9 and model(app, "b")["memory"] is None
    assert model(again(app), "a")["memory"] == model(app, "a")["memory"]


def test_memory_follows_a_model_that_grows(app, monkeypatch):
    held = [10**9]
    monkeypatch.setattr("syncyard.app.vram", lambda pids: held[0])
    monkeypatch.setattr("syncyard.app.GPU_EVERY", 0)
    app.start("a", "First")
    settle(app)
    held[0] = 2 * 10**9
    app.state(gpu=False)
    assert model(app, "a")["memory"]["vram"] == 10**9  # no look at the GPU
    app.state()
    assert model(app, "a")["memory"]["vram"] == 2 * 10**9
    held[0] = 3 * 10**9
    app.start("b", "First")  # it unloads the first, after a last look
    assert model(app, "a")["memory"]["vram"] == 3 * 10**9 and model(app, "b")["memory"] is None


def test_nothing_is_measured_while_loading(app, monkeypatch):
    monkeypatch.setattr("syncyard.app.GPU_EVERY", 0)
    app.save_version("a", "Slow", "fake", {"delay": 30}, "")
    app.start("a", "Slow")
    app.tick()
    assert app.state()["state"] == "loading"
    app.stop()
    assert model(app, "a")["memory"] is None


def test_trouble_with_measuring_stops_nothing(app, monkeypatch):
    def trouble(pids):
        raise OSError("no")
    monkeypatch.setattr("syncyard.app.ram", trouble)
    monkeypatch.setattr("syncyard.app.GPU_EVERY", 0)
    app.start("a", "First")
    assert settle(app)["state"] == "running"
    app.stop()
    assert app.state()["state"] == "off" and model(app, "a")["memory"] is None


# ---- How far a model has loaded

def loading(app, **runtime) -> None:
    def change(d):
        d["runtimes"]["fake"].update(runtime)
        d["models"]["a"]["versions"][0]["settings"]["delay"] = 30
    edit(app, change)
    app.start("a", "First")


def test_progress_from_the_log(app, monkeypatch):
    lines = []
    monkeypatch.setattr(app.runner, "log", lambda invocation, lines_=20: lines)
    assert app.state()["progress"] is None
    loading(app, progress=r"(\d+) of (\d+)")
    assert app.state()["state"] == "loading" and app.state()["progress"] is None
    lines.append("1 of 4")
    assert app.state(gpu=False)["progress"] == 0.25
    lines.append("3 of 4")
    assert app.state()["progress"] == 0.75
    lines.append("1 of 4")  # never back
    assert app.state()["progress"] == 0.75
    lines.append("4 of 4")  # not before it answers
    assert app.state()["progress"] == 0.99
    app.stop()
    assert app.state()["progress"] is None
    lines[:] = ["1 of 4"]
    app.start("a", "First")  # another load starts again
    assert app.state()["progress"] == 0.25


def test_progress_from_how_much_of_the_file_was_read(app, monkeypatch):
    monkeypatch.setattr("syncyard.app.file_read", lambda pids: 300)
    loading(app)
    assert app.state()["progress"] is None  # an empty file has no share
    app._path(app.store.data, "a").write_bytes(b"x" * 1000)
    assert app.state()["progress"] == 0.3


def test_progress_leaves_out_what_is_only_read_when_needed(app, monkeypatch):
    monkeypatch.setattr("syncyard.app.file_read", lambda pids: 300)
    monkeypatch.setattr("syncyard.app.scanner.on_demand", lambda path, commands: 600 if commands and "--file" in commands[0] else 0)
    app._path(app.store.data, "a").write_bytes(b"x" * 1000)
    loading(app)
    wait(lambda: app.state()["progress"] == 0.75)  # its command can be read once the program has taken over
    monkeypatch.setattr("syncyard.app.scanner.on_demand", lambda path, commands: 1000)  # nothing is left to measure by
    app.stop()
    app.start("a", "First")
    assert app.state()["progress"] is None


def test_trouble_with_progress_hides_it(app, monkeypatch):
    def trouble(pids):
        raise OSError("no")
    monkeypatch.setattr("syncyard.app.file_read", trouble)
    app._path(app.store.data, "a").write_bytes(b"x")
    loading(app)
    assert app.state()["state"] == "loading" and app.state()["progress"] is None


def test_an_older_setup_gets_the_included_pattern():
    basalt = shipped()["basalt"]
    line = "[server] loading model weights [==>                     ]   5.7/59.9 GiB  223 MB/s"
    assert share(basalt["progress"], [line]) == 5.7 / 59.9
    older = {k: v for k, v in basalt.items() if k != "progress"}
    assert progress_pattern("basalt", older) == basalt["progress"]
    assert progress_pattern("basalt", older | {"command": ["~/bin/basalt-inference", "{file}"]}) == basalt["progress"]
    assert progress_pattern("basalt", older | {"command": ["other", "{file}"]}) is None
    assert progress_pattern("mine", older) is None and progress_pattern("llama.cpp", shipped()["llama.cpp"]) is None
    assert progress_pattern("basalt", older | {"progress": "(a)(b)"}) == "(a)(b)"


# ---- Changing and deleting versions

def test_update_changes_a_version_in_place(app):
    app.save_version("a", "Second", "fake", {"context": 4096}, "")
    app.set_favorite("a", "First", True)
    app.update_version("a", "First", "fake", {"context": 8192, "delay": ""}, "--note 'two words'")
    assert app.store.data["models"]["a"]["versions"] == [
        {"name": "First", "runtime": "fake", "settings": {"context": 8192}, "extraArguments": ["--note", "two words"], "favorite": True},
        {"name": "Second", "runtime": "fake", "settings": {"context": 4096}, "extraArguments": []}]


def test_update_refuses(app):
    app.add_runtime("other", "x {file}", free_port(), "*.fake", "/h")
    before = app.store.path.read_text()
    for arguments, why in ((("a", "None", "fake", {}, ""), "no version"), (("x", "First", "fake", {}, ""), "no model"),
                           (("a", "First", "none", {}, ""), "no runtime"), (("a", "First", "other", {}, ""), "is for fake"),
                           (("a", "First", "fake", {"context": 1}, ""), "Context"), (("a", "First", "fake", {}, "'"), "quote")):
        with pytest.raises(Refused, match=why):
            app.update_version(*arguments)
    assert app.store.path.read_text() == before


def test_updating_the_running_version_leaves_the_server_alone(app):
    app.start("a", "First")
    since = settle(app)["since"]
    app.update_version("a", "First", "fake", {"context": 8192}, "")
    state = app.state()
    assert (state["state"], state["older"], state["canRestart"], state["since"]) == ("running", True, True, since)


def test_delete_version(app):
    app.save_version("a", "Second", "fake", {"context": 4096}, "")
    app.save_version("a", "Third", "fake", {"context": 8192}, "")
    app.delete_version("a", "Second")
    assert [v["name"] for v in app.store.data["models"]["a"]["versions"]] == ["First", "Third"]
    assert "current" not in app.store.data["models"]["a"]
    with pytest.raises(Refused, match="no version called Second"):
        app.delete_version("a", "Second")
    app.delete_version("a", "First")
    with pytest.raises(Refused, match="only version"):
        app.delete_version("a", "Third")


def test_a_version_in_use_is_not_deleted(app):
    app.save_version("a", "Slow", "fake", {"delay": 1}, "")
    app.start("a", "Slow")
    with pytest.raises(Refused, match="Unload it first"):
        app.delete_version("a", "Slow")
    settle(app)
    with pytest.raises(Refused, match="Unload it first"):
        app.delete_version("a", "Slow")
    app.delete_version("a", "First")  # another one of the same model can go
    app.save_version("a", "New", "fake", {}, "")
    app.stop()
    app.harness_put("a")
    app.delete_version("a", "Slow")
    assert app.store.data["models"]["a"]["current"] == "New"  # Pi is told about this one from now on


def test_an_edited_starting_version_counts_as_used(app, adopted_again):
    before, now = adopted_again
    app.update_version("c-2", "Starting settings", "fake", {"context": 4096}, "")
    with pytest.raises(Refused, match="already belongs to c-2, which has been used or set up already"):
        app.change_model_directory(str(before), str(now))
    app.update_version("c-2", "Starting settings", "fake", {"context": 2048}, "")  # as a scan made it
    app.update_version("c-2", "Starting settings", "fake", {"context": 2048}, "--note x")
    with pytest.raises(Refused, match="already belongs to c-2"):
        app.change_model_directory(str(before), str(now))


def test_the_running_version_is_known_after_a_rename(app):
    app.save_version("a", "Spare", "fake", {"context": 8192}, "")
    app.start("a", "First")
    settle(app)
    app.rename_version("a", "First", "Mine")
    app.update_version("a", "Mine", "fake", {"context": 4096}, "")
    for known in (app, again(app)):  # also after Syncyard restarts
        known.tick()
        state = known.state()
        assert (state["state"], state["version"], state["older"], state["canRestart"]) == ("running", "Mine", True, True)
        with pytest.raises(Refused, match="Unload it first"):
            known.delete_version("a", "Mine")
    app.save_version("a", "First", "fake", {}, "")  # the old name is free again, and means another one now
    assert app.state()["version"] == "Mine"


def test_a_copy_is_never_taken_for_the_version_that_runs(app):
    app.save_version("a", "Copy", "fake", {"context": 2048}, "")
    app.start("a", "Copy")
    settle(app)
    app.rename_version("a", "Copy", "Better")
    assert app.state()["version"] == "Better"
    with pytest.raises(Refused, match="Unload it first"):
        app.delete_version("a", "Better")
    app.delete_version("a", "First")


def test_renamed_and_changed_while_it_loads(app):
    app.save_version("a", "Slow", "fake", {"delay": 1}, "")
    app.start("a", "Slow")
    app.rename_version("a", "Slow", "Mine")
    app.update_version("a", "Mine", "fake", {"delay": 2}, "")
    state = app.state()
    assert (state["state"], state["older"], state["canRestart"]) == ("loading", True, False)  # a start is refused while one loads
    assert settle(app)["canRestart"] and app.store.data["models"]["a"]["current"] == "Mine"


def test_pi_is_never_told_what_the_running_server_does_not_have(app):
    app.harness_put("b")
    app.harness_put("a")
    app.start("a", "First")
    settle(app)
    app.update_version("a", "First", "fake", {"context": 8192}, "")
    with pytest.raises(Refused, match="Restart it first"):
        app.harness_put("a")
    edit(app, lambda d: d["models"]["b"]["versions"][0]["settings"].update(context=4096))
    app.harness_update_all()  # the others are brought up to date
    assert (pi(app)["a"].context, pi(app)["b"].context) == (2048, 4096)
    app.start("a", "First")
    settle(app)
    assert pi(app)["a"].context == 8192 and not model(app, "a")["harness"]["differences"]
    app.harness_put("a")


def test_a_model_is_not_added_to_pi_while_it_runs_on_older_settings(app):
    app.start("a", "First")
    settle(app)
    app.update_version("a", "First", "fake", {"context": 8192}, "")
    with pytest.raises(Refused, match="Restart it first"):
        app.harness_put("a")
    assert app.store.data["harnesses"]["pi"]["models"] == [] and "a" not in pi(app)
    app.stop()
    app.harness_put("a")
    assert pi(app)["a"].context == 8192
