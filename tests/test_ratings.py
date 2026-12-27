import http.server
import json
import threading

import pytest
from conftest import wait
from fake_hub import FakeHub

from syncyard.ratings import Ratings, Source, Unreachable, find, likes, searches, source

REV = "a" * 40


def downloaded(folder, file, revision=REV):
    """A file with the note a download leaves, returned as its path."""
    note = folder / ".cache/huggingface/download" / (file + ".metadata")
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(f"{revision}\n{'b' * 64}\n1.5\n")
    (folder / file).parent.mkdir(parents=True, exist_ok=True)
    (folder / file).touch()
    return folder / file


def page(likes=7, files=(), revisions=()):
    return {"likes": likes, "files": list(files), "revisions": list(revisions)}


# ---- Where a file came from

def test_source(tmp_path):
    folder = tmp_path / "birds" / "wren"
    assert source(downloaded(folder, "Q4/Wren-1B-Q4.gguf"), tmp_path) == Source(REV, "Q4/Wren-1B-Q4.gguf", "wren")


@pytest.mark.parametrize("text", ["", "main\n", "A" * 40, "a" * 41, "../" * 20, "\xff"])
def test_a_note_that_says_nothing_useful(tmp_path, text):
    file = downloaded(tmp_path, "x.gguf")
    (tmp_path / ".cache/huggingface/download/x.gguf.metadata").write_text(text, "latin-1")
    assert source(file, tmp_path) is None


def test_no_note_or_one_above_the_model_folder(tmp_path):
    file = downloaded(tmp_path, "models/x.gguf")
    assert source(file, tmp_path / "models") is None
    assert source(file, tmp_path) == Source(REV, "models/x.gguf", tmp_path.name)
    assert source(tmp_path / "models" / "y.gguf", tmp_path) is None


@pytest.mark.parametrize("file,expected", [
    ("Wren-1.5B-UD-Q4_K_M.gguf", ["Wren-1.5B-UD-Q4_K_M", "Wren-1.5B-UD", "Wren-1.5B", "Wren-1", "wren"]),
    ("Q4/Wren-1B-Tiny.Q4-00001-of-00002.gguf", ["Wren-1B-Tiny.Q4", "Wren-1B-Tiny", "Wren-1B", "wren"]),
    ("Wren.gguf", ["Wren", "wren"]),
    ("model.gguf", ["wren"]), ("config.json", ["wren"])])
def test_searches(file, expected):
    assert searches(Source(REV, file, "wren")) == expected


# ---- Its page

def test_find_needs_the_file_and_the_revision():
    here = Source(REV, "Wren-1B-Q4.gguf", "wren")
    with FakeHub() as hub:
        hub.pages = {"big/Wren-1B": page(900, ["model.safetensors"], ["c" * 40]),
                     "copy/Wren-1B-GGUF": page(500, ["Wren-1B-Q4.gguf"], ["d" * 40]),
                     "right/Wren-1B-GGUF": page(7, ["Wren-1B-Q4.gguf"], ["e" * 40, REV])}
        assert find(here, hub.url) == ("right/Wren-1B-GGUF", 7)
        assert not any("big/Wren-1B/revision" in path for path in hub.asked)  # it doesn't have the file
        del hub.pages["right/Wren-1B-GGUF"]
        assert find(here, hub.url) is None


def test_the_newest_revision_needs_no_second_question():
    with FakeHub() as hub:
        hub.pages = {"right/Wren-1B": page(7, ["Wren-1B.gguf"], [REV])}
        assert find(Source(REV, "Wren-1B.gguf", "wren"), hub.url) == ("right/Wren-1B", 7)
        assert hub.asked == ["/api/models"]


def test_a_page_named_after_the_folder():
    with FakeHub() as hub:
        hub.pages = {"right/Wren-Large": page(7, ["Q4/model.gguf"], [REV])}
        assert find(Source(REV, "Q4/model.gguf", "wren-large"), hub.url) == ("right/Wren-Large", 7)


def test_many_copies_are_not_all_asked():
    with FakeHub() as hub:
        hub.pages = {f"copy{i}/Wren": page(1, ["Wren.gguf"], ["c" * 40]) for i in range(60)}
        assert find(Source(REV, "Wren.gguf", "wren"), hub.url) is None
        assert sum("/revision/" in path for path in hub.asked) == 30


@pytest.mark.parametrize("name", ["../../x", "a/..", "a/b/c", "wren", "a/b?c", "é/wren", "", 3, None])
def test_names_that_are_no_page(name):
    with FakeHub() as hub:
        hub.says = [3, {"id": name, "likes": 1, "sha": REV, "siblings": [{"rfilename": "Wren.gguf"}]}]
        assert find(Source(REV, "Wren.gguf", "wren"), hub.url) is None
        assert set(hub.asked) == {"/api/models"}


# ---- Its likes, and trouble

def test_likes():
    with FakeHub() as hub:
        hub.pages = {"right/Wren": page(7)}
        assert (likes("right/Wren", hub.url), likes("right/Gone", hub.url)) == (7, None)


