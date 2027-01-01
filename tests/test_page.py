"""The page in a real browser, against a real backend with the fake runtime."""
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import FAKE_SERVER, free_port, put, wait
from fake_hub import FakeHub
from playwright.sync_api import Error, expect, sync_playwright
from syncyard import drives
from test_ratings import downloaded
from test_ratings import page as hub_page
from test_scan import MODEL, gguf
from test_theme import NIGHT


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except Error:
            pytest.skip("Chrome isn't installed")
        yield browser
        browser.close()


@pytest.fixture
def page(browser, web):
    page, wrong = browser.new_page(viewport={"width": 1400, "height": 900}), []
    page.set_default_timeout(5000)
    page.on("pageerror", lambda e: wrong.append(str(e)))
    page.on("console", lambda m: wrong.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.goto(f"http://127.0.0.1:{web.server_address[1]}/")
    expect(page.locator("#cards .card")).to_have_count(2)
    open_card(page, "A")
    yield page
    page.close()
    assert wrong == []


def setup(web) -> dict:
    return json.loads(web.app.store.path.read_text())


def change(web, edit) -> None:
    """Edit the setup file the way someone with an editor would."""
    data = setup(web)
    edit(data)
    put(web.app.store.path, json.dumps(data))


def button(page, name, inside="body"):
    return page.locator(inside).get_by_role("button", name=name, exact=True)


def card(page, title):
    return page.locator("#cards .card").and_(page.locator(f"[data-title={json.dumps(title, ensure_ascii=False)}]"))


def close_card(page):
    """The open card covers the others, so it is closed before they are used."""
    if page.locator("#details").is_visible():
        page.locator("#close").click()
        expect(page.locator("#details")).to_be_hidden()


def open_card(page, title):
    if page.locator("#details").is_hidden() or page.locator("#title").inner_text() != title:
        close_card(page)
        card(page, title).locator(".open").click()
    expect(page.locator("#title")).to_have_text(title)


def choice(page, row, key):
    """One choice of a row of filters."""
    return page.locator(f"#flt-{row} button[data-choice={json.dumps(key)}]")


def answer(page, name):
    button(page, name, "#ask").click()


def save(page, name="", **values):
    """Save what is in the fields as a new version."""
    for key, value in values.items():
        field = page.locator(f"#f-{key}")
        field.select_option(value) if field.evaluate("e => e.tagName") == "SELECT" else field.fill(value)
    button(page, "Save as new", "#modelsPage").click()
    page.locator("#askInput").fill(name)
    answer(page, "Save")
    expect(page.locator("#ask")).to_be_hidden()
    expect(page.locator("#saveNew")).to_be_enabled()  # not before it is done
    expect(button(page, "Save", "#modelsPage")).to_be_disabled()


def start(page):
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("On fake")


def settled(file):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.touch()
    os.utime(file, (time.time() - 60,) * 2)


def test_tabs(page):
    assert page.locator("#tabs button").all_inner_texts() == ["Runtimes", "Models", "Harnesses", "About"]
    expect(button(page, "Models", "#tabs")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#modelsPage")).to_be_visible()


def test_the_page_follows_the_theme(page, web, tmp_path):
    body, own = page.locator("body"), "rgb(15, 15, 15)"
    expect(body).to_have_css("background-color", own)
    web.app.theme = tmp_path / "colors.toml"
    put(web.app.theme, NIGHT)
    expect(body).to_have_css("background-color", "rgb(18, 18, 18)")
    page.reload()
    expect(body).to_have_css("background-color", "rgb(18, 18, 18)")
    web.app.theme.unlink()
    expect(body).to_have_css("background-color", own)
    assert page.locator('link[href^="theme.css"]').count() == 1


def test_wrong_value_blocks_saving(page):
    page.locator("#f-context").fill("abc")
    expect(page.locator("#e-context")).to_have_text("Must be a number")
    expect(page.locator("#save")).to_be_disabled()
    expect(page.locator("#start")).to_be_disabled()
    page.locator("#f-context").fill("4096")
    expect(page.locator("#save")).to_be_enabled()


def test_fields_come_from_the_description(page, web):
    assert page.locator("#fields h3").all_inner_texts() == ["Loading"]
    def edit(data):
        data["runtimes"]["fake"]["settings"]["mood"] = {"label": "Mood", "group": "answers", "type": "choice", "choices": ["calm", "wild"],
                                                        "arguments": ["--context", "{value}"]}
    change(web, edit)
    expect(page.locator("#f-mood option")).to_have_text(["default", "calm", "wild"])
    assert page.locator("#fields h3").all_inner_texts() == ["Loading", "Answers"]


def test_images_are_offered_only_with_an_image_file(page, web):
    expect(page.locator("#f-images option")).to_have_text(["default", "off"])
    change(web, lambda d: d["models"]["a"]["companions"].update(mmproj=d["models"]["b"]["file"]))
    expect(page.locator("#f-images option")).to_have_text(["default", "off", "on"])


def test_leaving_with_a_change_asks(page, web):
    page.locator("#f-context").fill("4096")
    button(page, "About", "#tabs").click()
    expect(page.locator("#askText")).to_contain_text("Context: 2,048 → 4,096")
    answer(page, "Keep editing")
    expect(page.locator("#f-context")).to_have_value("4096")
    button(page, "About", "#tabs").click()
    answer(page, "Discard changes")
    expect(page.locator("#aboutPage")).to_be_visible()
    button(page, "Models", "#tabs").click()
    expect(page.locator("#f-context")).to_have_value("2048")
    page.locator("#f-context").fill("8192")
    button(page, "About", "#tabs").click()
    answer(page, "Save and continue")
    expect(page.locator("#aboutPage")).to_be_visible()
    assert [v["settings"] for v in setup(web)["models"]["a"]["versions"]] == [{"context": 8192}]


def test_clicking_outside_asks_too(page):
    page.locator("#f-context").fill("4096")
    outside(page)
    answer(page, "Keep editing")
    expect(page.locator("#f-context")).to_have_value("4096")
    outside(page)
    answer(page, "Discard changes")
    expect(page.locator("#details")).to_be_hidden()


def test_save_changes_the_open_version(page, web):
    expect(page.locator("#save")).to_be_disabled()
    page.locator("#f-context").fill("4096")
    page.locator("#save").click()
    expect(page.locator("#save")).to_be_disabled()
    expect(page.locator("#f-context")).to_have_value("4096")
    expect(page.locator("#versions .ver")).to_have_count(1)
    assert setup(web)["models"]["a"]["versions"] == [{"name": "First", "runtime": "fake", "settings": {"context": 4096}, "extraArguments": []}]


def test_save_as_new(page, web):
    page.locator("#f-context").fill("4096")
    button(page, "Save as new", "#modelsPage").click()
    page.locator("#askInput").fill("first")
    answer(page, "Save")
    expect(page.locator("#askText")).to_have_text('There is already a version called "first".')
    answer(page, "Cancel")
    expect(page.locator("#f-context")).to_have_value("4096")  # nothing typed is lost
    assert len(setup(web)["models"]["a"]["versions"]) == 1
    button(page, "Save as new", "#modelsPage").click()
    answer(page, "Save")
    expect(page.locator("#versions .ver")).to_have_count(2)
    expect(page.locator("#versions [aria-pressed=true]").first).to_contain_text("Version 2")
    save(page, "Copy")  # also without a change
    assert [(v["name"], v["settings"]["context"]) for v in setup(web)["models"]["a"]["versions"]] == [("First", 2048), ("Version 2", 4096), ("Copy", 4096)]


def test_a_wrong_value_blocks_every_way_to_save(page):
    page.locator("#f-context").fill("abc")
    for button_id in ("#save", "#saveNew", "#start"):
        expect(page.locator(button_id)).to_be_disabled()


def test_delete_a_version(page, web):
    expect(page.locator("#delete")).to_be_disabled()  # the only one
    save(page, "Big", context="4096")
    page.locator("#f-context").fill("8192")
    button(page, "Delete", "#modelsPage").click()
    expect(page.locator("#askTitle")).to_have_text("Delete Big?")
    expect(page.locator("#askText")).to_contain_text("Context: 4,096 → 8,192")
    answer(page, "Cancel")
    expect(page.locator("#f-context")).to_have_value("8192")
    button(page, "Delete", "#modelsPage").click()
    answer(page, "Delete")
    expect(page.locator("#versions .ver")).to_have_count(1)
    expect(page.locator("#f-context")).to_have_value("2048")
    expect(page.locator("#save")).to_be_disabled()
    expect(page.locator("#delete")).to_be_disabled()
    assert [v["name"] for v in setup(web)["models"]["a"]["versions"]] == ["First"]


def test_the_version_in_use_is_not_deleted(page):
    save(page, "Big", context="4096")
    start(page)
    expect(page.locator("#delete")).to_be_disabled()
    expect(page.locator("#delete")).to_have_attribute("title", "Unload it first")
    page.locator("#versions .ver > :first-child").last.click()
    expect(page.locator("#delete")).to_be_enabled()
    page.locator("#versions .ver > :first-child").first.click()
    page.locator("#stop").click()
    expect(page.locator("#delete")).to_be_enabled()


def test_deleting_the_last_version_of_a_runtime(page, web):
    def other(d):
        d["runtimes"]["other"] = d["runtimes"]["fake"] | {"port": free_port()}
        d["models"]["a"]["versions"].append({"name": "Spare", "runtime": "other", "settings": {}})
    change(web, other)
    expect(page.locator("#files button")).to_have_count(2)
    page.locator("#files button").last.click()
    expect(page.locator("#versions")).to_contain_text("Spare")
    button(page, "Delete", "#modelsPage").click()
    answer(page, "Delete")
    expect(page.locator("#versions")).to_contain_text("No version for this runtime yet")
    page.locator("#save").click()  # there is nothing to change in place, so this adds one
    expect(page.locator("#versions .ver")).to_have_count(1)
    assert [v["runtime"] for v in setup(web)["models"]["a"]["versions"]] == ["fake", "other"]


def test_edits_never_move_to_another_version(page, web):
    save(page, "Two", context="4096")
    save(page, "Three", context="8192")
    page.locator("#versions .ver > :first-child").nth(1).click()
    page.locator("#f-delay").fill("7")
    change(web, lambda d: d["models"]["a"]["versions"][1].update(name="Renamed"))
    expect(page.locator("#hint")).to_have_text('"Two" was renamed or deleted meanwhile. Save your changes as new, or undo them.')
    expect(page.locator("#save")).to_be_disabled()
    expect(page.locator("#start")).to_be_disabled()
    expect(page.locator("#f-context")).to_have_value("4096")  # everything as it was typed
    button(page, "Rename", "#modelsPage").click()  # the open one is Three now, and renaming it changes nothing about that
    page.locator("#askInput").fill("3")
    answer(page, "Rename")
    expect(page.locator("#versions")).not_to_contain_text("Three")
    expect(page.locator("#save")).to_be_disabled()
    button(page, "About", "#tabs").click()
    expect(button(page, "Save and continue", "#ask")).to_be_disabled()
    answer(page, "Keep editing")
    button(page, "Save as new", "#modelsPage").click()
    page.locator("#askInput").fill("Four")
    answer(page, "Save")
    expect(page.locator("#versions .ver")).to_have_count(4)
    expect(page.locator("#hint")).to_have_text("")
    assert [(v["name"], v["settings"]) for v in setup(web)["models"]["a"]["versions"]] == [
        ("First", {"context": 2048}), ("Renamed", {"context": 4096}), ("3", {"context": 8192}), ("Four", {"context": 4096, "delay": 7})]


def test_undo_after_the_version_is_gone(page, web):
    save(page, "Two", context="4096")
    page.locator("#f-delay").fill("7")
    change(web, lambda d: d["models"]["a"]["versions"].pop(1))
    expect(page.locator("#hint")).to_contain_text("renamed or deleted")
    page.locator("#undo").click()
    expect(page.locator("#f-context")).to_have_value("2048")
    expect(page.locator("#f-delay")).to_have_value("")
    expect(page.locator("#start")).to_have_text("Load")
    expect(page.locator("#start")).to_be_enabled()


def test_a_rename_keeps_the_version_and_the_edits(page, web):
    """The answer to the rename is slow, so the one-second look sees the new name first."""
    save(page, "Two", context="4096")
    save(page, "Three", context="8192")
    page.locator("#versions .ver > :first-child").nth(1).click()
    page.locator("#f-delay").fill("7")
    page.evaluate("""() => { const real = window.fetch
      window.fetch = async (url, options) => { const answer = await real(url, options)
        if (url.endsWith("/versions/rename")) await new Promise(done => setTimeout(done, 2000))
        return answer } }""")
    button(page, "Rename", "#modelsPage").click()
    page.locator("#askInput").fill("Mine")
    answer(page, "Rename")
    page.wait_for_timeout(2500)
    expect(page.locator("#versions [aria-pressed=true]").first).to_contain_text("Mine")
    page.locator("#save").click()
    expect(page.locator("#save")).to_be_disabled()
    assert [v["settings"] for v in setup(web)["models"]["a"]["versions"]] == [{"context": 2048}, {"context": 4096, "delay": 7}, {"context": 8192}]


def test_progress_while_loading(page, web, monkeypatch):
    done = [430]
    monkeypatch.setattr("syncyard.app.file_read", lambda pids: done[0])
    web.app._path(web.app.store.data, "a").write_bytes(b"x" * 1000)
    save(page, "Slow", delay="6")
    bar = page.locator("#loadBar")
    expect(bar).to_be_hidden()
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("Loading 43% on fake")
    expect(bar).to_be_visible()
    expect(bar).to_have_attribute("aria-valuenow", "43")
    done[0] = 800
    expect(page.locator("#nowInfo")).to_contain_text("Loading 80% on fake")
    assert page.locator("#loadBar i").evaluate("e => e.style.width") == "80%"
    expect(page.locator("#nowInfo")).to_contain_text("On fake", timeout=10000)
    expect(bar).to_be_hidden()


def parts_of(page, title):
    """Each runtime's part of a card: its name, and the three figures."""
    return [[part.locator(".runtime").inner_text(), *part.locator("dd").all_inner_texts()] for part in card(page, title).locator(".part").all()]


def test_a_card_says_where_the_model_goes(page, web):
    name = card(page, "A").locator(".open")
    assert card(page, "A").locator("dt").all_inner_texts() == ["Disk", "RAM", "VRAM"]
    assert parts_of(page, "A") == [["fake", "0 MB", "–", "–"]]
    web.app.memory.note("a", "First", "fake", "x", 54_800_000_000, 15_300_000_000)
    wait(lambda: page.wait_for_timeout(50) or parts_of(page, "A") == [["fake", "0 MB", "54.8 GB", "15.3 GB"]])
    expect(name).to_have_attribute("title", re.compile("^RAM and VRAM: measured with First on fake, "))
    web.app.memory.note("a", "First", "fake", "y", 2_000_000, None)
    wait(lambda: page.wait_for_timeout(50) or parts_of(page, "A") == [["fake", "0 MB", "2 MB", "–"]])
    expect(card(page, "B").locator(".open")).not_to_have_attribute("title", re.compile("."))


def test_each_runtime_has_its_own_part_of_a_card(page, web):
    change(web, lambda d: d["runtimes"].update(other=d["runtimes"]["fake"] | {"port": free_port()}))
    web.app.memory.note("a", "First", "fake", "x", 3_000_000, 4_000_000)  # one file, and only one of its runtimes was measured
    wait(lambda: page.wait_for_timeout(50) or parts_of(page, "A") == [["fake", "0 MB", "3 MB", "4 MB"], ["other", "0 MB", "–", "–"]])
    expect(card(page, "A").locator(".part .dim:not(dt)")).to_have_count(0)
    change(web, lambda d: (d["runtimes"].pop("other"), d["models"]["b"].update(title="A")))
    expect(page.locator("#cards .card")).to_have_count(1)
    expect(card(page, "A").locator(".part .file")).to_have_text(["a", "b"])  # the same runtime twice: then the file tells them apart


def test_a_favorite_is_in_the_part_of_its_runtime(page, web):
    def both(d):
        d["runtimes"]["other"] = d["runtimes"]["fake"] | {"port": free_port(), "opens": ["b.fake"]}
        d["runtimes"]["fake"]["opens"] = ["a.fake"]
        d["models"]["b"].update(title="A", versions=[{"name": "First", "runtime": "other", "settings": {}, "favorite": True}])
    change(web, both)
    parts = card(page, "A").locator(".part")
    expect(parts).to_have_count(2)
    expect(parts.nth(0).locator(".favv")).to_have_count(0)
    expect(parts.nth(1).locator(".favv")).to_have_text("★ First")
    page.get_by_label("Favorite version First", exact=True).click()  # the open one is the other file's, with the same name
    expect(parts.nth(0).locator(".favv")).to_have_text("★ First")
    expect(card(page, "A").locator(".favv")).to_have_count(2)
    close_card(page)
    parts.nth(1).locator(".favv").click()
    expect(page.locator("#path")).to_contain_text("b.fake")
    expect(page.locator("#versions .star")).to_have_attribute("aria-pressed", "true")


def test_a_favorite_of_a_runtime_that_no_longer_opens_the_file(page, web):
    def spare(d):
        d["runtimes"]["spare"] = d["runtimes"]["fake"] | {"port": free_port(), "opens": ["*.none"]}
        d["models"]["a"]["versions"].append({"name": "Old", "runtime": "spare", "settings": {}, "favorite": True})
    change(web, spare)
    parts = card(page, "A").locator(".part")
    expect(parts).to_have_count(2)
    expect(parts.nth(1)).to_contain_text("spare")
    expect(parts.nth(1).locator(".favv")).to_have_text("★ Old")


def test_cards_have_one_shape(page, web):
    def titles(d):
        d["models"]["a"]["title"] = "A very long title of a model that needs a second line 35B Q5_K_M"
        d["runtimes"]["other"] = d["runtimes"]["fake"] | {"port": free_port(), "opens": ["b.fake"]}
        d["runtimes"]["fake"]["opens"] = ["a.fake", "b.fake"]
        d["models"]["b"]["versions"][0]["favorite"] = True
    change(web, titles)
    expect(card(page, "B").locator(".part")).to_have_count(2)
    page.locator("#close").click()
    for width in (1400, 420):
        page.set_viewport_size({"width": width, "height": 900})
        boxes = [c.bounding_box() for c in page.locator("#cards .card").all()]
        assert len({(round(b["width"]), round(b["height"])) for b in boxes}) == 1, boxes
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#cards .card").evaluate_all("all => all.every(c => c.scrollWidth <= c.clientWidth && c.scrollHeight <= c.clientHeight)")


def test_pi_waits_for_a_restart(page, web):
    web.app.pi.file.parent.mkdir()
    pi = page.locator("#harnesses")
    button(page, "Add to Pi", "#harnesses").click()
    expect(pi).to_contain_text("matches")
    start(page)
    page.locator("#f-context").fill("4096")
    page.locator("#save").click()
    expect(pi).to_contain_text("It still runs on older settings. Restart it, and Pi gets the new ones by itself.")
    expect(button(page, "Update", "#harnesses")).to_be_disabled()
    button(page, "Harnesses", "#tabs").click()
    expect(page.locator("#h-models")).to_contain_text("Restart it")
    expect(button(page, "Update", "#h-models")).to_be_disabled()
    expect(page.locator("#h-all")).to_be_disabled()
    expect(page.locator("#h-all")).to_have_text("Waits for a restart")
    button(page, "Restart", "footer").click()
    expect(page.locator("#h-models .fine")).to_have_text("matches")
    expect(page.locator("#h-all")).to_have_text("All up to date")


def test_save_and_rename(page, web):
    save(page, "Big", context="4096", delay="1")
    newest = page.locator("#versions .ver > :first-child").first
    expect(newest).to_contain_text("Big")
    assert newest.locator("li").all_inner_texts() == ["Context: 2,048 → 4,096", "Delay: default → 1"]
    button(page, "Rename", "#modelsPage").click()
    page.locator("#askInput").fill("First")
    answer(page, "Rename")
    expect(page.locator("#askText")).to_have_text("Another version already has that name.")
    page.locator("#askInput").fill("Large")
    answer(page, "Rename")
    expect(newest).to_contain_text("Large")
    assert [v["name"] for v in setup(web)["models"]["a"]["versions"]] == ["First", "Large"]


def test_command_is_the_one_that_runs(page, web):
    web.app.store.refresh()
    page.locator("#f-extraArguments").fill("--note 'two words'")
    shown = lambda: shlex.split(page.locator("#cmd").inner_text().replace("\\\n", " "))
    wait(lambda: page.wait_for_timeout(50) or "--note" in shown())
    assert shown() == web.app.preview("a", "fake", {"context": 2048}, "--note 'two words'")["command"]


def test_extra_arguments_survive_saving(page, web):
    save(page, extraArguments="--note 'two words'")
    assert setup(web)["models"]["a"]["versions"][1]["extraArguments"] == ["--note", "two words"]
    expect(page.locator("#f-extraArguments")).to_have_value("--note 'two words'")


def test_start_and_stop(page):
    save(page, "Slow", delay="2")
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("Loading")
    expect(page.locator("#versions .tag")).to_have_text("loading")
    expect(card(page, "A").locator(".tag")).to_have_text("loading")
    expect(page.locator("#start")).to_have_text("Loading")
    expect(page.locator("#start")).to_be_disabled()
    expect(page.locator("#nowInfo")).to_contain_text("On fake")
    expect(page.locator("#versions .tag")).to_have_text("running")
    expect(card(page, "A").locator(".tag")).to_have_text("running")
    expect(page.locator("#start")).to_have_text("Unload")
    expect(page.locator("#stop")).to_have_text("Unload")
    page.locator("#stop").click()
    expect(page.locator("#nowName")).to_have_text("No model is running")
    expect(page.locator("#nowInfo")).to_have_text("Load one from its card")
    expect(page.locator("#start")).to_have_text("Load")


def test_save_and_start(page, web):
    page.locator("#f-context").fill("4096")
    expect(page.locator("#start")).to_have_text("Save and load")
    start(page)
    assert web.app.state()["version"] == "First" and len(setup(web)["models"]["a"]["versions"]) == 1


def test_unload_from_the_card(page):
    start(page)
    page.locator("#start").click()
    expect(page.locator("#nowName")).to_have_text("No model is running")
    expect(page.locator("#start")).to_have_text("Load")


def test_loading_another_says_what_it_unloads(page):
    start(page)
    open_card(page, "B")
    expect(page.locator("#hint")).to_have_text("Loading it unloads A from fake.")
    page.locator("#start").click()
    expect(page.locator("#nowName")).to_have_text("B")


def test_a_changed_running_model_is_loaded_not_unloaded(page, web):
    start(page)
    page.locator("#f-context").fill("4096")
    expect(page.locator("#start")).to_have_text("Save and load")
    page.locator("#start").click()
    wait(lambda: page.wait_for_timeout(50) or web.app.state()["context"] == 4096)
    expect(page.locator("#start")).to_have_text("Unload")


def test_the_bar_opens_the_running_model(page, web):
    expect(page.locator("#nowName")).to_be_disabled()
    web.app.start("b", "First")
    expect(card(page, "B").locator(".tag")).to_have_text("running")
    page.locator("#f-context").fill("4096")
    page.locator("#nowName").click()
    answer(page, "Keep editing")
    expect(page.locator("#title")).to_have_text("A")
    page.locator("#nowName").click()
    answer(page, "Discard changes")
    expect(page.locator("#title")).to_have_text("B")
    page.locator("#close").click()
    button(page, "About", "#tabs").click()
    page.locator("#nowName").click()
    expect(page.locator("#modelsPage")).to_be_visible()
    expect(page.locator("#title")).to_have_text("B")


def test_the_bar_opens_the_version_that_runs(page, web):
    save(page, "Big", context="4096")
    web.app.start("a", "First")
    expect(page.locator("#nowInfo")).to_contain_text("First")
    page.locator("#nowName").click()
    expect(page.locator("#f-context")).to_have_value("2048")


def test_failed_start(page):
    save(page, "Broken", fail="3")
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("Failed")
    expect(page.locator("#log")).to_contain_text("boom")
    button(page, "Dismiss", "footer").click()
    expect(page.locator("#nowName")).to_have_text("No model is running")


def test_older_settings(page, web):
    start(page)
    change(web, lambda d: d["models"]["a"]["versions"][0]["settings"].update(context=4096))
    expect(page.locator("#nowInfo")).to_contain_text("Running on older settings")
    button(page, "Restart", "footer").click()
    expect(page.locator("#nowInfo")).not_to_contain_text("older settings")
    expect(page.locator("#nowInfo")).to_contain_text("On fake")


def test_pi_card(page, web):
    web.app.pi.file.parent.mkdir()
    card = page.locator("#harnesses")
    expect(card).to_contain_text("Pi doesn't know this model yet")
    button(page, "Add to Pi", "#harnesses").click()
    expect(card).to_contain_text("matches")
    assert setup(web)["harnesses"]["pi"]["models"] == ["a"]
    save(page, "Big", context="4096")
    start(page)
    page.locator("#versions .ver > :first-child").last.click()
    expect(card).to_contain_text("Loading this version changes Pi. Context: 4,096 → 2,048")


def test_outside_server(page, web):
    port = web.app.store.data["runtimes"]["fake"]["port"]
    other = subprocess.Popen([sys.executable, FAKE_SERVER, "--file", "x", "--name", "stranger", "--port", str(port)], stdout=subprocess.DEVNULL)
    try:
        expect(page.locator("#nowName")).to_have_text("stranger")
        expect(page.locator("#nowInfo")).to_contain_text("Syncyard didn't start it")
        expect(page.locator("#stop")).to_be_disabled()
        expect(page.locator("#nowName")).to_be_disabled()
        page.locator("#start").click()
        expect(page.locator("#askText")).to_contain_text("stranger is already running")
    finally:
        other.kill()
        other.wait()


def test_broken_setup_file(page, web):
    wait(lambda: web.app.store.path.exists())
    save(page, "Kept", context="4096")
    put(web.app.store.path, "{ nope")
    expect(page.locator("#notice")).to_contain_text("line 1")
    button(page, "Restore last good file", "#notice").click()
    expect(page.locator("#askText")).to_contain_text("replaces")
    answer(page, "Cancel")
    assert web.app.store.path.read_text() == "{ nope"
    button(page, "Restore last good file", "#notice").click()
    answer(page, "Restore")
    expect(page.locator("#notice")).to_be_hidden()
    assert setup(web)["models"]["a"]["versions"][1]["name"] == "Kept"


def test_new_and_missing_files(page, web):
    folder = Path(web.app.store.data["modelDirectories"][0])
    (folder / "fresh-one.fake").touch()
    os.utime(folder / "fresh-one.fake", (time.time() - 60,) * 2)
    (folder / "b.fake").unlink()
    page.reload()
    expect(card(page, "fresh one").locator(".tag")).to_have_text("new")
    expect(card(page, "B").locator(".tag")).to_have_text("file missing")
    open_card(page, "B")
    expect(page.locator("#start")).to_be_disabled()


def test_every_folder_is_named(page, web, tmp_path):
    folder, gone = web.app.store.data["modelDirectories"][0], str(tmp_path / "gone")
    expect(page.locator("#path")).to_have_text(f"{folder}/a.fake")
    change(web, lambda d: d["modelDirectories"].append(gone))
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    page.reload()
    expect(page.locator("#notice")).to_contain_text(f"{gone}: The model folder can't be read")
    expect(page.locator("#cards .card")).to_have_count(2)


def test_edits_on_disk_leave_typing_alone(page, web):
    page.locator("#f-delay").fill("7")
    change(web, lambda d: d["models"]["b"].update(title="Renamed"))
    expect(page.locator("#cards")).to_contain_text("Renamed")
    expect(page.locator("#f-delay")).to_have_value("7")
    expect(page.locator("#f-delay")).to_be_focused()


def test_one_file_two_runtimes(page, web):
    def edit(data):
        data["runtimes"]["other"] = data["runtimes"]["fake"] | {"port": free_port()}
    change(web, edit)
    page.locator("#files button", has_text="other").click()
    expect(page.locator("#versions")).to_contain_text("No version for this runtime yet")
    expect(page.locator("#f-context")).to_have_value("2048")
    button(page, "Save", "#modelsPage").click()
    expect(page.locator("#versions .ver")).to_have_count(1)
    assert [v["runtime"] for v in setup(web)["models"]["a"]["versions"]] == ["fake", "other"]


def test_search(page):
    close_card(page)
    page.locator("#search").fill("b")
    expect(page.locator("#cards .card")).to_have_count(1)
    page.locator("#search").fill("zzz")
    expect(page.locator("#cards")).to_have_text("No model matches.")


def test_syncyard_stopped(page):
    page.route("**/api/**", lambda route: route.abort())
    expect(page.locator("#notice")).to_contain_text("isn't answering")


# ---- The other pages

PI = {"providers": {
    "cloud": {"baseUrl": "https://api.example.com/v1", "models": [{"id": "far"}]},
    "local": {"baseUrl": "http://127.0.0.1:PORT/v1", "api": "openai-completions", "apiKey": "none", "models": [
        {"id": "a", "name": "Mine", "contextWindow": 1024, "input": ["text"]},
        {"id": "b", "contextWindow": 1024, "input": ["text", "image"]},
        {"id": "ghost", "contextWindow": 4096}]}}}


@pytest.fixture
def harnesses(page, web):
    """The Harnesses page: a and b are out of date, and ghost has no model."""
    file = web.app.pi.file
    file.parent.mkdir()
    file.write_text(json.dumps(PI, indent=2).replace("PORT", str(web.app.store.data["runtimes"]["fake"]["port"])))
    file.with_name("settings.json").write_text('{"defaultModel": "ghost"}')
    change(web, lambda d: d["harnesses"]["pi"].update(models=["a", "b"]))
    button(page, "Harnesses", "#tabs").click()
    expect(page.locator("#h-models tr")).to_have_count(3)
    return page


def row(page, name):
    return page.locator("#h-models tr").filter(has=page.get_by_role("cell", name=name, exact=True))


def in_pi(web) -> list[str]:
    return [e.name for e in web.app.pi.entries()]


def test_harness_table(harnesses):
    assert "far" not in harnesses.locator("#h-models").inner_text()
    expect(row(harnesses, "a")).to_contain_text("fake")
    expect(row(harnesses, "a")).to_contain_text("1,024")
    expect(row(harnesses, "a")).to_contain_text("out of date")
    expect(row(harnesses, "a")).to_contain_text("Context: 1,024 → 2,048")
    expect(row(harnesses, "b")).to_contain_text("Images: on → off")
    expect(row(harnesses, "ghost")).to_contain_text("no model file")


def test_update_one_and_all(harnesses, web):
    expect(harnesses.locator("#h-all")).to_have_text("Update all (2)")
    button(row(harnesses, "a"), "Update", ":scope").click()
    expect(row(harnesses, "a")).to_contain_text("matches")
    harnesses.locator("#h-all").click()
    expect(row(harnesses, "b")).to_contain_text("matches")
    expect(harnesses.locator("#h-all")).to_be_disabled()
    assert json.loads(web.app.pi.file.read_text())["providers"]["local"]["models"][0]["name"] == "Mine"


def test_remove_and_add(harnesses, web):
    button(row(harnesses, "a"), "Remove", ":scope").click()
    answer(harnesses, "Cancel")
    assert "a" in in_pi(web)
    button(row(harnesses, "a"), "Remove", ":scope").click()
    expect(harnesses.locator("#askText")).not_to_contain_text("default")
    answer(harnesses, "Remove")
    expect(row(harnesses, "a")).to_have_count(0)
    assert in_pi(web) == ["b", "ghost"]
    harnesses.locator("#h-search").fill("zzz")
    expect(harnesses.locator("#h-add")).to_have_text("No model matches.")
    harnesses.locator("#h-search").fill("a")
    harnesses.locator("#h-add button").click()
    expect(row(harnesses, "a")).to_contain_text("matches")


def test_removing_the_default_warns(harnesses, web):
    button(row(harnesses, "ghost"), "Remove", ":scope").click()
    expect(harnesses.locator("#askText")).to_contain_text("This is Pi's default model")
    answer(harnesses, "Remove")
    expect(row(harnesses, "ghost")).to_have_count(0)


def test_open_goes_to_the_model(harnesses):
    harnesses.locator("#h-all").click()
    button(row(harnesses, "b"), "Open", ":scope").click()
    expect(harnesses.locator("#title")).to_have_text("B")


def test_unreadable_harness_file(harnesses, web):
    put(web.app.pi.file, "{ nope")
    expect(harnesses.locator("#h-error")).to_contain_text("mistake at line 1")
    expect(harnesses.locator("#h-table")).to_be_hidden()
    assert web.app.pi.file.read_text() == "{ nope"


def test_runtime_program_and_port(page, web):
    button(page, "Runtimes", "#tabs").click()
    port = web.app.store.data["runtimes"]["fake"]["port"]
    expect(page.locator("#r-0-port")).to_have_value(str(port))
    page.locator("#r-0-program").fill("/no/such/program")
    button(page, "Save", "#runtimesPage").click()
    expect(page.locator("#r-list")).to_contain_text("This program wasn't found")
    assert setup(web)["runtimes"]["fake"]["command"][0] == "/no/such/program"
    page.locator("#r-0-port").fill("9930")
    button(page, "Save", "#runtimesPage").click()
    expect(page.locator("#askText")).to_contain_text("9930")
    answer(page, "OK")
    expect(page.locator("#r-0-port")).to_have_value("9930")
    button(page, "Undo changes", "#runtimesPage").click()
    expect(page.locator("#r-0-port")).to_have_value(str(port))


def test_leaving_runtimes_asks(page):
    button(page, "Runtimes", "#tabs").click()
    page.locator("#r-0-port").fill("9940")
    button(page, "Models", "#tabs").click()
    expect(page.locator("#askText")).to_contain_text("→ 9940")
    answer(page, "Save and continue")
    expect(page.locator("#modelsPage")).to_be_visible()
    expect(page.locator("#cmd")).to_contain_text("--port 9940")


def test_add_runtime(page, web):
    file = Path(web.app.store.data["modelDirectories"][0]) / "song.tune"
    file.touch()
    os.utime(file, (time.time() - 60,) * 2)
    button(page, "Runtimes", "#tabs").click()
    button(page, "Add runtime", "#runtimesPage").click()
    for key, value in {"name": "fake", "command": f"{sys.executable} {FAKE_SERVER} --file {{file}} --name {{name}} --port {{port}}",
                       "port": str(free_port()), "opens": "*.tune", "ready": "/health"}.items():
        page.locator(f"#n-{key}").fill(value)
    button(page, "Add", "#addRuntime").click()
    expect(page.locator("#n-error")).to_contain_text("already a runtime called fake")
    page.locator("#n-name").fill("tuner")
    button(page, "Add", "#addRuntime").click()
    expect(page.locator("#r-list")).to_contain_text("tuner")
    button(page, "Models", "#tabs").click()
    open_card(page, "song")
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("On tuner")


def test_about(page, web):
    button(page, "About", "#tabs").click()
    expect(page.locator("#a-path")).to_have_text(str(web.app.store.path))
    expect(page.get_by_role("link", name="github.com/mamounalghaslan/syncyard")).to_be_visible()
    expect(page.locator("#map-runtime-0")).to_contain_text("fake :")
    expect(page.locator("#aboutPage")).to_contain_text("Your models can be in one folder or several")
    expect(page.locator("#aboutPage")).not_to_contain_text(re.compile("single directory|one for all models"))


@pytest.fixture
def nothing(browser, web, tmp_path):
    """The page as someone sees it who has just installed Syncyard, with two folders of models on the disk."""
    change(web, lambda d: d.update(modelDirectories=[], models={}))
    web.app.store.refresh()
    web.app._scan = type(web.app._scan)([], 0, 0)
    for file in ("models/a.fake", "models/b.fake", "more/owl.fake"):
        settled(tmp_path / file)
    page = browser.new_page()
    page.set_default_timeout(5000)
    page.goto(f"http://127.0.0.1:{web.server_address[1]}/")
    yield page
    page.close()


def add_folder(page, path):
    page.locator("#fo-path").fill(str(path))
    button(page, "Add folder", "#folders").click()


def test_first_run(nothing, tmp_path):
    page = nothing
    expect(page.locator("#folders h2")).to_have_text("Where are your models?")
    add_folder(page, tmp_path / "nope")
    expect(page.locator("#fo-error")).to_contain_text("isn't a folder")
    expect(page.locator("#fo-path")).to_have_value(str(tmp_path / "nope"))
    add_folder(page, tmp_path / "models")
    expect(page.locator("#fo-list > *")).to_have_count(1)
    expect(page.locator("#fo-error")).to_be_hidden()
    expect(page.locator("#fo-path")).to_have_value("")
    expect(page.locator("#fo-path")).to_be_focused()
    page.locator("#fo-path").fill(str(tmp_path / "more"))
    page.keyboard.press("Enter")
    expect(page.locator("#fo-list > *")).to_have_count(2)
    expect(page.locator("#fo-list > *").first).to_contain_text("2 models")
    expect(page.locator("#fo-list > *").last).to_contain_text("1 model")
    button(page, "Done", "#folders").click()
    expect(page.locator("#folders")).to_be_hidden()
    expect(page.locator("#cards .card")).to_have_count(3)


def test_first_run_without_a_folder(nothing, tmp_path):
    expect(nothing.locator("#folders")).to_be_visible()
    nothing.keyboard.press("Escape")
    expect(nothing.locator("#folders")).to_be_hidden()
    expect(nothing.locator("#cards")).to_contain_text("No models yet.")
    nothing.locator("#cards button").click()
    expect(nothing.locator("#folders")).to_be_visible()


def test_done_adds_what_was_typed(nothing, tmp_path):
    nothing.locator("#fo-path").fill(str(tmp_path / "nope"))
    button(nothing, "Done", "#folders").click()
    expect(nothing.locator("#fo-error")).to_contain_text("isn't a folder")
    nothing.locator("#fo-path").fill(str(tmp_path / "more"))
    button(nothing, "Done", "#folders").click()
    expect(nothing.locator("#folders")).to_be_hidden()
    expect(nothing.locator("#cards .card")).to_have_count(1)


# ---- The shelf, and the card that is open

def test_nothing_is_open_at_first(page):
    page.reload()
    expect(page.locator("#cards .card")).to_have_count(2)
    expect(page.locator("#details")).to_be_hidden()


def outside(page):
    """Click beside the popup, on the dimmed cards."""
    box = page.locator("#modelsPage").bounding_box()
    page.mouse.click(box["x"] + 5, box["y"] + box["height"] - 5)


@pytest.mark.parametrize("close", [lambda page: page.locator("#close").click(), lambda page: page.keyboard.press("Escape"), outside])
def test_a_card_opens_over_the_others_and_closes(page, close):
    expect(card(page, "A")).to_have_class(re.compile(r"\bsel\b"))
    expect(card(page, "B")).to_be_visible()
    assert page.locator("#shelf").evaluate("e => e.inert")
    close(page)
    expect(page.locator("#details")).to_be_hidden()
    expect(page.locator("#shade")).to_be_hidden()
    expect(card(page, "A").locator(".open")).to_be_focused()
    card(page, "B").locator(".open").click()
    expect(page.locator("#title")).to_have_text("B")
    expect(page.locator("#close")).to_be_focused()
    expect(card(page, "A")).not_to_have_class(re.compile(r"\bsel\b"))


@pytest.mark.parametrize("width, height", [(1400, 900), (1050, 500)])
def test_the_popup_leaves_the_bars_free(page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    popup, main = page.locator("#details").bounding_box(), page.locator("#modelsPage").bounding_box()
    assert abs(popup["x"] + popup["width"] / 2 - width / 2) < 2 and 0 < popup["width"] < width
    assert main["y"] < popup["y"] and popup["y"] + popup["height"] < main["y"] + main["height"]
    expect(page.locator("#start")).to_be_in_viewport(ratio=1)  # the buttons stay in sight, however long the form is
    button(page, "About", "#tabs").click()
    expect(page.locator("#aboutPage")).to_be_visible()


def test_the_whole_card_can_be_clicked(page):
    close_card(page)
    box = card(page, "B").bounding_box()
    page.mouse.click(box["x"] + box["width"] - 6, box["y"] + box["height"] - 6)
    expect(page.locator("#title")).to_have_text("B")


def test_closing_with_a_change_asks(page):
    page.locator("#f-context").fill("4096")
    page.keyboard.press("Escape")
    answer(page, "Keep editing")
    expect(page.locator("#f-context")).to_have_value("4096")
    page.keyboard.press("Escape")
    expect(page.locator("#ask")).to_be_visible()
    page.keyboard.press("Escape")  # this one is for the question
    expect(page.locator("#ask")).to_be_hidden()
    expect(page.locator("#details")).to_be_visible()
    page.keyboard.press("Escape")
    answer(page, "Discard changes")
    expect(page.locator("#details")).to_be_hidden()


def test_escape_empties_the_search(page):
    close_card(page)
    page.locator("#search").fill("b")
    page.keyboard.press("Escape")
    expect(page.locator("#search")).to_have_value("")
    expect(page.locator("#cards .card")).to_have_count(2)


def test_an_open_card_stays_open_on_the_way_back(page):
    button(page, "About", "#tabs").click()
    page.keyboard.press("Escape")
    button(page, "Models", "#tabs").click()
    expect(page.locator("#title")).to_have_text("A")
    expect(page.locator("#details")).to_be_visible()


def test_two_files_one_card(page, web):
    change(web, lambda d: d["models"]["b"].update(title="A", current="First"))
    expect(page.locator("#cards .card")).to_have_count(1)
    expect(card(page, "A").locator(".part")).to_have_count(2)
    expect(card(page, "A").locator(".tag")).to_have_text("new")  # a has never run
    expect(page.locator("#files button")).to_have_count(2)
    Path(web.app.store.data["models"]["a"]["file"]).unlink()
    page.reload()
    expect(card(page, "A")).not_to_contain_text("file missing")  # the other file is there
    open_card(page, "A")
    expect(page.locator("#path")).to_contain_text("b.fake")


def test_marks_on_a_card(page, web):
    expect(card(page, "A").locator(".marks")).to_have_text("LLM")
    change(web, lambda d: (d["models"]["a"].update(thinking=True), d["models"]["a"]["companions"].update(mmproj=d["models"]["b"]["file"])))
    expect(card(page, "A").locator(".marks")).to_have_text("VLM · images · thinking")
    web.app.pi.file.parent.mkdir()
    button(page, "Add to Pi", "#harnesses").click()
    expect(card(page, "A").locator(".marks")).to_have_text("VLM · images · thinking · in Pi")


def test_a_folder_that_is_not_connected(page, web, tmp_path):
    drive = tmp_path / "drive"
    drive.mkdir()
    Path(web.app.store.data["models"]["b"]["file"]).rename(drive / "b.fake")

    def moved(d):
        d["modelDirectories"].append(str(drive))
        d["models"]["b"].update(file=f"{drive}/b.fake", current="First")
    change(web, moved)
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    drive.rename(tmp_path / "unplugged")
    page.reload()
    expect(card(page, "B").locator(".tag")).to_have_text("not connected")
    expect(card(page, "B")).to_have_class(re.compile(r"\baway\b"))
    expect(card(page, "A")).not_to_have_class(re.compile(r"\baway\b"))
    open_card(page, "B")
    expect(page.locator("#start")).to_be_disabled()
    expect(page.locator("#hint")).to_have_text(f"Its folder isn't connected, so this model can't be loaded: {drive}")
    expect(page.locator("#files")).to_contain_text("not connected")


def test_what_nothing_opens(page, web):
    settled(Path(web.app.store.data["modelDirectories"][0]) / "voices" / "choir.safetensors")
    page.reload()
    others = page.locator("#others")
    expect(others).to_contain_text("No runtime opens these")
    expect(others.locator(".card")).to_have_text(re.compile("voices"))
    expect(others.locator("button")).to_have_count(0)
    for families in (False, True):  # the heading keeps its distance from the cards above it
        page.locator("#family").set_checked(families)
        cards, heading = page.locator("#cards").bounding_box(), others.locator(".section").bounding_box()
        assert heading["y"] - cards["y"] - cards["height"] >= 20
        assert page.locator("#cards > :first-child").bounding_box()["y"] == cards["y"]
    page.locator("#search").fill("voi")
    expect(others.locator(".card")).to_have_count(1)
    page.locator("#search").fill("a")
    expect(others).to_be_hidden()
    page.locator("#search").fill("")
    page.locator("#filtersButton").click()
    choice(page, "runtime", "fake").click()
    expect(others).to_be_hidden()
    expect(page.locator("#cards .card")).to_have_count(2)


def test_the_open_model_disappears(page, web):
    page.locator("#f-context").fill("4096")
    change(web, lambda d: d["models"]["a"].update(hidden=True))
    expect(page.locator("#details")).to_be_hidden()
    open_card(page, "B")
    expect(page.locator("#f-context")).to_have_value("2048")


def test_odd_titles(page, web):
    odd = "<img src=x onerror=alert(1)>" + "W" * 300
    change(web, lambda d: d["models"]["b"].update(title=odd))
    expect(card(page, odd).locator(".open")).to_have_text(odd)
    open_card(page, odd)
    assert page.locator("#modelsPage img").count() == 0
    for id in ("shelf", "details"):
        assert page.evaluate("id => { const e = document.getElementById(id); return e.scrollWidth <= e.clientWidth }", id), id


def test_a_narrow_window(page):
    page.set_viewport_size({"width": 420, "height": 800})
    expect(page.locator("#details")).to_be_visible()
    expect(page.locator("#shelf")).to_be_hidden()
    page.locator("#close").click()
    expect(page.locator("#shelf")).to_be_visible()
    expect(card(page, "A").locator(".open")).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth") == 420
    open_card(page, "B")
    expect(page.locator("#close")).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth") == 420


def test_a_context_that_is_only_guessed_is_not_compared(page, web):
    """With its file away, a version without a context of its own can't say what Pi would be told."""
    web.app.pi.file.parent.mkdir()
    button(page, "Add to Pi", "#harnesses").click()
    save(page, "Own context", context="")
    page.locator("#versions .ver > :first-child").last.click()
    expect(page.locator("#harnesses")).to_contain_text("matches")
    change(web, lambda d: d["models"]["a"].update(current="First"))
    Path(web.app.store.data["models"]["a"]["file"]).unlink()
    page.reload()
    open_card(page, "A")
    page.locator("#versions .ver > :first-child").first.click()
    expect(page.locator("#versions .ver > :first-child").first).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#harnesses")).not_to_contain_text("changes Pi")


# ---- Timing, and what can go wrong

def test_save_and_start_starts_what_was_saved(page, web):
    started = []
    page.route("**/api/start", lambda r: (started.append(r.request.post_data_json["version"]), r.fulfill(json={})))
    # The look after saving is slow, so the one-second look overtakes it
    page.evaluate("""() => { const real = window.fetch; let saved = false, n = 0
      window.fetch = async (url, options) => { const answer = await real(url, options)
        if (url.endsWith("/versions/update")) saved = true
        else if (saved && url.endsWith("/state") && n < 2) await new Promise(done => setTimeout(done, [1200, 1500][n++]))
        return answer } }""")
    page.locator("#f-context").fill("4096")
    page.locator("#start").click()
    wait(lambda: page.wait_for_timeout(50) or started)
    assert started == ["First"] and setup(web)["models"]["a"]["versions"][0]["settings"] == {"context": 4096}
    expect(page.locator("#f-context")).to_have_value("4096")


def test_double_click_saves_once(page, web):
    change(web, lambda d: (d["runtimes"].update(other=d["runtimes"]["fake"] | {"port": free_port()}),
                           d["models"]["a"]["versions"].append({"name": "Spare", "runtime": "other", "settings": {}})))
    page.locator("#f-context").fill("4096")
    button(page, "Save as new", "#modelsPage").click()
    button(page, "Save", "#ask").dblclick()
    expect(page.locator("#versions .ver")).to_have_count(2)
    page.wait_for_timeout(500)
    assert len(setup(web)["models"]["a"]["versions"]) == 3


def test_typed_port_stays_when_a_runtime_is_added(page, web):
    button(page, "Runtimes", "#tabs").click()
    page.locator("#r-0-port").fill("7777")
    change(web, lambda d: d["runtimes"].update({"another one": d["runtimes"]["fake"] | {"port": free_port()}}))
    expect(page.locator("#r-list")).to_contain_text("another one")
    expect(page.locator("#r-0-port")).to_have_value("7777")
    button(page, "Save", "#runtimesPage").click()
    expect(page.locator("#r-save")).to_be_disabled()
    assert setup(web)["runtimes"]["fake"]["port"] == 7777


def test_page_appears_once_the_backend_answers(browser, web):
    page, asked = browser.new_page(), []
    page.route("**/api/overview", lambda r: r.continue_() if asked else (asked.append(1), r.abort()))
    page.goto(f"http://127.0.0.1:{web.server_address[1]}/")
    expect(page.locator("#modelsPage")).to_be_visible()
    expect(page.locator("#cards .card")).to_have_count(2)
    page.close()


def test_hidden_model_has_no_open_button(harnesses, web):
    harnesses.locator("#h-all").click()
    expect(button(row(harnesses, "b"), "Open", ":scope")).to_have_count(1)
    change(web, lambda d: d["models"]["b"].update(hidden=True))
    expect(button(row(harnesses, "b"), "Open", ":scope")).to_have_count(0)
    expect(row(harnesses, "b")).to_contain_text("matches")


def test_another_copy_can_be_removed_alone(harnesses, web):
    data = json.loads(web.app.pi.file.read_text())
    data["providers"]["old"] = {"baseUrl": "http://127.0.0.1:1/v1", "models": [{"id": "a", "contextWindow": 5}]}
    put(web.app.pi.file, json.dumps(data))
    copy = harnesses.locator("#h-models tr", has_text="another copy")
    button(copy, "Remove", ":scope").click()
    expect(harnesses.locator("#askText")).to_contain_text("Only this copy")
    answer(harnesses, "Remove")
    expect(copy).to_have_count(0)
    assert in_pi(web) == ["a", "b", "ghost"]


def test_a_first_file_with_a_mistake_offers_no_restore(page, web):
    (web.app.store.state / "last-good.json").unlink()
    web.app.store.restorable = False
    put(web.app.store.path, "{ nope")
    expect(page.locator("#notice")).to_contain_text("line 1")
    expect(button(page, "Restore last good file", "#notice")).to_have_count(0)


def test_two_questions_at_once_are_both_answered(page):
    answers = page.evaluate("""async () => {
        const { ask } = await import("/app.js")
        const first = ask("One", "", [["ok", "OK"]]), second = ask("Two", "", [["ok", "OK"]])
        document.querySelector("#askButtons button").click()
        return Promise.race([Promise.all([first, second]), new Promise(done => setTimeout(done, 3000))])
    }""")
    assert answers == ["stay", "ok"]


def test_lost_default_is_shown_everywhere(page, web):
    web.app.pi.file.parent.mkdir(exist_ok=True)
    web.app.pi.file.write_text('{"providers": {"l": {"baseUrl": "http://127.0.0.1:1/v1", "models": []}}}')
    web.app.pi.see([1])
    web.app.pi.file.with_name("settings.json").write_text('{"defaultProvider": "l", "defaultModel": "a"}')
    expect(page.locator("#notice")).to_contain_text("Pi's default model, a, isn't in its provider l any more")


def titles(page):
    return page.locator("#cards .card .open").all_inner_texts()


def sections(page):
    return page.locator("#cards .section").all_inner_texts()


@pytest.fixture
def shelf(page, web):
    """Five made-up models: three birds, a tree, and one directly in the model folder."""
    folder = Path(web.app.store.data["modelDirectories"][0])
    for name in ("a", "b"):
        (folder / f"{name}.fake").unlink()
    models = {}
    for name, below, size in [("Wren 1B", "birds", 3), ("Wren 10B", "birds", 9), ("Wren 2B", "birds", 5), ("Oak 3B", "trees", 5), ("Elm 7B", "", 1)]:
        file = folder / below / (name.replace(" ", "-").lower() + ".fake")
        settled(file)
        os.truncate(file, size * 10**6)
        os.utime(file, (time.time() - 60,) * 2)
        models[file.stem] = {"title": name, "file": str(file), "companions": {}, "thinking": False, "current": "First", "versions": [
            {"name": n, "runtime": "fake", "settings": {"context": c}, "extraArguments": []} for n, c in [("First", 2048), ("Second", 8192), ("Third", 1024)]]}
    change(web, lambda d: d.update(models=models))
    page.reload()
    expect(page.locator("#cards .card")).to_have_count(5)
    return page


BY_NAME = ["Elm 7B", "Oak 3B", "Wren 1B", "Wren 2B", "Wren 10B"]


def test_sorting(shelf):
    assert titles(shelf) == BY_NAME
    expect(button(shelf, "Name", "#sort")).to_have_attribute("aria-pressed", "true")
    button(shelf, "Name", "#sort").click()
    assert titles(shelf) == BY_NAME[::-1]
    button(shelf, "Size", "#sort").click()
    assert titles(shelf) == ["Wren 10B", "Oak 3B", "Wren 2B", "Wren 1B", "Elm 7B"]
    shelf.keyboard.press("Enter")  # the button keeps the keyboard
    assert titles(shelf) == ["Elm 7B", "Wren 1B", "Oak 3B", "Wren 2B", "Wren 10B"]
    button(shelf, "Name", "#sort").click()
    assert titles(shelf) == BY_NAME


def test_by_family(shelf, web, tmp_path):
    shelf.locator("#family").check()
    assert sections(shelf) == ["birds 3", "trees 1", "No family 1"]
    assert titles(shelf) == ["Wren 1B", "Wren 2B", "Wren 10B", "Oak 3B", "Elm 7B"]
    button(shelf, "Size", "#sort").click()
    assert sections(shelf) == ["birds 3", "trees 1", "No family 1"]
    assert titles(shelf) == ["Wren 10B", "Wren 2B", "Wren 1B", "Oak 3B", "Elm 7B"]
    owl = tmp_path / "more" / "birds" / "owl.fake"
    settled(owl)
    change(web, lambda d: (d["modelDirectories"].append(str(tmp_path / "more")),
                           d["models"].update(owl={**d["models"]["wren-1b"], "title": "Owl 4B", "file": str(owl)})))
    expect(shelf.locator("#cards .section").first).to_have_text("birds 4")
    shelf.locator("#family").uncheck()
    assert sections(shelf) == []


def test_order_survives_a_reload(shelf):
    button(shelf, "Size", "#sort").click()
    button(shelf, "Size", "#sort").click()
    shelf.locator("#family").check()
    before = titles(shelf)
    shelf.reload()
    expect(shelf.locator("#cards .card")).to_have_count(5)
    assert titles(shelf) == before and before[0] == "Wren 1B"
    expect(shelf.locator("#family")).to_be_checked()
    expect(button(shelf, "Size", "#sort")).to_have_attribute("aria-pressed", "true")


@pytest.mark.parametrize("saved", ["{", "null", "[]", '"size"', '{"by": "toString", "down": true, "families": "yes"}', '{"by": 4}'])
def test_a_saved_order_that_makes_no_sense(shelf, saved):
    shelf.evaluate("s => localStorage.setItem('syncyard.cards', s)", saved)
    shelf.reload()
    expect(shelf.locator("#cards .card")).to_have_count(5)
    assert titles(shelf) == BY_NAME and sections(shelf) == []
    expect(shelf.locator("#family")).not_to_be_checked()


def test_a_browser_that_keeps_nothing(shelf):
    shelf.add_init_script("Object.defineProperty(window, 'localStorage', { get() { throw new Error('not allowed') } })")
    shelf.reload()
    expect(shelf.locator("#cards .card")).to_have_count(5)
    assert titles(shelf) == BY_NAME
    button(shelf, "Size", "#sort").click()
    shelf.locator("#family").check()
    assert titles(shelf)[0] == "Wren 10B" and len(sections(shelf)) == 3


def test_a_favorite_model(shelf, web):
    wren = card(shelf, "Wren 2B")
    expect(wren.locator(".fav, .star")).to_have_count(0)
    expect(wren.locator("button")).to_have_count(1)
    open_card(shelf, "Wren 2B")
    star = shelf.locator("#star")
    expect(star).to_have_attribute("aria-pressed", "false")
    star.click()
    expect(wren.locator(".fav")).to_be_visible()
    expect(star).to_have_attribute("aria-pressed", "true")
    expect(shelf.locator("#cards .fav")).to_have_count(1)
    assert setup(web)["models"]["wren-2b"]["favorite"] is True
    star.click()
    expect(wren.locator(".fav")).to_have_count(0)
    expect(wren.locator("button")).to_have_count(1)
    assert "favorite" not in setup(web)["models"]["wren-2b"]


def test_one_starred_file_is_enough(shelf, web):
    change(web, lambda d: (d["models"]["wren-10b"].update(title="Wren 2B", favorite=True)))
    expect(card(shelf, "Wren 2B").locator(".fav")).to_be_visible()
    open_card(shelf, "Wren 2B")
    expect(shelf.locator("#star")).to_have_attribute("aria-pressed", "true")
    shelf.locator("#star").click()
    expect(card(shelf, "Wren 2B").locator(".fav")).to_have_count(0)


def test_a_favorite_version(shelf, web):
    open_card(shelf, "Oak 3B")
    versions = shelf.locator("#versions .ver")
    assert versions.locator("strong").all_inner_texts() == ["Third", "Second", "First"]
    star = shelf.get_by_label("Favorite version First", exact=True)
    star.click()
    expect(star).to_have_attribute("aria-pressed", "true")
    expect(star).to_be_focused()
    assert versions.locator("strong").all_inner_texts() == ["First", "Third", "Second"]
    expect(versions.nth(0)).to_contain_text("v1")
    expect(versions.nth(1)).to_contain_text("v3")
    expect(versions.nth(1)).to_contain_text("Context: 8,192 → 1,024")
    expect(versions.nth(2)).to_contain_text("Context: 2,048 → 8,192")
    assert [v.get("favorite") for v in setup(web)["models"]["oak-3b"]["versions"]] == [True, None, None]
    shelf.get_by_label("Favorite version Third", exact=True).click()
    favorites = card(shelf, "Oak 3B").locator("button.favv")
    expect(favorites).to_have_count(2)
    expect(card(shelf, "Oak 3B").locator(".fav")).to_have_count(0)
    close_card(shelf)
    favorites.filter(has_text="Third").click()
    expect(shelf.locator("#f-context")).to_have_value("1024")
    shelf.locator("#f-context").fill("4096")
    first = versions.filter(has_text="First").locator(":scope > :first-child")
    first.click()
    answer(shelf, "Keep editing")
    expect(shelf.locator("#f-context")).to_have_value("4096")
    first.click()
    answer(shelf, "Discard changes")
    expect(shelf.locator("#f-context")).to_have_value("2048")
    shelf.locator("#close").click()
    favorites.filter(has_text="Third").click()
    expect(shelf.locator("#f-context")).to_have_value("1024")


def test_only_favorites(shelf, web):
    settled(Path(web.app.store.data["modelDirectories"][0]) / "voices" / "choir.safetensors")
    shelf.reload()
    expect(shelf.locator("#others")).to_be_visible()
    shelf.locator("#favorites").click()
    expect(shelf.locator("#favorites")).to_have_attribute("aria-pressed", "true")
    expect(shelf.locator("#cards")).to_have_text("No favorites yet. Open a model and star it, or one of its versions, to keep it here.")
    expect(shelf.locator("#others")).to_be_hidden()
    change(web, lambda d: (d["models"]["wren-1b"].update(favorite=True), d["models"]["oak-3b"]["versions"][1].update(favorite=True)))
    expect(shelf.locator("#cards .card")).to_have_count(2)
    assert titles(shelf) == ["Oak 3B", "Wren 1B"]
    shelf.locator("#search").fill("elm")
    expect(shelf.locator("#cards")).to_have_text("No model matches.")
    shelf.locator("#search").fill("")
    shelf.locator("#favorites").click()
    expect(shelf.locator("#cards .card")).to_have_count(5)
    expect(shelf.locator("#others")).to_be_visible()


def test_a_star_leaves_typing_alone(shelf, web):
    open_card(shelf, "Oak 3B")
    before = setup(web)["models"]["oak-3b"]["versions"]
    shelf.locator("#f-context").fill("4096")
    shelf.locator("#star").click()
    expect(card(shelf, "Oak 3B").locator(".fav")).to_be_visible()
    expect(shelf.locator("#f-context")).to_have_value("4096")
    expect(shelf.locator("#save")).to_be_enabled()
    assert setup(web)["models"]["oak-3b"]["versions"] == before


@pytest.fixture
def hub(shelf, web):
    """A Hugging Face that knows three of the five models."""
    folder = Path(web.app.store.data["modelDirectories"][0])
    with FakeHub() as hub:
        for below, file, name, likes, revision in [("birds", "wren-1b.fake", "right/Wren-1B", 1234, "a" * 40), ("birds", "wren-2b.fake", "right/Wren-2B", 56, "b" * 40),
                                                   ("trees", "oak-3b.fake", "right/Oak-3B", 7890, "c" * 40)]:
            downloaded(folder / below, file, revision)
            hub.pages[name] = hub_page(likes, [file], [revision])
        web.app.ratings.hub = hub.url
        yield hub


def check_ratings(page, says="Checked today, 3 of 5 found"):
    page.locator("#refresh").click()
    expect(page.locator("#checked")).to_have_text(says)
    expect(page.locator("#refresh")).to_be_enabled()


def test_refresh_ratings(shelf, web, hub):
    hub.gate = threading.Event()
    expect(shelf.locator("#checked")).to_have_text("Never checked")
    expect(shelf.locator("#cards .heart")).to_have_count(0)
    assert hub.asked == []  # only the button makes it go online
    shelf.locator("#refresh").click()
    expect(shelf.locator("#checked")).to_have_text(re.compile("^Checking [1-5] of 5$"))
    expect(shelf.locator("#refresh")).to_be_disabled()
    hub.gate.set()
    expect(shelf.locator("#checked")).to_have_text("Checked today, 3 of 5 found")
    expect(shelf.locator("#refresh")).to_be_enabled()
    expect(card(shelf, "Wren 1B").locator(".heart")).to_have_text("♥ 1,234")
    expect(card(shelf, "Elm 7B").locator(".heart")).to_have_count(0)
    shelf.reload()
    expect(card(shelf, "Wren 1B").locator(".heart")).to_have_text("♥ 1,234")
    web.app.ratings._checked = time.mktime((2026, 1, 27, 12, 0, 0, 0, 0, -1))
    expect(shelf.locator("#checked")).to_have_text(re.compile("^Checked 27 Jan( 2026)?, 3 of 5 found$"))


def test_the_rating_of_an_open_model(shelf, hub):
    check_ratings(shelf)
    open_card(shelf, "Wren 1B")
    expect(shelf.locator("#rating")).to_have_text("♥ 1,234 on right/Wren-1B")
    link = shelf.locator("#rating a")
    expect(link).to_have_attribute("href", "https://huggingface.co/right/Wren-1B")
    expect(link).to_have_attribute("target", "_blank")
    expect(link).to_have_attribute("rel", "noopener noreferrer")
    open_card(shelf, "Elm 7B")
    expect(shelf.locator("#rating")).to_have_text("No rating: its Hugging Face page isn't known")


def test_a_card_shows_the_higher_rating(shelf, web, hub):
    change(web, lambda d: d["models"]["wren-2b"].update(title="Wren 1B"))
    expect(shelf.locator("#cards .card")).to_have_count(4)
    check_ratings(shelf)
    expect(card(shelf, "Wren 1B").locator(".heart")).to_have_text("♥ 1,234")
    open_card(shelf, "Wren 1B")
    shelf.locator("#files button").last.click()
    expect(shelf.locator("#rating")).to_have_text("♥ 56 on right/Wren-2B")


def test_sort_by_rating(shelf, hub):
    check_ratings(shelf)
    button(shelf, "Rating", "#sort").click()
    assert titles(shelf) == ["Oak 3B", "Wren 1B", "Wren 2B", "Elm 7B", "Wren 10B"]
    button(shelf, "Rating", "#sort").click()
    assert titles(shelf) == ["Wren 2B", "Wren 1B", "Oak 3B", "Elm 7B", "Wren 10B"]
    shelf.reload()
    expect(shelf.locator("#cards .card")).to_have_count(5)
    assert titles(shelf) == ["Wren 2B", "Wren 1B", "Oak 3B", "Elm 7B", "Wren 10B"]


def test_ratings_stay_when_hugging_face_refuses(shelf, web, hub):
    check_ratings(shelf)
    hub.status, hub.pages["right/Wren-1B"]["likes"] = 429, 1
    shelf.locator("#refresh").click()
    error = wait(lambda: web.app.ratings.progress()["error"])
    expect(shelf.locator("#checked")).to_have_text(error)
    expect(shelf.locator("#refresh")).to_be_enabled()
    expect(card(shelf, "Wren 1B").locator(".heart")).to_have_text("♥ 1,234")


def test_ratings_leave_typing_alone(shelf, hub):
    open_card(shelf, "Wren 1B")
    shelf.locator("#f-context").fill("4096")
    shelf.locator("#refresh").dispatch_event("click")  # it was pressed before the card was opened
    expect(shelf.locator("#rating")).to_contain_text("1,234")
    expect(shelf.locator("#f-context")).to_have_value("4096")
    expect(shelf.locator("#save")).to_be_enabled()


def test_refresh_pressed_twice(shelf, hub):
    shelf.locator("#refresh").dblclick()
    expect(shelf.locator("#checked")).to_have_text("Checked today, 3 of 5 found")
    expect(shelf.locator("#ask")).to_be_hidden()


# ---- Model folders

def folders(page):
    close_card(page)
    page.locator("#found").click()
    expect(page.locator("#folders")).to_be_visible()
    return page.locator("#fo-list > *")


def test_folders(page, web, tmp_path):
    folder = Path(web.app.store.data["modelDirectories"][0])
    for file in ("a.fake", "b.fake", "voices/choir.safetensors"):
        settled(folder / file)
    (folder / "late.fake").touch()  # still arriving
    change(web, lambda d: d["modelDirectories"].append(str(tmp_path / "gone")))
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    page.reload()
    expect(page.locator("#others")).to_be_visible()
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    rows = folders(page)
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text(str(folder))
    expect(rows.first).to_contain_text("2 models")
    expect(rows.last).to_contain_text("The model folder can't be read")
    expect(page.locator("#fo-more")).to_have_text("1 file is still arriving. No runtime opens 1 file.")
    page.keyboard.press("Escape")
    expect(page.locator("#folders")).to_be_hidden()
    expect(page.locator("#details")).to_be_hidden()  # as after the reload


def test_add_a_folder(page, tmp_path):
    settled(tmp_path / "more" / "owl.fake")
    rows = folders(page)
    expect(page.locator("#folders h2")).to_have_text("Model folders")
    add_folder(page, tmp_path / "nope")
    expect(page.locator("#fo-error")).to_contain_text("isn't a folder")
    expect(page.locator("#fo-path")).to_have_value(str(tmp_path / "nope"))
    expect(rows).to_have_count(1)
    add_folder(page, tmp_path / "more")
    expect(rows).to_have_count(2)
    expect(page.locator("#fo-error")).to_be_hidden()
    button(page, "Done", "#folders").click()
    expect(card(page, "owl")).to_be_visible()


def test_change_a_folder(page, web, tmp_path):
    old, new = tmp_path / "models", tmp_path / "moved"
    before = setup(web)["models"]["a"]["versions"]
    rows = folders(page)
    button(page, "Change", "#fo-list").click()
    expect(page.locator("#askInput")).to_have_value(str(old))
    page.locator("#askInput").fill(str(new))
    answer(page, "Change")
    expect(page.locator("#askText")).to_contain_text("isn't a folder")
    expect(page.locator("#askInput")).to_have_value(str(new))
    answer(page, "Cancel")
    expect(page.locator("#folders")).to_be_visible()
    assert setup(web)["modelDirectories"] == [str(old)]
    old.rename(new)
    web.app.rescan()
    expect(rows.first).to_contain_text("can't be read")
    expect(card(page, "A").locator(".tag")).to_have_text("not connected")
    button(page, "Change", "#fo-list").click()
    page.locator("#askInput").fill(str(new))
    answer(page, "Change")
    expect(rows.first).to_contain_text(str(new))
    expect(rows.first).to_contain_text("2 models")
    expect(card(page, "A").locator(".tag")).to_have_text("new")
    assert setup(web)["models"]["a"]["versions"] == before


def test_remove_a_folder(page, web, tmp_path):
    settled(tmp_path / "more" / "owl.fake")
    before = setup(web)["models"]
    rows = folders(page)
    add_folder(page, tmp_path / "more")
    expect(rows).to_have_count(2)
    remove = page.locator("#fo-list").get_by_role("button", name="Remove", exact=True).first
    remove.click()
    expect(page.locator("#askText")).to_contain_text("Its cards leave this page. Their versions and what Pi has stay, and the cards come back when you add the "
                                                     "folder again. Nothing on disk is touched.")
    expect(page.locator("#askText")).to_contain_text(str(tmp_path / "models"))
    answer(page, "Cancel")
    expect(rows).to_have_count(2)
    remove.click()
    answer(page, "Remove")
    expect(rows).to_have_count(1)
    button(page, "Done", "#folders").click()
    expect(page.locator("#cards .card")).to_have_count(1)
    expect(card(page, "owl")).to_be_visible()
    assert {name: setup(web)["models"][name] for name in before} == before
    assert (tmp_path / "models" / "a.fake").exists()


def test_notices_about_folders_hide_nothing(page, web, tmp_path):
    change(web, lambda d: d["modelDirectories"].append(str(tmp_path / "gone")))
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    web.app._notice = "Something else to know."
    page.reload()
    notice = page.locator("#notice")
    expect(notice).to_contain_text(f"{tmp_path}/gone: The model folder can't be read")
    expect(notice).to_contain_text("Something else to know.")
    button(page, "About", "#tabs").click()
    button(page, "Folders", "#notice").click()
    expect(page.locator("#fo-list > *")).to_have_count(2)


def test_refresh_the_folders(page, web, tmp_path):
    drive = tmp_path / "drive"
    drive.mkdir()
    drives.EXPECTED.write_text(f"UUID=1 {drive} ext4 nofail 0 2\n")
    change(web, lambda d: d["modelDirectories"].append(str(drive)))
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    rows, done = folders(page), page.locator("#fo-read")
    refresh = button(page, "Refresh", "#folders")
    expect(done).to_be_empty()
    page.locator("#fo-path").fill("/half/typed")
    refresh.click()
    expect(done).to_have_text(re.compile(r"^Read at \d\d:\d\d:\d\d$"))
    expect(refresh).to_be_focused()
    expect(rows.last.locator(".bad")).to_have_text(f"Its drive isn't mounted: {drive}")
    expect(rows.first).to_contain_text("2 models")
    expect(rows.first).not_to_contain_text("mounted")
    settled(drive / "owl.fake")
    drives.MOUNTS.write_text(f"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n2 1 8:2 / {drive} rw - ext4 /dev/sdb1 rw\n")
    refresh.click()
    expect(rows.last).to_contain_text(f"1 model · mounted at {drive}")
    expect(rows.last.locator(".bad")).to_have_count(0)
    expect(page.locator("#fo-path")).to_have_value("/half/typed")
    button(page, "Remove", "#fo-list").last.focus()
    page.keyboard.press("Escape")
    folders(page)
    expect(done).to_be_empty()  # it was about the last time


def test_refresh_the_folders_without_syncyard(page, web):
    folders(page)
    page.route("**/api/rescan", lambda route: route.abort())
    button(page, "Refresh", "#folders").click()
    expect(page.locator("#fo-read")).to_have_text("Syncyard isn't answering. Its service may have stopped.")


def test_a_drive_that_comes_back_while_the_folders_are_open(page, web, tmp_path):
    drive = tmp_path / "drive"
    change(web, lambda d: d["modelDirectories"].append(str(drive)))
    expect(page.locator("#found")).to_have_text("2 models in 2 folders")
    page.reload()
    rows = folders(page)
    expect(rows.last).to_contain_text("can't be read")
    page.locator("#fo-path").fill("/half/typed")
    settled(drive / "owl.fake")
    web.app.rescan()
    expect(rows.last).to_contain_text("1 model")
    expect(page.locator("#fo-path")).to_have_value("/half/typed")


# ---- Filters

@pytest.fixture
def typed(shelf, web):
    """The five models made different in every way a filter looks at, and a folder of voices that nothing opens.

    Elm 7B    LLM  1 MB   tools                     new
    Oak 3B    LLM  30 GB  tools  thinking
    Wren 1B   VLM  3 MB   tools  thinking  images        in Pi
    Wren 2B   ASR  5 MB
    Wren 10B  VLM  10 GB  tools
    """
    folder = Path(web.app.store.data["modelDirectories"][0])
    for file, size in [(folder / "birds" / "wren-10b.fake", 10 * 10**9), (folder / "trees" / "oak-3b.fake", 30 * 10**9), (folder / "voices" / "kokoro.safetensors", 2 * 10**6)]:
        settled(file)
        os.truncate(file, size)  # a hole, not that much of the disk
        os.utime(file, (time.time() - 60,) * 2)

    def different(d):
        m = d["models"]
        m["wren-1b"].update(type="vlm", thinking=True, companions={"mmproj": m["elm-7b"]["file"]})
        m["wren-2b"].update(type="asr")
        m["wren-10b"].update(type="vlm")
        m["oak-3b"].update(thinking=True)
        del m["elm-7b"]["current"]
    change(web, different)
    web.app.pi.file.parent.mkdir()
    web.app.pi.file.write_text('{"providers": {}}')
    wait(lambda: "type" in web.app.store.data["models"]["wren-2b"])
    web.app.harness_put("wren-1b")
    shelf.reload()
    expect(shelf.locator("#cards .card")).to_have_count(5)
    expect(shelf.locator("#others .card")).to_have_count(1)
    expect(card(shelf, "Wren 1B").locator(".marks")).to_contain_text("in Pi")
    shelf.locator("#filtersButton").click()
    return shelf


def counts(page, row):
    """What each choice of a row would show, by its key. A choice that can't be pressed has its number in brackets."""
    return page.locator(f"#flt-{row} button").evaluate_all(
        "all => Object.fromEntries(all.map(b => [b.dataset.choice, b.disabled ? `(${b.querySelector('.n').textContent})` : b.querySelector('.n').textContent]))")


def test_the_filters_open_and_close(shelf):
    panel, opener = shelf.locator("#filters"), shelf.locator("#filtersButton")
    expect(panel).to_be_hidden()
    expect(shelf.locator("#active")).to_be_hidden()
    expect(opener).to_have_text("Filters")
    expect(opener).to_have_attribute("aria-expanded", "false")
    opener.click()
    expect(panel).to_be_visible()
    expect(opener).to_have_attribute("aria-expanded", "true")
    expect(opener).to_be_focused()
    assert panel.locator(".seg").evaluate_all("rows => rows.map(r => r.id + ' ' + r.getAttribute('aria-label'))") == [
        "flt-type Type", "flt-runtime Runtime", "flt-can Can do", "flt-size Size", "flt-context Context", "flt-status Status", "flt-folder Folder", "flt-pi In Pi"]
    assert shelf.locator("#flt-type .l").all_inner_texts() == ["LLM", "VLM", "ASR", "CLIP", "OCR", "TTS", "Embedding", "Image generation"]
    assert shelf.locator("#flt-can .l").all_inner_texts() == ["Images", "Thinking", "Tools"]
    assert shelf.locator("#flt-size .l").all_inner_texts() == ["Up to 8 GB", "8–24 GB", "Over 24 GB"]
    assert shelf.locator("#flt-context .l").all_inner_texts() == ["32K+", "128K+", "256K+"]
    assert shelf.locator("#flt-status .l").all_inner_texts() == ["Loadable", "No runtime", "New", "Not connected"]
    assert shelf.locator("#flt-pi .l").all_inner_texts() == ["In Pi", "Not in Pi"]
    assert shelf.locator("#flt-runtime .l").all_inner_texts() == ["fake"]
    assert shelf.locator("#flt-folder .l").all_inner_texts() == setup_folders(shelf)
    opener.click()
    expect(panel).to_be_hidden()
    assert shelf.locator("#filter").count() == 0  # the old row of runtimes


def setup_folders(page):
    return page.evaluate("fetch('/api/overview').then(r => r.json()).then(d => d.modelDirectories.map(f => f.path))")


def test_a_type_narrows_the_cards_and_a_second_one_widens_them(typed):
    asr = choice(typed, "type", "asr")
    asr.click()
    assert titles(typed) == ["Wren 2B"]
    expect(asr).to_have_attribute("aria-pressed", "true")
    expect(asr).to_be_focused()
    expect(typed.locator("#filtersButton")).to_have_text("Filters · 1")
    expect(typed.locator("#others")).to_be_hidden()
    choice(typed, "type", "llm").click()
    assert titles(typed) == ["Elm 7B", "Oak 3B", "Wren 2B"]
    expect(typed.locator("#filtersButton")).to_have_text("Filters · 2")
    asr.click()
    assert titles(typed) == ["Elm 7B", "Oak 3B"]
    expect(asr).to_have_attribute("aria-pressed", "false")


def test_rows_narrow_each_other(typed):
    choice(typed, "type", "vlm").click()
    assert titles(typed) == ["Wren 1B", "Wren 10B"]
    choice(typed, "size", "medium").click()
    assert titles(typed) == ["Wren 10B"]
    choice(typed, "size", "small").click()
    assert titles(typed) == ["Wren 1B", "Wren 10B"]
    choice(typed, "pi", "yes").click()
    assert titles(typed) == ["Wren 1B"]


def test_can_do_needs_everything_pressed(typed):
    choice(typed, "can", "thinking").click()
    assert titles(typed) == ["Oak 3B", "Wren 1B"]
    choice(typed, "can", "tools").click()
    assert titles(typed) == ["Oak 3B", "Wren 1B"]
    choice(typed, "can", "images").click()
    assert titles(typed) == ["Wren 1B"]
    choice(typed, "can", "thinking").click()
    choice(typed, "can", "images").click()
    assert titles(typed) == ["Elm 7B", "Oak 3B", "Wren 1B", "Wren 10B"]


def test_sizes_status_and_pi(typed):
    choice(typed, "size", "large").click()
    assert titles(typed) == ["Oak 3B"]
    choice(typed, "size", "large").click()
    choice(typed, "status", "new").click()
    assert titles(typed) == ["Elm 7B"]
    choice(typed, "status", "new").click()
    choice(typed, "pi", "no").click()
    assert titles(typed) == ["Elm 7B", "Oak 3B", "Wren 2B", "Wren 10B"]


def test_each_choice_says_how_many_it_would_show(typed):
    assert counts(typed, "type") == {"llm": "2", "vlm": "2", "asr": "1", "clip": "(0)", "ocr": "(0)", "tts": "1", "embedding": "(0)", "image": "(0)"}
    assert counts(typed, "size") == {"small": "4", "medium": "1", "large": "1"}  # the voices are small too
    assert counts(typed, "can") == {"images": "1", "thinking": "2", "tools": "4"}
    assert counts(typed, "status") == {"loadable": "5", "none": "1", "new": "1", "away": "(0)"}
    assert counts(typed, "pi") == {"yes": "1", "no": "4"}
    assert counts(typed, "runtime") == {"fake": "5"}
    choice(typed, "size", "small").click()
    assert counts(typed, "type") == {"llm": "1", "vlm": "1", "asr": "1", "clip": "(0)", "ocr": "(0)", "tts": "1", "embedding": "(0)", "image": "(0)"}
    assert counts(typed, "size") == {"small": "4", "medium": "1", "large": "1"}  # its own row doesn't narrow it
    choice(typed, "type", "vlm").click()
    assert counts(typed, "size") == {"small": "1", "medium": "1", "large": "(0)"}
    choice(typed, "can", "thinking").click()
    assert counts(typed, "can") == {"images": "1", "thinking": "1", "tools": "1"}  # what is left with that one pressed as well
    typed.locator("#search").fill("zebra")
    assert counts(typed, "pi") == {"yes": "(0)", "no": "(0)"}


def test_a_pressed_choice_that_shows_nothing_can_be_released(typed, web):
    asr = choice(typed, "type", "asr")
    asr.click()
    change(web, lambda d: d["models"]["wren-2b"].update(type="llm"))
    expect(typed.locator("#cards")).to_have_text("No model matches.")
    expect(asr).to_be_enabled()
    expect(asr.locator(".n")).to_have_text("0")
    asr.click()
    expect(typed.locator("#cards .card")).to_have_count(5)
    expect(asr).to_be_disabled()


def test_pressed_choices_are_listed_and_can_be_removed_there(typed):
    choice(typed, "type", "vlm").click()
    choice(typed, "size", "small").click()
    active = typed.locator("#active")
    expect(active).to_be_visible()
    assert active.locator(".chip").all_inner_texts() == ["VLM ✕", "Up to 8 GB ✕"]
    typed.locator("#filtersButton").click()
    expect(typed.locator("#filters")).to_be_hidden()
    expect(active).to_be_visible()  # also with the rows put away
    assert titles(typed) == ["Wren 1B"]
    active.get_by_role("button", name="Remove filter VLM", exact=True).click()
    assert titles(typed) == ["Elm 7B", "Wren 1B", "Wren 2B"]
    expect(typed.locator("#filtersButton")).to_have_text("Filters · 1")
    choice_after = active.locator(".chip")
    expect(choice_after).to_have_text(["Up to 8 GB ✕"])
    typed.locator("#clear").click()
    expect(active).to_be_hidden()
    expect(typed.locator("#cards .card")).to_have_count(5)
    expect(typed.locator("#filtersButton")).to_have_text("Filters")
    expect(typed.locator("#filtersButton")).to_be_focused()


def test_what_nothing_opens_follows_the_filters_it_knows(typed):
    others = typed.locator("#others")
    expect(others.locator(".card")).to_contain_text("TTS")
    choice(typed, "type", "tts").click()
    expect(others.locator(".card")).to_have_count(1)
    expect(typed.locator("#cards")).to_have_text("")  # nothing about no model matching, right above one that does
    choice(typed, "size", "small").click()
    choice(typed, "folder", setup_folders(typed)[0]).click()
    choice(typed, "status", "none").click()
    expect(others.locator(".card")).to_have_count(1)
    choice(typed, "size", "small").click()
    assert counts(typed, "size")["large"] == "(0)"  # what would show nothing can't be pressed
    typed.locator("#search").fill("zzz")  # so only something else brings a pressed choice to nothing
    expect(others).to_be_hidden()
    expect(typed.locator("#cards")).to_have_text("No model matches.")
    typed.locator("#search").fill("")
    typed.locator("#clear").click()
    choice(typed, "status", "none").click()
    expect(others.locator(".card")).to_have_count(1)
    expect(typed.locator("#cards .card")).to_have_count(0)
    choice(typed, "status", "new").click()
    assert titles(typed) == ["Elm 7B"]
    expect(others.locator(".card")).to_have_count(1)
    typed.locator("#clear").click()
    for row, key in [("pi", "no"), ("can", "tools"), ("runtime", "fake"), ("status", "loadable")]:  # what only a model with a runtime can answer
        choice(typed, row, key).click()
        expect(others).to_be_hidden()
        choice(typed, row, key).click()
        expect(others).to_be_visible()


def test_the_context_row(typed, web):
    folder = Path(web.app.store.data["modelDirectories"][0])
    change(web, lambda d: d["runtimes"]["fake"]["opens"].append("*.gguf"))
    for name, context in [("long", 262144), ("mid", 131072), ("short", 8192)]:
        gguf(folder / f"{name}.gguf", **MODEL | {"q.context_length": context})
        os.utime(folder / f"{name}.gguf", (time.time() - 60,) * 2)  # long since arrived
    wait(lambda: "*.gguf" in web.app.store.data["runtimes"]["fake"]["opens"])
    web.app.rescan()
    typed.reload()
    expect(typed.locator("#cards .card")).to_have_count(8)
    typed.locator("#filtersButton").click()
    assert counts(typed, "context") == {"32": "2", "128": "2", "256": "1"}
    choice(typed, "context", "128").click()
    assert titles(typed) == ["long", "mid"]
    choice(typed, "context", "256").click()
    assert titles(typed) == ["long", "mid"]
    choice(typed, "context", "128").click()
    assert titles(typed) == ["long"]


def test_a_runtime_that_leaves_the_setup_file_is_no_longer_pressed(typed, web):
    def add(d):
        d["runtimes"]["spare"] = d["runtimes"]["fake"] | {"port": free_port(), "opens": ["*.spare"]}
        d["models"]["wren-2b"]["versions"].append({"name": "Spare", "runtime": "spare", "settings": {}})
    change(web, add)
    spare = choice(typed, "runtime", "spare")
    spare.click()
    assert titles(typed) == ["Wren 2B"]
    expect(typed.locator("#active .chip")).to_have_text(["spare ✕"])

    def remove(d):
        d["models"]["wren-2b"]["versions"].pop()
        del d["runtimes"]["spare"]
    change(web, remove)
    expect(typed.locator("#cards .card")).to_have_count(5)
    expect(typed.locator("#active")).to_be_hidden()
    expect(typed.locator("#filtersButton")).to_have_text("Filters")
    expect(spare).to_have_count(0)


def test_a_card_whose_files_differ_in_type(typed, web):
    change(web, lambda d: d["models"]["wren-2b"].update(title="Wren 1B"))
    expect(typed.locator("#cards .card")).to_have_count(4)
    expect(card(typed, "Wren 1B").locator(".marks")).to_have_text("VLM / ASR · images · thinking · in Pi")
    choice(typed, "type", "asr").click()
    assert titles(typed) == ["Wren 1B"]
    card(typed, "Wren 1B").locator(".open").click()  # it opens the file that fits
    expect(typed.locator("#path")).to_contain_text("wren-2b.fake")
    typed.locator("#close").click()
    choice(typed, "type", "asr").click()
    choice(typed, "type", "vlm").click()
    assert titles(typed) == ["Wren 1B", "Wren 10B"]
    choice(typed, "pi", "yes").click()
    assert titles(typed) == ["Wren 1B"]
    assert counts(typed, "type")["asr"] == "(0)"  # the file in Pi isn't the one for speech


def test_marks_begin_with_the_type(typed, web):
    expect(card(typed, "Wren 1B").locator(".marks")).to_have_text("VLM · images · thinking · in Pi")
    expect(card(typed, "Wren 2B").locator(".marks")).to_have_text("ASR")
    expect(card(typed, "Oak 3B").locator(".marks")).to_have_text("LLM · thinking")


def test_a_speech_model_with_a_file_that_hears_does_not_see_images(typed, web):
    change(web, lambda d: d["models"]["wren-2b"].update(companions={"mmproj": d["models"]["elm-7b"]["file"]}))
    expect(card(typed, "Wren 1B").locator(".marks")).to_contain_text("images")
    expect(card(typed, "Wren 2B").locator(".marks")).to_have_text("ASR")
    assert counts(typed, "can")["images"] == "1"


def test_a_speech_model_does_not_think(typed, web):
    change(web, lambda d: d["models"]["wren-2b"].update(thinking=True))  # as a file without a template is first written down
    change(web, lambda d: d["models"]["wren-2b"].update(title="Lark 2B"))
    expect(card(typed, "Lark 2B").locator(".marks")).to_have_text("ASR")
    assert counts(typed, "can")["thinking"] == "2"
    choice(typed, "can", "thinking").click()
    assert titles(typed) == ["Oak 3B", "Wren 1B"]


def test_clear_all_keeps_the_keyboard_through_a_change(typed, web):
    choice(typed, "type", "asr").click()
    typed.locator("#clear").focus()
    change(web, lambda d: d["models"]["wren-2b"].update(title="Lark 2B"))
    expect(card(typed, "Lark 2B")).to_be_visible()
    expect(typed.locator("#clear")).to_be_focused()


def test_the_folder_row_and_what_is_not_connected(typed, web, tmp_path):
    drive = tmp_path / "drive"
    drive.mkdir()
    Path(web.app.store.data["models"]["oak-3b"]["file"]).rename(drive / "oak-3b.fake")

    def moved(d):
        d["modelDirectories"].append(str(drive))
        d["models"]["oak-3b"].update(file=f"{drive}/oak-3b.fake")
    change(web, moved)
    expect(typed.locator("#found")).to_have_text("5 models in 2 folders")
    first = setup_folders(typed)[0]
    assert counts(typed, "folder") == {first: "5", str(drive): "1"}  # with the voices
    choice(typed, "folder", str(drive)).click()
    assert titles(typed) == ["Oak 3B"]
    choice(typed, "folder", first).click()
    assert titles(typed) == BY_NAME
    typed.locator("#clear").click()
    drive.rename(tmp_path / "unplugged")
    Path(web.app.store.data["models"]["elm-7b"]["file"]).unlink()  # gone, from a folder that is there
    typed.reload()
    expect(card(typed, "Oak 3B").locator(".tag")).to_have_text("not connected")
    typed.locator("#filtersButton").click()
    assert counts(typed, "status") == {"loadable": "3", "none": "1", "new": "1", "away": "1"}
    choice(typed, "status", "away").click()
    assert titles(typed) == ["Oak 3B"]
    choice(typed, "status", "away").click()
    choice(typed, "status", "loadable").click()
    assert titles(typed) == ["Wren 1B", "Wren 2B", "Wren 10B"]


def test_choices_stay_through_a_change_but_not_a_reload(typed, web):
    choice(typed, "type", "asr").click()
    change(web, lambda d: d["models"]["wren-2b"].update(title="Lark 2B"))
    expect(card(typed, "Lark 2B")).to_be_visible()
    assert titles(typed) == ["Lark 2B"]
    expect(choice(typed, "type", "asr")).to_have_attribute("aria-pressed", "true")
    expect(typed.locator("#filters")).to_be_visible()
    typed.reload()
    expect(typed.locator("#cards .card")).to_have_count(5)
    expect(typed.locator("#filtersButton")).to_have_text("Filters")
    expect(typed.locator("#filters")).to_be_hidden()


def test_filters_with_favorites_and_search(typed, web):
    change(web, lambda d: d["models"]["wren-10b"].update(favorite=True))
    expect(card(typed, "Wren 10B").locator(".fav")).to_be_visible()
    choice(typed, "type", "vlm").click()
    typed.locator("#favorites").click()
    assert titles(typed) == ["Wren 10B"]
    assert counts(typed, "type") == {"llm": "(0)", "vlm": "1", "asr": "(0)", "clip": "(0)", "ocr": "(0)", "tts": "(0)", "embedding": "(0)", "image": "(0)"}
    typed.locator("#favorites").click()
    typed.locator("#search").fill("1b")
    assert titles(typed) == ["Wren 1B"]


def test_the_filters_fit_a_narrow_window(typed):
    typed.set_viewport_size({"width": 420, "height": 800})
    expect(typed.locator("#filters")).to_be_visible()
    choice(typed, "type", "vlm").click()
    assert typed.evaluate("document.documentElement.scrollWidth") == 420
