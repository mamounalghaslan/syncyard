import json
import shutil
from pathlib import Path

import pytest

from syncyard.pi import HarnessError, Pi, Wanted
from syncyard.scan import Thinking

SAMPLE = Path(__file__).with_name("pi-models.json")


@pytest.fixture
def pi(tmp_path) -> Pi:
    shutil.copy(SAMPLE, tmp_path / "models.json")
    return Pi(tmp_path / "models.json", tmp_path / "state")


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
    p = load(pi)["providers"]["syncyard-fake"]
    assert (p["name"], p["baseUrl"], p["api"], p["compat"]) == ("fake", "http://127.0.0.1:7777/v1", "openai-completions", {"x": 1})
    assert p["models"][0] == {"id": "new", "name": "New", "reasoning": True, "input": ["text", "image"],
                              "contextWindow": 200000, "maxTokens": 32768}


def test_a_new_provider_never_takes_a_name_pi_may_use_itself(pi):
    pi.put(W(name="new", runtime="llama.cpp", port=7777))
    assert "llama.cpp" not in load(pi)["providers"] and load(pi)["providers"]["syncyard-llama.cpp"]["name"] == "llama.cpp"


def test_taken_provider_name(pi):
    pi.put(W(name="new", port=7777))
    pi.put(W(name="newer", port=7778))
    d = load(pi)["providers"]
    assert d["syncyard-fake"]["models"][0]["id"] == "new" and d["syncyard-fake-2"]["models"][0]["id"] == "newer"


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
    pi = Pi(tmp_path / "no pi here" / "models.json", tmp_path / "state")
    assert pi.entries() == []
    with pytest.raises(HarnessError, match="Pi's model list wasn't found"):
        pi.put(W())
    assert not pi.file.exists()


def test_default_model(pi):
    settings = pi.file.with_name("settings.json")
    assert pi.default() == ("", "") and pi.lost_default() is None
    pi.see([9931])
    for text, default, lost in (
            ('{"defaultProvider": "local", "defaultModel": "one"} // mine', ("local", "one"), None),
            ('{"defaultProvider": "local", "defaultModel": "gone"}', ("local", "gone"), ("local", "gone")),
            ('{"defaultProvider": "cloud", "defaultModel": "gone"}', ("cloud", "gone"), None),
            ('{"defaultProvider": "builtin", "defaultModel": "one"}', ("builtin", "one"), None),
            ("{ nope", ("", ""), None), ("[]", ("", ""), None), ('{"defaultModel": 3}', ("", ""), None)):
        settings.write_text(text)
        assert (pi.default(), pi.lost_default()) == (default, lost)


def test_first_model_list(tmp_path):
    pi = Pi(tmp_path / "models.json", tmp_path / "state")
    pi.put(W())
    assert [e.name for e in pi.entries()] == ["one"]


def test_entry_in_the_second_provider_on_a_port_stays_there(tmp_path):
    file = tmp_path / "models.json"
    file.write_text(json.dumps({"providers": {
        "plain": {"baseUrl": "http://127.0.0.1:9931/v1", "models": []},
        "special": {"baseUrl": "http://localhost:9931/v1", "compat": {"k": 1}, "models": [{"id": "one", "contextWindow": 1}]}}}))
    Pi(file, tmp_path / "state").put(W())
    providers = json.loads(file.read_text())["providers"]
    assert providers["plain"]["models"] == [] and providers["special"]["models"][0]["contextWindow"] == 32768


def test_removed_then_added_keeps_its_settings(pi):
    d = load(pi)
    d["providers"]["local"]["models"][0] |= {"name": "Mine", "samplingParams": {"temperature": 0.3}, "compat": {"k": 1}}
    pi.file.write_text(json.dumps(d))
    before = load(pi)["providers"]["local"]["models"][0]
    pi.remove("one", "local")
    pi.put(W(context=4096, images=True, thinking=True, how=Thinking(True, ("low",))))
    after = load(pi)["providers"]["local"]["models"][-1]
    assert after == before | {"contextWindow": 4096, "input": ["text", "image"]}


