import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FAKE_SERVER, free_port, wait

from syncyard.command import build
from syncyard.runner import Runner, RunnerError, gpu_memory, listening, ready, served_efforts, served_name


@pytest.fixture
def runner():
    r = Runner(f"syncyard-test-{os.getpid()}.service")
    yield r
    r.stop()


def test_start_ready_stop(runner, config):
    assert runner.status().state == "off"
    c = build(config, "a", "fake", {"delay": 1}, [])
    runner.start(c, "a", "First", "fake")
    u = runner.status()
    assert (u.state, u.model, u.version, u.runtime, u.port, u.digest) == ("on", "a", "First", "fake", c.port, c.digest)
    assert u.invocation and u.since > 0
    assert not ready(c.port, c.ready)
    wait(lambda: ready(c.port, c.ready))
    assert served_name(c.port) == "a"
    runner.stop()
    assert runner.status().state == "off" and not listening(c.port)


def test_environment_is_passed(runner, config):
    config["runtimes"]["fake"] |= {"command": [sys.executable, "-c", "import os; print(os.environ['NOTE'])", "{file}"],
                                   "environment": {"NOTE": 'a "b" $c %h'}}
    invocation = runner.start(build(config, "a", "fake", {}, []), "a", "First", "fake")
    wait(lambda: 'a "b" $c %h' in runner.log(invocation))


def test_odd_characters_pass_through(runner, config):
    name = 'Größe "x" $HOME 100% %h'
    file = Path(config["modelDirectories"][0], name + ".fake")
    file.touch()
    config["models"]["a"]["file"] = str(file)
    runner.start(build(config, "a", "fake", {}, []), "a", name, "fake")
    assert runner.status().version == name
    wait(lambda: f"file: {file}" in runner.log(runner.status().invocation))


def test_crash_is_kept_then_cleared(runner, config):
    runner.start(build(config, "a", "fake", {"fail": 3}, []), "a", "First", "fake")
    wait(lambda: runner.status().state == "failed")
    u = runner.status()
    assert u.model == "a" and "boom" in runner.log(u.invocation)
    runner.start(build(config, "a", "fake", {}, []), "a", "First", "fake")
    assert runner.status().state == "on"


def test_log_survives_a_clean_exit(runner, config):
    invocation = runner.start(build(config, "a", "fake", {"fail": 0}, []), "a", "First", "fake")
    wait(lambda: runner.status().state == "off")
    wait(lambda: "boom" in runner.log(invocation))


def test_one_at_a_time(runner, config):
    c = build(config, "a", "fake", {}, [])
    runner.start(c, "a", "First", "fake")
    with pytest.raises(RunnerError, match="already running"):
        runner.start(c, "a", "First", "fake")


def test_missing_program_is_named(runner, config):
    config["runtimes"]["fake"]["command"][0] = "no-such-program"
    with pytest.raises(RunnerError, match="no-such-program wasn't found"):
        runner.start(build(config, "a", "fake", {}, []), "a", "First", "fake")


def test_stop_when_nothing_runs(runner):
    runner.stop()


def test_dead_port():
    port = free_port()
    assert not ready(port, "/health") and not listening(port) and served_name(port) is None


def test_server_of_someone_else():
    port = free_port()
    process = subprocess.Popen([sys.executable, FAKE_SERVER, "--file", "x", "--name", "theirs", "--port", str(port)], stdout=subprocess.DEVNULL)
    try:
        wait(lambda: listening(port))
        assert served_name(port) == "theirs"
    finally:
        process.kill()
        process.wait()


def test_gpu_memory(monkeypatch, tmp_path):
    tool = tmp_path / "nvidia-smi"
    tool.write_text("#!/bin/sh\necho '100, 2000'\necho '1, 50'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert gpu_memory() == (101, 2050)
    tool.write_text("#!/bin/sh\necho 'No devices were found'\n")
    assert gpu_memory() is None
    monkeypatch.setenv("PATH", str(tmp_path / "none"))
    assert gpu_memory() is None


@pytest.mark.parametrize("told, efforts", [
    ('["max", "high", "low", "none"]', ("max", "high", "low", "none")), ('["none"]', ("none",)), ("[]", None), ("3", None),
    ('["loud", 4, "low"]', ("low",)), (None, None)])
def test_efforts_the_server_names(runner, config, told, efforts):
    c = build(config, "a", "fake", {}, ["--efforts", told] if told else [])
    runner.start(c, "a", "First", "fake")
    wait(lambda: ready(c.port, c.ready))
    assert served_efforts(c.port, "a") == efforts and served_efforts(c.port, "other") is None


def test_efforts_without_a_server(config):
    assert served_efforts(config["runtimes"]["fake"]["port"], "a") is None