@pytest.mark.parametrize("status,words", [(429, "too many"), (500, "Hugging Face"), (302, "Hugging Face")])
def test_trouble_is_not_the_same_as_not_found(status, words):
    with FakeHub() as hub:
        hub.status = status
        for ask in (lambda: likes("right/Wren", hub.url), lambda: find(Source(REV, "Wren.gguf", "wren"), hub.url)):
            with pytest.raises(Unreachable, match=words):
                ask()


def test_nobody_answers():
    with pytest.raises(Unreachable, match="can't be reached"):
        likes("right/Wren", "http://127.0.0.1:9")


@pytest.mark.parametrize("says", [b"nope", b"\xff", 3, [], {}, {"likes": -1}, {"likes": "7"}, {"likes": True}, {"likes": None}])
def test_odd_answers_about_a_page(says):
    with FakeHub() as hub:
        hub.says = says
        with pytest.raises(Unreachable):
            likes("right/Wren", hub.url)


@pytest.mark.parametrize("says", [b"nope", 3, {}, [{"id": "right/Wren", "likes": -1, "sha": REV, "siblings": [{"rfilename": "Wren.gguf"}]}]])
def test_odd_answers_to_a_search(says):
    with FakeHub() as hub:
        hub.says = says
        with pytest.raises(Unreachable):
            find(Source(REV, "Wren.gguf", "wren"), hub.url)


@pytest.mark.parametrize("siblings", [None, 3, [3], [{}], [{"rfilename": 3}]])
def test_a_page_without_a_list_of_files_is_not_it(siblings):
    with FakeHub() as hub:
        hub.says = [{"id": "right/Wren", "likes": 1, "sha": REV, "siblings": siblings}]
        assert find(Source(REV, "Wren.gguf", "wren"), hub.url) is None