def test_removed_settings_also_come_back_on_another_port(pi):
    old = load(pi)["providers"]["old"]["models"][0]
    pi.remove("three", "old")
    pi.put(W(name="three", context=16384))
    assert load(pi)["providers"]["local"]["models"][-1] == old


@pytest.mark.parametrize("text", ["{ nope", "[]", '{"one": 3}'])
def test_unreadable_memory_of_removed_models(pi, text):
    pi.removed.parent.mkdir()
    pi.removed.write_text(text)
    pi.put(W(name="new"))
    pi.remove("one", "local")
    pi.put(W())
    assert {"new", "one"} <= {m["id"] for m in load(pi)["providers"]["local"]["models"]}


def test_removing_nothing_is_not_remembered(pi):
    pi.remove("cloud-model", "cloud")
    pi.remove("nope", "local")
    assert not pi.removed.exists()


SWITCH = {"compat": {"thinkingFormat": "qwen-chat-template"}}
VALUES = {"enable_thinking": {"$var": "thinking.enabled"}, "preserve_thinking": True, "reasoning_effort": {"$var": "thinking.effort"}}


@pytest.mark.parametrize("how, levels, values", [
    (Thinking(True, ("xhigh", "high", "low", "off")), {"minimal": None, "low": "low", "medium": None, "high": "high", "xhigh": "xhigh"}, VALUES),
    (Thinking(True, ("xhigh", "medium", "low")), {"minimal": None, "low": "low", "medium": "medium", "high": None, "xhigh": "xhigh"}, VALUES),
    (Thinking(True, ()), {"minimal": None, "low": None, "medium": None, "high": "high"}, None),
    (Thinking(False, ("none", "low", "max")), {"off": "none", "minimal": None, "low": "low", "medium": None, "high": None, "max": "max"},
     {"reasoning_effort": {"$var": "thinking.effort"}}),
    (Thinking(False, ("low", "high")), {"off": None, "minimal": None, "low": "low", "medium": None, "high": "high"},
     {"reasoning_effort": {"$var": "thinking.effort"}}),
    (None, None, None),
])
def test_a_new_model_offers_only_levels_that_work(pi, how, levels, values):
    pi.put(W(name="new", port=7777, thinking=True, how=how, options=SWITCH))
    entry = load(pi)["providers"]["syncyard-fake"]["models"][0]
    assert entry.get("thinkingLevelMap") == levels
    assert entry.get("compat") == (values and {"thinkingFormat": "chat-template", "chatTemplateKwargs": values})


def test_levels_for_a_provider_that_names_them_itself(pi):
    pi.put(W(name="new", port=7777, thinking=True, how=Thinking(True, ("low", "high")), options={"compat": {"thinkingFormat": "openai"}}))
    entry = load(pi)["providers"]["syncyard-fake"]["models"][0]
    assert entry["thinkingLevelMap"]["low"] == "low" and "compat" not in entry
    assert entry["thinkingLevelMap"]["off"] == "none"  # or Pi sends nothing, and thinking stays on


def test_no_levels_for_a_model_without_thinking(pi):
    pi.put(W(name="new", port=7777, thinking=False, how=Thinking(True, ("low",)), options=SWITCH))
    assert "thinkingLevelMap" not in load(pi)["providers"]["syncyard-fake"]["models"][0]


def test_an_update_leaves_levels_alone(pi):
    before = load(pi)
    pi.put(W(context=4096, thinking=True, how=Thinking(True, ("low",))))
    assert changed(before, load(pi)) == ["providers.local.models.0.contextWindow"]


