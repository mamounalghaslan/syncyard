import json

from syncyard.memory import Memory

GB = 10**9


def figures(memory, model="a"):
    return memory.models[model]["ram"], memory.models[model]["vram"]


def test_the_largest_of_a_run_is_kept(tmp_path):
    memory = Memory(tmp_path / "memory.json")
    memory.note("a", "First", "fake", "run 1", 10 * GB, 2 * GB)
    first = memory.models
    memory.note("a", "First", "fake", "run 1", 9 * GB, 1 * GB)
    assert figures(memory) == (10 * GB, 2 * GB) and memory.models is first
    memory.note("a", "First", "fake", "run 1", 9 * GB, 3 * GB)
    assert figures(memory) == (10 * GB, 3 * GB) and memory.models is not first
    memory.note("a", "Second", "fake", "run 2", 1 * GB, 1 * GB)  # another load starts again
    assert figures(memory) == (1 * GB, 1 * GB) and memory.models["a"]["version"] == "Second"


def test_a_little_growth_waits_for_the_last_look(tmp_path):
    memory = Memory(tmp_path / "memory.json")
    memory.note("a", "First", "fake", "run 1", 1000, 1000)
    first = memory.models
    memory.note("a", "First", "fake", "run 1", 1005, 1000)
    assert memory.models is first
    memory.note("a", "First", "fake", "run 1", 1005, 1000, last=True)
    assert figures(memory) == (1005, 1000)


def test_vram_that_cannot_be_told(tmp_path):
    memory = Memory(tmp_path / "memory.json")
    memory.note("a", "First", "fake", "run 1", GB, None)
    assert figures(memory) == (GB, None)
    memory.note("a", "First", "fake", "run 1", GB, GB)
    memory.note("a", "First", "fake", "run 1", 2 * GB, None)
    assert figures(memory) == (2 * GB, GB)


def test_it_is_still_known_after_a_restart(tmp_path):
    memory = Memory(tmp_path / "memory.json")
    memory.note("a", "First", "fake", "run 1", GB, GB)
    memory.renamed("a", "First", "Mine")
    memory.renamed("a", "Other", "Nothing")
    memory.renamed("b", "First", "Nothing")
    again = Memory(tmp_path / "memory.json")
    assert again.models == memory.models and again.models["a"]["version"] == "Mine"


def test_a_file_that_makes_no_sense_counts_as_empty(tmp_path):
    file = tmp_path / "memory.json"
    good = {"ram": 1, "vram": None, "version": "v", "runtime": "r", "run": "x", "measured": 1.5}
    for text in ("{ nope", "[]", "3", json.dumps({"a": 3}), json.dumps({"a": good | {"ram": "1"}}), json.dumps({"a": good | {"vram": True}}),
                 json.dumps({"a": good | {"version": None}}), "\ud800".encode("utf-8", "surrogatepass")):
        file.write_bytes(text) if isinstance(text, bytes) else file.write_text(text)
        assert Memory(file).models == {}
    file.write_text(json.dumps({"a": 3, "b": good}))
    assert Memory(file).models == {"b": good}


def test_a_folder_that_cannot_be_written(tmp_path):
    (tmp_path / "state").touch()  # a file where the folder should be
    memory = Memory(tmp_path / "state" / "memory.json")
    memory.note("a", "First", "fake", "run 1", GB, GB)
    assert figures(memory) == (GB, GB)