@pytest.fixture
def sends_away():
    """A server that sends every question on to the address in `to`."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(307)
            self.send_header("Location", self.server.to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_never_sent_on_to_another_server(sends_away):
    with FakeHub() as hub:
        hub.pages = {"right/Wren": page(7)}
        sends_away.to = f"{hub.url}/api/models/right/Wren"
        with pytest.raises(Unreachable):
            likes("right/Wren", f"http://127.0.0.1:{sends_away.server_address[1]}")
        assert hub.asked == []


# ---- Checking them all, and keeping them

OTHER = "f" * 40


def check(ratings, wanted):
    assert ratings.refresh(wanted)
    wait(lambda: ratings.progress()["of"] == 0)


def rated(name, revision, count):
    return {"page": name, "revision": revision, "likes": count}


@pytest.fixture
def hub():
    with FakeHub() as hub:
        hub.pages = {"right/Wren-1B": page(7, ["Wren-1B.gguf"], [REV]), "right/Oak-3B": page(5, ["Oak-3B.gguf"], [OTHER])}
        yield hub


@pytest.fixture
def birds(tmp_path):
    """What is asked about: two downloaded models."""
    return [("wren", downloaded(tmp_path / "wren", "Wren-1B.gguf"), tmp_path), ("oak", downloaded(tmp_path / "oak", "Oak-3B.gguf", OTHER), tmp_path)]


@pytest.fixture
def ratings(tmp_path, hub):
    return Ratings(tmp_path / "state" / "ratings.json", hub.url)


def test_refresh_saves(tmp_path, hub, birds, ratings):
    assert ratings.progress() == {"checking": 0, "of": 0, "checked": 0, "error": ""}
    check(ratings, [*birds, ("other", tmp_path / "other.gguf", tmp_path)])
    assert ratings.models == {"wren": rated("right/Wren-1B", REV, 7), "oak": rated("right/Oak-3B", OTHER, 5)}
    assert ratings.progress()["checked"] > 0 and ratings.progress()["error"] == ""
    again = Ratings(ratings.path, hub.url)  # after a restart
    assert again.models == ratings.models and again.progress() == ratings.progress()
    hub.pages["right/Wren-1B"]["likes"] = 9
    hub.asked.clear()
    check(ratings, birds)
    assert ratings.models["wren"]["likes"] == 9
    assert hub.asked == ["/api/models/right/Wren-1B", "/api/models/right/Oak-3B"]  # known pages aren't searched again


def test_trouble_keeps_what_was_saved(hub, birds, ratings):
    check(ratings, birds)
    checked = ratings.progress()["checked"]
    hub.pages["right/Wren-1B"]["likes"] = hub.pages["right/Oak-3B"]["likes"] = 100
    hub.status = [200, 429]
    check(ratings, birds)
    assert ratings.models == {"wren": rated("right/Wren-1B", REV, 100), "oak": rated("right/Oak-3B", OTHER, 5)}
    assert "too many" in ratings.progress()["error"] and ratings.progress()["checked"] == checked
    assert Ratings(ratings.path, hub.url).models == ratings.models
    hub.status = None
    check(ratings, birds)
    assert ratings.models["oak"]["likes"] == 100 and ratings.progress()["error"] == "" and ratings.progress()["checked"] > checked


def test_a_drive_that_is_away_keeps_its_ratings(tmp_path, hub, birds, ratings):
    check(ratings, birds)
    (tmp_path / "wren").rename(tmp_path / "unplugged")
    hub.pages["right/Wren-1B"]["likes"] = 8
    check(ratings, birds)
    assert ratings.models["wren"] == rated("right/Wren-1B", REV, 8)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_refusal_keeps_the_ratings_of_a_drive_that_is_away(tmp_path, hub, birds, ratings, status):
    check(ratings, birds)
    before = ratings.models
    for name in ("wren", "oak"):
        (tmp_path / name).rename(tmp_path / f"unplugged {name}")
    hub.status = status  # a filter on the way can answer this for every page
    check(ratings, birds)
    assert ratings.models == before and Ratings(ratings.path, hub.url).models == before


def test_an_answer_that_is_too_long_stops_only_one_model(hub, birds, ratings, monkeypatch):
    monkeypatch.setattr("syncyard.ratings.LARGEST_ANSWER", 5000)
    hub.pages["big/Wren-1B"] = page(1, [f"{n}.gguf" for n in range(1000)])
    check(ratings, birds)
    assert ratings.models == {"oak": rated("right/Oak-3B", OTHER, 5)} and ratings.progress()["error"] == ""
    del hub.pages["big/Wren-1B"]
    check(ratings, birds)
    hub.pages["right/Wren-1B"]["files"] += [f"{n}.gguf" for n in range(1000)]
    hub.pages["right/Oak-3B"]["likes"] = 6
    check(ratings, birds)
    assert ratings.models == {"wren": rated("right/Wren-1B", REV, 7), "oak": rated("right/Oak-3B", OTHER, 6)}


def test_another_download_is_looked_up_again(tmp_path, hub, birds, ratings):
    check(ratings, birds)
    hub.pages["new/Wren-1B"] = page(3, ["Wren-1B.gguf"], ["9" * 40])
    downloaded(tmp_path / "wren", "Wren-1B.gguf", "9" * 40)
    check(ratings, birds)
    assert ratings.models["wren"] == rated("new/Wren-1B", "9" * 40, 3)


def test_a_page_that_is_gone(tmp_path, hub, birds, ratings):
    check(ratings, birds)
    hub.pages["moved/Wren-1B"] = hub.pages.pop("right/Wren-1B")
    del hub.pages["right/Oak-3B"]
    check(ratings, birds)
    assert ratings.models == {"wren": rated("moved/Wren-1B", REV, 7)}


def test_models_that_were_not_asked_about_keep_theirs(hub, birds, ratings):
    check(ratings, birds)
    check(ratings, birds[:1])
    assert set(ratings.models) == {"wren", "oak"}


def test_two_files_of_one_download_are_searched_for_once(tmp_path, hub, ratings):
    hub.pages["right/Wren-1B"]["files"].append("Wren-1B-Q4.gguf")
    check(ratings, [("one", downloaded(tmp_path / "wren", "Wren-1B.gguf"), tmp_path), ("two", downloaded(tmp_path / "wren", "Wren-1B-Q4.gguf"), tmp_path)])
    assert ratings.models == {"one": rated("right/Wren-1B", REV, 7), "two": rated("right/Wren-1B", REV, 7)}
    assert hub.asked == ["/api/models"]


def test_one_check_at_a_time_with_progress(hub, birds, ratings):
    hub.gate = threading.Event()
    before = ratings.models
    assert ratings.refresh(birds) and not ratings.refresh(birds)
    assert ratings.progress()["of"] == 2 and ratings.progress()["checking"] == 1
    hub.gate.set()
    wait(lambda: ratings.progress()["of"] == 0)
    assert before == {} and len(ratings.models) == 2  # replaced, not edited


@pytest.mark.parametrize("text", ["", "{ nope", "[]", '{"models": 3}', '{"checked": "x", "models": {"wren": 3}}',
                                  '{"models": {"wren": {"page": "../x/y", "revision": "", "likes": 9}, "oak": {"page": "a/b", "revision": "", "likes": "9"}}}'])
def test_a_broken_file_means_no_ratings(hub, birds, ratings, text):
    ratings.path.parent.mkdir(exist_ok=True)
    ratings.path.write_text(text)
    ratings = Ratings(ratings.path, hub.url)
    assert ratings.models == {} and ratings.progress()["checked"] == 0
    check(ratings, birds)
    assert set(json.loads(ratings.path.read_text())["models"]) == {"wren", "oak"}


def test_ratings_that_cannot_be_saved(hub, birds, ratings):
    ratings.path.parent.write_text("a file where the folder should be")
    check(ratings, birds)
    assert len(ratings.models) == 2 and "couldn't be saved" in ratings.progress()["error"]


def test_nothing_unexpected_leaves_a_check_running(hub, birds, ratings, monkeypatch, capsys):
    monkeypatch.setattr("syncyard.ratings.source", lambda *_: 1 / 0)
    check(ratings, birds)
    assert ratings.progress()["error"] and "ZeroDivisionError" in capsys.readouterr().err