def test_a_model_that_comes_back_gets_levels_if_it_had_none(pi):
    old = load(pi)["providers"]["old"]["models"][0] | {"reasoning": True}
    d = load(pi)
    d["providers"]["old"]["models"] = [old]
    pi.file.write_text(json.dumps(d))
    pi.remove("three", "old")
    pi.put(W(name="three", context=16384, how=Thinking(True, ("low",))))
    levels = {"minimal": None, "low": "low", "medium": None, "high": None}
    assert load(pi)["providers"]["local"]["models"][-1] == old | {"thinkingLevelMap": levels}


def only(pi, **provider) -> None:
    pi.file.write_text(json.dumps({"providers": {"mine": {"baseUrl": "http://localhost:9931/v1", "compat": {"k": 1}} | provider}}))


def test_a_new_port_keeps_the_provider(pi):
    only(pi, models=[{"id": "one"}, {"id": "two"}])
    pi.see([9931])
    pi.put(W(port=9940), ports={"one": 9940, "two": 9940}, used=[9940])
    d = load(pi)["providers"]
    assert list(d) == ["mine"] and d["mine"]["baseUrl"] == "http://localhost:9940/v1" and [m["id"] for m in d["mine"]["models"]] == ["one", "two"]


@pytest.mark.parametrize("ports, used", [
    ({"one": 9940, "two": 9932}, [9940, 9932]), ({"one": 9940}, [9940]), ({"one": 9940, "two": 9940}, [9940, 9931])])
def test_a_shared_provider_is_not_moved(pi, ports, used):
    only(pi, models=[{"id": "one"}, {"id": "two"}])
    pi.see([9931])
    pi.put(W(port=9940), ports=ports, used=used)
    d = load(pi)["providers"]
    assert d["mine"]["baseUrl"].endswith(":9931/v1") and [m["id"] for m in d["syncyard-fake"]["models"]] == ["one"]


COMMENTS = """\ufeff{
  // my models
  "providers": {"local": {"baseUrl": "http://127.0.0.1:9931/v1", "models": [{"id": "one", "name": "a // b, ]", "contextWindow": 1},]}},
}"""


def test_a_file_with_comments_is_read_but_not_rewritten(pi):
    pi.file.write_text(COMMENTS, "utf-8")
    assert [e.name for e in pi.entries()] == ["one"]
    with pytest.raises(HarnessError, match="comments"):
        pi.put(W())
    pi.put(W(context=1))  # nothing to change
    assert pi.file.read_text("utf-8") == COMMENTS


def test_a_file_with_trailing_commas_is_rewritten(pi):
    pi.file.write_text(COMMENTS.replace("  // my models\n", ""), "utf-8")
    pi.put(W())
    assert load(pi)["providers"]["local"]["models"][0] == {"id": "one", "name": "a // b, ]", "contextWindow": 32768}


def test_values_syncyard_can_only_guess_are_left_alone(pi):
    before = load(pi)
    pi.put(W(context=999, images=True, guessed=("context", "images")))
    assert load(pi) == before
    pi.put(W(name="new", context=4096, guessed=("context", "images")))
    assert load(pi)["providers"]["local"]["models"][-1]["contextWindow"] == 4096


def test_levels_follow_a_model_to_another_runtime(pi):
    how = Thinking(True, ("low", "high"))
    pi.put(W(name="new", port=7001, runtime="x", thinking=True, how=how, options=SWITCH))
    pi.put(W(name="new", port=7002, runtime="y", thinking=True, how=how, options={"compat": {"thinkingFormat": "openai"}}))
    entry = load(pi)["providers"]["syncyard-y"]["models"][0]
    assert entry["thinkingLevelMap"]["off"] == "none" and "compat" not in entry
    pi.put(W(name="new", port=7001, runtime="x", thinking=True, how=how, options=SWITCH))
    assert load(pi)["providers"]["syncyard-x"]["models"][0]["compat"]["chatTemplateKwargs"] == VALUES


