import json
import re
from pathlib import Path

from syncyard.config import check


def test_the_example_works(config):
    example = re.search(r"```json\n(.*?)```", (Path(__file__).parents[1] / "README.md").read_text(), re.S)[1]
    config["runtimes"] |= json.loads("{" + example + "}")
    assert check(config) == []
