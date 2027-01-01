import copy
import json

import pytest
from conftest import put

from syncyard.config import Broken, Store, check, default, upgrade
from syncyard.files import backup, write_atomic


def test_symlink_survives(tmp_path):
    real, link = tmp_path / "real.json", tmp_path / "link.json"
    real.write_text("1")
    real.chmod(0o640)
    link.symlink_to(real)
    write_atomic(link, "2")
    assert link.is_symlink() and real.read_text() == "2" and real.stat().st_mode & 0o777 == 0o640
    assert sorted(p.name for p in tmp_path.iterdir()) == ["link.json", "real.json"]


def test_only_20_backups(tmp_path):
    f = tmp_path / "f"
    for n in range(25):
        f.write_text(str(n))
        backup(f, tmp_path / "b")
    kept = sorted((tmp_path / "b").iterdir())
    assert len(kept) == 20 and kept[-1].read_text() == "24" and kept[0].read_text() == "5"


def test_backups_of_two_files_dont_crowd_each_other(tmp_path):
    (tmp_path / "one.json").write_text("1")
    (tmp_path / "two.json").write_text("2")
    backup(tmp_path / "one.json", tmp_path / "b")
    for _ in range(25):
        backup(tmp_path / "two.json", tmp_path / "b")
    assert len(list((tmp_path / "b").glob("one.json*"))) == 1


def test_first_run_creates_a_private_valid_file(tmp_path):
    s = Store(tmp_path / "c/syncyard.json", tmp_path / "s")
    assert check(s.data) == [] and s.error is None
    assert (tmp_path / "c/syncyard.json").stat().st_mode & 0o777 == 0o600


def test_outside_edit_is_picked_up(store):
    assert not store.refresh()
    d = json.loads(store.path.read_text())
    d["models"]["a"]["title"] = "Edited"
    put(store.path, json.dumps(d))
    assert store.refresh() and store.data["models"]["a"]["title"] == "Edited"


def test_broken_edit_keeps_last_good(store):
    good = store.data
    put(store.path, "{ nope")
    assert store.refresh() and store.data == good and "line 1" in store.error
    with pytest.raises(Broken):
        with store.edit():
            pass
    assert store.path.read_text() == "{ nope"


def test_deleted_file_keeps_last_good(store):
    good = store.data
    store.path.unlink()
    assert store.refresh() and store.data == good and store.error
    store.restore()
    assert store.error is None and json.loads(store.path.read_text()) == good


def test_last_good_survives_a_restart(store):
    good = store.data
    put(store.path, "{ nope")
    again = Store(store.path, store.state)
    assert again.data == good and again.error
    again.restore()
    assert again.error is None and json.loads(store.path.read_text()) == good


def test_edit_keeps_outside_changes_and_unknown_fields(store):
    d = json.loads(store.path.read_text())
    d["note"] = "mine"
    put(store.path, json.dumps(d))
    with store.edit() as data:
        data["models"]["a"]["title"] = "New"
    saved = json.loads(store.path.read_text())
    assert saved["note"] == "mine" and saved["models"]["a"]["title"] == "New" and store.data == saved


def test_invalid_edit_is_not_written(store):
    before = store.path.read_text()
    with pytest.raises(ValueError):
        with store.edit() as data:
            data["models"]["a"]["versions"] = []
    assert store.path.read_text() == before and store.data["models"]["a"]["versions"]


def test_edit_that_changes_nothing_writes_nothing(store):
    before = store.path.stat().st_mtime_ns
    with store.edit():
        pass
    assert store.path.stat().st_mtime_ns == before


def test_valid_config_has_no_problems(config):
    assert check(config) == []