def test_levels_set_by_hand_move_along(pi):
    d = load(pi)
    d["providers"]["old"]["models"][0] |= {"thinkingLevelMap": {"low": "x"}, "compat": {"y": 1}}
    pi.file.write_text(json.dumps(d))
    pi.put(W(name="three", context=16384, thinking=True, how=Thinking(True, ("low",))))
    assert load(pi)["providers"]["local"]["models"][-1] == d["providers"]["old"]["models"][0]


def test_an_address_of_its_own(pi):
    d = load(pi)
    d["providers"]["local"]["models"][0]["baseUrl"] = "http://127.0.0.1:8081/v1"
    pi.file.write_text(json.dumps(d))
    assert pi.entries()[0].port == 8081
    pi.put(W())
    assert pi.entries()[0].port == 9931 and "baseUrl" not in load(pi)["providers"]["local"]["models"][0]


def test_a_leftover_copy_does_not_replace_what_is_remembered(pi):
    d = load(pi)
    d["providers"]["old"]["models"].append({"id": "one", "name": "leftover"})
    pi.file.write_text(json.dumps(d))
    tuned = d["providers"]["local"]["models"][0]
    pi.remove("one", "local")
    pi.remove("one", "old", leftover=True)
    pi.put(W())
    assert load(pi)["providers"]["local"]["models"][-1] == tuned
    assert "one" not in json.loads(pi.removed.read_text())  # it is in Pi again


def test_the_address_of_another_server_is_never_changed(pi):
    only(pi, models=[{"id": "one"}, {"id": "two"}])  # on a port no runtime ever had
    pi.put(W(port=9940), ports={"one": 9940, "two": 9940}, used=[9940])
    d = load(pi)["providers"]
    assert d["mine"]["baseUrl"].endswith(":9931/v1") and [m["id"] for m in d["mine"]["models"]] == ["two"]


def test_a_default_that_was_moved_is_lost(pi):
    pi.file.with_name("settings.json").write_text('{"defaultProvider": "old", "defaultModel": "three"}')
    pi.put(W(name="three", port=9940), used=[9940])
    assert pi.lost_default() == ("old", "three")


def test_a_default_that_was_removed_is_lost(pi):
    pi.file.with_name("settings.json").write_text('{"defaultProvider": "old", "defaultModel": "three"}')
    pi.remove("three", "old")
    assert pi.lost_default() == ("old", "three")


def test_a_default_that_pi_knows_itself_is_not_lost(pi):
    """Pi adds the models listed here to its own for that provider."""
    d = load(pi)
    d["providers"]["anthropic"] = {"baseUrl": "http://localhost:4000", "models": [{"id": "mine"}]}
    pi.file.write_text(json.dumps(d))
    pi.file.with_name("settings.json").write_text('{"defaultProvider": "anthropic", "defaultModel": "built-in"}')
    pi.put(W(), used=[9931])
    assert pi.lost_default() is None


@pytest.mark.parametrize("text", ["{ nope", "[]", '{"mine": "x"}'])
def test_unreadable_memory_of_providers(pi, text):
    pi.seen.parent.mkdir(exist_ok=True)
    pi.seen.write_text(text)
    assert len(pi.entries()) == 3
    pi.put(W(), used=[9931])
    assert json.loads(pi.seen.read_text())["local"] == 9931


def test_a_model_that_comes_back_forgets_its_old_address(pi):
    d = load(pi)
    d["providers"]["local"]["models"][0]["baseUrl"] = "http://127.0.0.1:9931/v1"
    d["providers"]["old"]["models"][0]["baseUrl"] = "https://example.com/v1"
    pi.file.write_text(json.dumps(d))
    pi.remove("one", "local")
    pi.remove("three", "old")
    pi.put(W(port=9940), W(name="three", port=9940))
    assert [m.get("baseUrl") for m in load(pi)["providers"]["syncyard-fake"]["models"]] == [None, "https://example.com/v1"]
