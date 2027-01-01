import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FAKE_SERVER, free_port, wait

from syncyard.command import build
from syncyard.runner import (Runner, RunnerError, commands, file_read, gpu_memory, listeners, listening, processes, ram, ready, served_efforts,
                             served_name, share, vram)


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


def test_a_long_log_is_cut(runner, monkeypatch):
    long = "x" * 100_000 + "\n"
    monkeypatch.setattr("syncyard.runner.subprocess.run", lambda *_, **__: subprocess.CompletedProcess([], 0, long * 30 + "the end\n"))
    log = runner.log("some-run")
    assert len(log) == 20 and log[-1] == "the end" and log[0] == "x" * 1000


def test_a_long_name_is_cut(monkeypatch):
    monkeypatch.setattr("syncyard.runner._get", lambda *_: (200, json.dumps({"data": [{"id": "n" * 100_000}]}).encode()))
    assert served_name(1) == "n" * 500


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


def test_listeners_finds_a_server_by_its_program():
    port = free_port()
    server = subprocess.Popen([sys.executable, FAKE_SERVER, "--file", "f", "--name", "theirs", "--port", str(port)], stdout=subprocess.DEVNULL)
    try:
        wait(lambda: listening(port))
        assert ("fake_server.py", port) in listeners({"fake_server.py"})
        assert listeners({"no-such-program"}) == []
    finally:
        server.terminate()
        server.wait()
    assert ("fake_server.py", port) not in listeners({"fake_server.py"})


def test_listeners_skips_what_it_cannot_read(tmp_path):
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "tcp").write_text("header\nshort line\n")
    (proc / "123").mkdir()  # ended meanwhile: no comm, no cmdline, no fd
    (proc / "456" / "fd").mkdir(parents=True)
    (proc / "456" / "comm").write_text("fake_server.py\n")
    (proc / "456" / "fd" / "3").symlink_to("socket:[999]")
    (proc / "self").mkdir()
    assert listeners({"fake_server.py"}, proc) == []
    assert listeners({"fake_server.py"}, tmp_path / "none") == []


def fake_process(proc: Path, number: int, comm: str, words: list[str], *inodes: int) -> None:
    (proc / str(number) / "fd").mkdir(parents=True)
    (proc / str(number) / "comm").write_text(comm + "\n")
    (proc / str(number) / "cmdline").write_text("".join(word + "\0" for word in words))
    for inode in inodes:
        (proc / str(number) / "fd" / str(inode)).symlink_to(f"socket:[{inode}]")


def socket_row(port: int, inode: int, state: str = "0A", account: int | None = None) -> str:
    account = os.getuid() if account is None else account
    return f"   0: 0100007F:{port:04X} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000 {account:5} 0 {inode} 1 0 100 0 0 10 0\n"


def test_listeners_goes_by_comm_and_the_first_three_words(tmp_path):
    proc = tmp_path / "proc"
    fake_process(proc, 1, "python", ["/venv/bin/python", "-m", "serve.server", "--port", "8003"], 13)
    fake_process(proc, 2, "server", ["renamed"], 12)
    fake_process(proc, 3, "a-long-program-", ["/opt/a-long-program-name", "x"], 11)
    fake_process(proc, 4, "python", ["python", "-m", "other", "serve.server"], 14)  # only its fourth word
    fake_process(proc, 5, "", [""], 15)
    (proc / "net").mkdir()
    (proc / "net" / "tcp").write_text("header\nshort line\n" + "".join(socket_row(8000 + n, 10 + n) for n in (3, 2, 4, 5)))
    (proc / "net" / "tcp6").write_text("header\n" + socket_row(8001, 11))
    assert listeners({"serve.server", "server", "a-long-program-name"}, proc) == [
        ("a-long-program-name", 8001), ("server", 8002), ("serve.server", 8003)]


def test_listeners_counts_only_listening_sockets_of_this_account(tmp_path):
    proc = tmp_path / "proc"
    fake_process(proc, 1, "server", ["server"], 11, 12, 13)
    (proc / "1" / "fd" / "0").symlink_to("/dev/null")
    (proc / "net").mkdir()
    (proc / "net" / "tcp").write_text(socket_row(8001, 11) + socket_row(8002, 12, state="01") + socket_row(8003, 13, account=os.getuid() + 1))
    assert listeners({"server"}, proc) == [("server", 8001)]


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


def holding(proc: Path, number: int, anonymous: int, file: int, shared: int = 0, read: int = 0) -> None:
    (proc / str(number)).mkdir(parents=True)
    (proc / str(number) / "status").write_text(
        f"Name:\tx\nVmRSS:\t9 kB\nRssAnon:\t  {anonymous} kB\nRssFile:\t  {file} kB\nRssShmem:\t  {shared} kB\nThreads:\t1\n")
    (proc / str(number) / "io").write_text(f"rchar: {read}\nwchar: 5\nread_bytes: 7\n")


def test_the_processes_of_a_unit(runner, config, tmp_path):
    assert processes("") == []  # no unit runs: never the processes of the whole PC
    assert processes("/gone") == []
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "cgroup.procs").write_text("12\n34\n")
    assert processes("/x", tmp_path) == [12, 34]
    assert runner.status().group == ""
    runner.start(build(config, "a", "fake", {}, []), "a", "First", "fake")
    assert len(wait(lambda: processes(runner.status().group))) == 1


def test_ram_of_processes(tmp_path):
    holding(tmp_path, 1, 100, 20, 3)
    holding(tmp_path, 2, 1000, 0)
    assert ram([1, 2, 3], tmp_path) == 1123 * 1024  # the third has ended
    assert ram([], tmp_path) == 0


def test_how_much_of_a_file_was_read(tmp_path):
    holding(tmp_path, 1, 9000, 20, read=100)
    holding(tmp_path, 2, 9000, 10, read=200)
    assert file_read([1, 2, 3], tmp_path) == 30 * 1024
    holding(tmp_path, 4, 0, 0, read=10**9)
    assert file_read([1, 2, 4], tmp_path) == 10**9 + 300


def test_the_commands_of_processes(tmp_path):
    fake_process(tmp_path, 1, "x", ["/bin/x", "--empty", "", "--last"])
    assert commands([1, 2], tmp_path) == [["/bin/x", "--empty", "", "--last"]]


def test_vram_of_processes(monkeypatch, tmp_path):
    tool = tmp_path / "nvidia-smi"
    tool.write_text("#!/bin/sh\necho '11, 100'\necho '12, 7'\necho '11, 20'\n")  # once for each card
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert vram([11, 13]) == 120 * 2**20 and vram([13]) == 0 and vram([]) is None
    for answer in ("echo '11, [N/A]'", "echo 'No devices were found'", "exit 9"):
        tool.write_text(f"#!/bin/sh\n{answer}\n")
        assert vram([11]) is None
    monkeypatch.setenv("PATH", str(tmp_path / "none"))
    assert vram([11]) is None


def test_the_share_a_log_tells():
    pattern = r"loaded ([\d.]+)/([\d.]+) GiB"
    assert share(pattern, ["loaded 1/4 GiB", "x loaded 3.0/4.0 GiB y", "ready"]) == 0.75
    assert share(pattern, ["nothing"]) is None and share(pattern, []) is None
    assert share(pattern, ["loaded 1/0 GiB"]) is None and share(pattern, ["loaded 1..2/4 GiB"]) is None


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