@pytest.mark.parametrize("change,where", [
    (lambda d: d["runtimes"]["fake"].update(port=9930), "runtimes.fake.port"),
    (lambda d: d["runtimes"].update(two=dict(d["runtimes"]["fake"])), "runtimes.two.port"),
    (lambda d: d["runtimes"]["fake"].update(command="a b"), "runtimes.fake.command"),
    (lambda d: d["runtimes"]["fake"].update(command=["a"]), "runtimes.fake.command"),
    (lambda d: d["runtimes"]["fake"].update(programs="a"), "runtimes.fake.programs"),
    (lambda d: d["runtimes"]["fake"].update(programs=["a", 1]), "runtimes.fake.programs"),
    (lambda d: d["runtimes"]["fake"].update(opens=[]), "runtimes.fake.opens"),
    (lambda d: d["runtimes"]["fake"].update(ready="health"), "runtimes.fake.ready"),
    (lambda d: d["runtimes"]["fake"].update(progress=1), "runtimes.fake.progress"),
    (lambda d: d["runtimes"]["fake"].update(progress="(a"), "runtimes.fake.progress"),
    (lambda d: d["runtimes"]["fake"].update(progress="(a) of b"), "runtimes.fake.progress"),
    (lambda d: d["runtimes"]["fake"]["settings"]["context"].pop("arguments"), "runtimes.fake.settings.context.arguments"),
    (lambda d: d["runtimes"]["fake"]["settings"]["context"].update(default="x"), "runtimes.fake.settings.context.default"),
    (lambda d: d["models"]["a"]["versions"].append({"name": "first", "runtime": "fake", "settings": {}}), "models.a.versions[1].name"),
    (lambda d: d["models"]["a"]["versions"][0].update(runtime="gone"), "models.a.versions[0].runtime"),
    (lambda d: d["models"]["a"]["versions"][0]["settings"].update(context="x"), "models.a.versions[0].settings.context"),
    (lambda d: d["models"]["a"]["versions"][0].update(extraArguments="--x"), "models.a.versions[0].extraArguments"),
    (lambda d: d["models"]["a"].update(current="gone"), "models.a.current"),
    (lambda d: d["models"]["a"].update(versions=[]), "models.a.versions"),
    (lambda d: d["harnesses"]["pi"]["models"].append("gone"), "harnesses.pi.models[0]"),
    (lambda d: d["models"].update({"a b/c": d["models"]["a"]}), "models.a b/c"),
    (lambda d: d.update(schemaVersion=1), "schemaVersion"),
    (lambda d: d.update(modelDirectories="/m"), "modelDirectories"),
    (lambda d: d.update(modelDirectories=["/m", "m"]), "modelDirectories"),
    (lambda d: d.update(modelDirectories=["/m", "/m"]), "modelDirectories"),
    (lambda d: d["models"]["a"].update(file="a.fake"), "models.a.file"),
    (lambda d: d["models"]["a"].update(companions={"mmproj": "eye.gguf"}), "models.a.companions.mmproj"),
])
def test_check_names_the_place(config, change, where):
    change(config)
    assert any(p.startswith(where + ":") for p in check(config)), check(config)


JUNK = [None, 1, "x", [], {}, [1], {"x": 1}, True]


def test_check_never_crashes(config):
    def places(node, path=()):
        yield path
        for key in node if isinstance(node, dict) else range(len(node)) if isinstance(node, list) else ():
            yield from places(node[key], (*path, key))

    for path in list(places(config))[1:]:
        for junk in JUNK:
            copy = json.loads(json.dumps(config))
            node = copy
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = junk
            assert all(isinstance(p, str) for p in check(copy))
    assert all(check(junk) for junk in JUNK)


def schema_keys(node) -> set:
    if isinstance(node, dict):
        return set(node.get("properties", {})) | {k for v in node.values() for k in schema_keys(v)}
    return {k for v in node for k in schema_keys(v)} if isinstance(node, list) else set()


def test_a_new_setup_has_no_mistakes():
    assert check(default()) == []


