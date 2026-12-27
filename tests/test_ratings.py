import http.server
import threading

import pytest
from fake_hub import FakeHub

from syncyard.ratings import Source, Unreachable, find, likes, searches, source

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
