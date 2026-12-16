import json
import shutil
from pathlib import Path

import pytest

from syncyard.pi import HarnessError, Pi, Wanted

SAMPLE = Path(__file__).with_name("pi-models.json")


@pytest.fixture
def pi(tmp_path) -> Pi:
    shutil.copy(SAMPLE, tmp_path / "models.json")
    return Pi(tmp_path / "models.json", tmp_path / "backups")


def W(**changes) -> Wanted:
    return Wanted(**{"name": "one", "title": "Other", "runtime": "fake", "port": 9931, "context": 32768, "images": False,
                     "thinking": False, "options": {}} | changes)


def load(pi: Pi) -> dict:
    return json.loads(pi.file.read_text())


def changed(before, after, path="") -> list[str]:
    if type(before) is type(after) and isinstance(before, dict | list):
        keys = list(dict.fromkeys([*before, *after])) if isinstance(before, dict) else range(max(len(before), len(after)))
        has = (lambda node, k: k in node) if isinstance(before, dict) else (lambda node, k: k < len(node))
        return [p for k in keys for p in (changed(before[k], after[k], f"{path}.{k}" if path else str(k))
                                          if has(before, k) and has(after, k) else [f"{path}.{k}"])]
    return [] if before == after else [path]


def test_only_local_providers(pi):
    assert [(e.name, e.port, e.context, e.images, e.max_tokens) for e in pi.entries()] == [
        ("one", 9931, 32768, False, 8192), ("two", 9931, 65536, True, 0), ("three", 8080, 16384, False, 4096)]


def test_update_changes_two_fields_only(pi):
    before = load(pi)
    pi.put(W(context=4096, images=True))
    assert changed(before, load(pi)) == ["providers.local.models.0.contextWindow", "providers.local.models.0.input"]
    assert load(pi)["providers"]["local"]["models"][0]["input"] == ["text", "image"]


def test_update_that_changes_nothing_writes_nothing(pi):
    before = pi.file.stat().st_mtime_ns
    pi.put(W())
    pi.put(W(name="two", context=65536, images=True))
    assert pi.file.stat().st_mtime_ns == before and not pi.backups.exists()


def test_port_change_moves_the_whole_entry(pi):
    old = load(pi)["providers"]["old"]["models"][0]
    pi.put(W(name="three", context=16384))
    d = load(pi)
    assert d["providers"]["old"]["models"] == [] and d["providers"]["local"]["models"][-1] == old


def test_add_to_an_existing_provider(pi):
    before = load(pi)
    pi.put(W(name="new", title="New", context=8192))
    assert changed(before, load(pi)) == ["providers.local.models.2"]
    assert load(pi)["providers"]["local"]["models"][2] == {
        "id": "new", "name": "New", "reasoning": False, "input": ["text"], "contextWindow": 8192, "maxTokens": 2048}


def test_add_to_a_new_provider(pi):
    pi.put(W(name="new", title="New", port=7777, context=200000, images=True, thinking=True, options={"compat": {"x": 1}}))
    p = load(pi)["providers"]["fake"]
    assert (p["name"], p["baseUrl"], p["api"], p["compat"]) == ("fake", "http://127.0.0.1:7777/v1", "openai-completions", {"x": 1})
    assert p["models"][0] == {"id": "new", "name": "New", "reasoning": True, "input": ["text", "image"],
                              "contextWindow": 200000, "maxTokens": 32768}


def test_taken_provider_name(pi):
    pi.put(W(name="new", runtime="cloud", port=7777))
    d = load(pi)
    assert [m["id"] for m in d["providers"]["cloud"]["models"]] == ["cloud-model"] and d["providers"]["cloud-2"]["models"][0]["id"] == "new"


def test_remove(pi):
    before = load(pi)
    pi.remove("one", "local")
    after = load(pi)
    assert [m["id"] for m in after["providers"]["local"]["models"]] == ["two"]
    before["providers"]["local"]["models"].pop(0)
    assert after == before


def test_a_cloud_model_is_never_removed(pi):
    before = pi.file.read_text()
    pi.remove("cloud-model", "cloud")
    assert pi.file.read_text() == before


@pytest.mark.parametrize("indent", [2, 4, "\t"])
def test_format_is_kept(pi, indent):
    original = json.dumps(load(pi), indent=indent, ensure_ascii=False) + "\n"
    pi.file.write_text(original)
    pi.put(W(context=4096))
    assert pi.file.read_text() != original
    pi.put(W(context=32768))
    assert pi.file.read_text() == original


def test_backup_before_write(pi):
    before = pi.file.read_text()
    pi.put(W(context=4096))
    assert [b.read_text() for b in pi.backups.iterdir()] == [before]


@pytest.mark.parametrize("text", ["{ nope", "[]", '{"providers": []}', '{"providers": {"x": {"baseUrl": "http://127.0.0.1:1/v1", "models": 3}}}'])
def test_broken_file_is_left_alone(pi, text):
    pi.file.write_text(text)
    for act in (lambda: pi.put(W()), lambda: pi.remove("one", "local"), pi.entries):
        with pytest.raises(HarnessError):
            act()
    assert pi.file.read_text() == text


def test_missing_file(tmp_path):
    pi = Pi(tmp_path / "no pi here" / "models.json", tmp_path / "b")
    assert pi.entries() == []
    with pytest.raises(HarnessError, match="Pi's model list wasn't found"):
        pi.put(W())
    assert not pi.file.exists()


def test_default_model(pi):
    assert pi.default_model() is None
    settings = pi.file.with_name("settings.json")
    settings.write_text('{"defaultModel": "one"}')
    assert pi.default_model() == "one"
    settings.write_text("{ nope")
    assert pi.default_model() is None


def test_first_model_list(tmp_path):
    pi = Pi(tmp_path / "models.json", tmp_path / "b")
    pi.put(W())
    assert [e.name for e in pi.entries()] == ["one"]


def test_entry_in_the_second_provider_on_a_port_stays_there(tmp_path):
    file = tmp_path / "models.json"
    file.write_text(json.dumps({"providers": {
        "plain": {"baseUrl": "http://127.0.0.1:9931/v1", "models": []},
        "special": {"baseUrl": "http://localhost:9931/v1", "compat": {"k": 1}, "models": [{"id": "one", "contextWindow": 1}]}}}))
    Pi(file, tmp_path / "b").put(W())
    providers = json.loads(file.read_text())["providers"]
    assert providers["plain"]["models"] == [] and providers["special"]["models"][0]["contextWindow"] == 32768