def test_schema_covers_every_field():
    from importlib import resources
    schema = json.loads(resources.files("syncyard").joinpath("syncyard.schema.json").read_text())
    known, d = schema_keys(schema), default()
    used = set(d) | set(d["harnesses"]["pi"]) | {"title", "file", "companions", "mmproj", "thinking", "current", "hidden",
                                                 "versions", "name", "runtime", "settings", "extraArguments"}
    for runtime in d["runtimes"].values():
        used |= set(runtime) | {k for s in runtime["settings"].values() for k in s}
    assert used <= known, used - known

    def undescribed(node, path=""):
        for name, child in node.get("properties", {}).items():
            if "description" not in child:
                yield path + name
            yield from undescribed(child, path + name + ".")
        for key in ("additionalProperties", "items"):
            if isinstance(node.get(key), dict):
                yield from undescribed(node[key], path + "*.")
    assert list(undescribed(schema)) == []


def test_group_is_checked(config):
    config["runtimes"]["fake"]["settings"]["context"]["group"] = "sampling"
    assert check(config) == ["runtimes.fake.settings.context.group: Must be loading or answers"]


def test_context_has_to_be_a_number(config):
    config["runtimes"]["fake"]["settings"]["context"] = {"type": "text", "arguments": []}
    assert check(config)[0] == "runtimes.fake.settings.context.type: Must be number, because harnesses need the context"


def test_text_that_cannot_be_written_costs_no_backup(store):
    with pytest.raises(ValueError), store.edit() as data:
        data["models"]["a"]["title"] = "caf\udce9"
    assert not (store.state / "backups").exists()
    put(store.path, json.dumps(store.data | {"modelDirectories": ["/caf\udce9"]}))
    store.refresh()
    assert "can't be saved" in store.error


@pytest.mark.parametrize("paths, good", [
    ([], True), (["/m"], True), (["~/m"], True), (["/m", "~/m", "/m/sub"], True), ([""], False), (["m"], False), (["./m"], False),
    (["~nosuchuser/m"], False), (["/m\0"], False), ([3], False), (["/m", "/m/"], False)])
def test_model_directories_are_full_paths(config, paths, good):
    assert (check(config | {"modelDirectories": paths}) == []) is good


def test_a_companion_may_be_empty(config):
    config["models"]["a"]["companions"] = {"mmproj": ""}
    assert check(config) == []


@pytest.mark.parametrize("text", ["1" + "0" * 400, "Infinity", "NaN"])
def test_numbers_beyond_reason(config, text):
    setting = config["runtimes"]["fake"]["settings"]["context"]
    for change in (lambda v: setting.update(max=v), lambda v: config["models"]["a"]["versions"][0]["settings"].update(context=v)):
        before = json.dumps(config)
        change(json.loads(text))
        assert check(config)
        setting.clear(), setting.update(json.loads(before)["runtimes"]["fake"]["settings"]["context"])


