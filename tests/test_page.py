"""The page in a real browser, against a real backend with the fake runtime."""
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import FAKE_SERVER, free_port, put, wait
from playwright.sync_api import Error, expect, sync_playwright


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
    page.on("pageerror", lambda e: wrong.append(str(e)))
    page.on("console", lambda m: wrong.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.goto(f"http://127.0.0.1:{web.server_address[1]}/")
    expect(page.locator("#title")).to_have_text("A")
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


def answer(page, name):
    button(page, name, "#ask").click()


def save(page, name="", **values):
    for key, value in values.items():
        field = page.locator(f"#f-{key}")
        field.select_option(value) if field.evaluate("e => e.tagName") == "SELECT" else field.fill(value)
    page.locator("#name").fill(name)
    button(page, "Save", "#modelsPage").click()
    expect(button(page, "Save", "#modelsPage")).to_be_disabled()


def start(page):
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("On fake")


def test_tabs(page):
    assert page.locator("#tabs button").all_inner_texts() == ["Runtimes", "Models", "Harnesses", "About"]
    expect(button(page, "Models", "#tabs")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#modelsPage")).to_be_visible()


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
    change(web, lambda d: d["models"]["a"]["companions"].update(mmproj="b.fake"))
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
    assert setup(web)["models"]["a"]["versions"][1]["settings"] == {"context": 8192}


def test_switching_models_asks_too(page):
    page.locator("#f-context").fill("4096")
    page.locator("#list button").nth(1).click()
    answer(page, "Discard changes")
    expect(page.locator("#title")).to_have_text("B")


def test_name_already_used(page):
    page.locator("#f-context").fill("4096")
    page.locator("#name").fill("first")
    expect(page.locator("#save")).to_be_disabled()
    expect(page.locator("#hint")).to_have_text('There is already a version called "first"')


def test_save_and_rename(page, web):
    save(page, "Big", context="4096", delay="1")
    newest = page.locator("#versions button").first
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
    expect(page.locator("#nowInfo")).to_contain_text("On fake")
    expect(page.locator("#versions .tag")).to_have_text("running")
    expect(page.locator("#start")).to_have_text("Running")
    page.locator("#stop").click()
    expect(page.locator("#nowName")).to_have_text("Nothing running")
    expect(page.locator("#start")).to_have_text("Start")


def test_save_and_start(page, web):
    page.locator("#f-context").fill("4096")
    expect(page.locator("#start")).to_have_text("Save and start")
    start(page)
    assert web.app.state()["version"] == "Version 2"


def test_failed_start(page):
    save(page, "Broken", fail="3")
    page.locator("#start").click()
    expect(page.locator("#nowInfo")).to_contain_text("Failed")
    expect(page.locator("#log")).to_contain_text("boom")
    button(page, "Dismiss", "footer").click()
    expect(page.locator("#nowName")).to_have_text("Nothing running")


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
    page.locator("#versions button").last.click()
    expect(card).to_contain_text("Starting this version changes Pi. Context: 4,096 → 2,048")


def test_outside_server(page, web):
    port = web.app.store.data["runtimes"]["fake"]["port"]
    other = subprocess.Popen([sys.executable, FAKE_SERVER, "--file", "x", "--name", "stranger", "--port", str(port)], stdout=subprocess.DEVNULL)
    try:
        expect(page.locator("#nowName")).to_have_text("stranger")
        expect(page.locator("#nowInfo")).to_contain_text("Syncyard didn't start it")
        expect(page.locator("#stop")).to_be_disabled()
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
    folder = Path(web.app.store.data["modelDirectory"])
    (folder / "fresh-one.fake").touch()
    os.utime(folder / "fresh-one.fake", (time.time() - 60,) * 2)
    (folder / "b.fake").unlink()
    page.reload()
    expect(page.locator("#list button", has_text="fresh one")).to_contain_text("new")
    expect(page.locator("#list button", has_text=re.compile("^B"))).to_contain_text("file missing")
    page.locator("#list button", has_text=re.compile("^B")).click()
    expect(page.locator("#start")).to_be_disabled()


def test_edits_on_disk_leave_typing_alone(page, web):
    page.locator("#f-delay").fill("7")
    change(web, lambda d: d["models"]["b"].update(title="Renamed"))
    expect(page.locator("#list")).to_contain_text("Renamed")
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
    expect(page.locator("#versions button")).to_have_count(1)
    assert [v["runtime"] for v in setup(web)["models"]["a"]["versions"]] == ["fake", "other"]


def test_search(page):
    page.locator("#search").fill("b")
    expect(page.locator("#list button")).to_have_count(1)
    page.locator("#search").fill("zzz")
    expect(page.locator("#list")).to_have_text("No model matches.")


def test_syncyard_stopped(page):
    page.route("**/api/**", lambda route: route.abort())
    expect(page.locator("#notice")).to_contain_text("isn't answering")
