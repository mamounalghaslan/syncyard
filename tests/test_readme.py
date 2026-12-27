import json
import re
from pathlib import Path

from syncyard.config import check
from syncyard.web import ACTIONS


def test_the_example_works(config):
    example = re.search(r"```json\n(.*?)```", (Path(__file__).parents[1] / "README.md").read_text(), re.S)[1]
    config["runtimes"] |= json.loads("{" + example + "}")
    assert check(config) == []


def test_the_api_document_names_every_address():
    text = (Path(__file__).parents[1] / "docs" / "api.md").read_text()
    for address, (_, fields) in {**ACTIONS, "/api/state": ("", {}), "/api/overview": ("", {})}.items():
        section = re.search(rf"^## `{re.escape(address)}`$(.*?)(?=^## |\Z)", text, re.M | re.S)
        assert section, address
        assert all(f"`{field}`" in section[1] for field in fields), address