def test_restoring_needs_a_good_file(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{ nope")
    store = Store(path, tmp_path / "state")
    assert store.error and not store.restorable
    with pytest.raises(Broken):
        store.restore()
    assert path.read_text() == "{ nope"
    put(path, json.dumps(default()))
    store.refresh()
    put(path, "{ again")
    store.refresh()
    assert store.restorable
    store.restore()
    assert json.loads(path.read_text()) == default()
    assert Store(path, tmp_path / "state").restorable


OLD = {"$schema": "s", "schemaVersion": 1, "modelDirectory": "~/models/", "runtimes": {}, "harnesses": {},
       "models": {"a": {"file": "x/a.gguf", "companions": {"mmproj": "x/eye.gguf"}, "versions": []},
                  "b": {"file": "b.gguf", "companions": {"mmproj": ""}, "versions": []}}}


def test_upgrade_makes_full_paths():
    data = copy.deepcopy(OLD)
    assert upgrade(data) is True
    assert data["schemaVersion"] == 2 and "modelDirectory" not in data and data["modelDirectories"] == ["~/models"]
    assert list(data).index("modelDirectories") == 2  # where modelDirectory was
    assert data["models"]["a"] == {"file": "~/models/x/a.gguf", "companions": {"mmproj": "~/models/x/eye.gguf"}, "versions": []}
    assert data["models"]["b"]["companions"] == {"mmproj": ""}
    assert upgrade(data) is False


def test_upgrade_without_a_directory():
    data = copy.deepcopy(OLD) | {"modelDirectory": "", "models": {}}
    assert upgrade(data) and data["modelDirectories"] == []


@pytest.mark.parametrize("data", [[], "x", {}, {"schemaVersion": True}, {"schemaVersion": 2, "modelDirectory": "/m"},
                                  {"schemaVersion": 1}, {"schemaVersion": 1, "modelDirectory": 3, "models": [1]},
                                  {"schemaVersion": 1, "modelDirectory": "/m", "models": {"a": 1, "b": {"file": 2, "companions": 3}}}])
def test_upgrade_never_crashes(data):
    before = copy.deepcopy(data)
    changed = upgrade(data)
    assert changed == (isinstance(before, dict) and before.get("schemaVersion") == 1 and before.get("schemaVersion") is not True)


def as_version_1(config: dict) -> dict:
    folder = config["modelDirectories"][0]
    data = {k: v for k, v in copy.deepcopy(config).items() if k != "modelDirectories"} | {"schemaVersion": 1, "modelDirectory": folder}
    for model in data["models"].values():
        model["file"] = model["file"].removeprefix(folder + "/")
    return data


def test_an_old_file_is_upgraded_once_and_backed_up(config, tmp_path):
    path = tmp_path / "config" / "syncyard.json"
    path.parent.mkdir()
    before = json.dumps(as_version_1(config))
    path.write_text(before)
    store = Store(path, tmp_path / "state")
    assert store.error is None and store.data == config and json.loads(path.read_text()) == config
    backups = list((tmp_path / "state" / "backups").iterdir())
    assert [b.read_text() for b in backups] == [before]
    Store(path, tmp_path / "state")
    assert len(list((tmp_path / "state" / "backups").iterdir())) == 1


def test_an_old_file_with_a_mistake_is_left_alone(config, tmp_path):
    path = tmp_path / "config" / "syncyard.json"
    path.parent.mkdir()
    before = json.dumps(as_version_1(config) | {"runtimes": 3})
    path.write_text(before)
    store = Store(path, tmp_path / "state")
    assert "runtimes" in store.error and path.read_text() == before


def test_an_old_file_that_cannot_be_written_still_works(config, tmp_path):
    path = tmp_path / "config" / "syncyard.json"
    path.parent.mkdir()
    before = json.dumps(as_version_1(config))
    path.write_text(before)
    path.parent.chmod(0o500)
    try:
        store = Store(path, tmp_path / "state")
    finally:
        path.parent.chmod(0o700)
    assert store.error is None and store.data == config and path.read_text() == before


def test_an_old_last_good_copy_still_counts(config, tmp_path):
    path = tmp_path / "config" / "syncyard.json"
    path.parent.mkdir()
    path.write_text("{ nope")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "last-good.json").write_text(json.dumps(as_version_1(config)))
    store = Store(path, tmp_path / "state")
    assert "line 1" in store.error
    assert store.restorable and store.data == config
    store.restore()
    assert json.loads(path.read_text()) == config


def test_favorite_is_true_or_false(config):
    config["models"]["a"]["favorite"] = config["models"]["a"]["versions"][0]["favorite"] = True
    assert check(config) == []
    config["models"]["a"]["favorite"] = config["models"]["a"]["versions"][0]["favorite"] = "yes"
    assert check(config) == ["models.a.favorite: Must be true or false", "models.a.versions[0].favorite: Must be true or false"]


def test_type_is_one_of_the_eight(config):
    config["models"]["a"]["type"] = "asr"
    assert check(config) == []
    for wrong in ("speech", "ASR", "", 3, None, ["asr"]):
        config["models"]["a"]["type"] = wrong
        assert check(config) == ["models.a.type: Must be one of: llm, vlm, asr, clip, ocr, tts, embedding, image"]
