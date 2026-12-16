"""Keeps the models in Pi's models.json right, and touches nothing else there."""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .files import backup, write_atomic

LOCAL = ("127.0.0.1", "localhost", "::1")


class HarnessError(RuntimeError):
    """Why the harness's file can't be used; the message is shown to the user."""


@dataclass(frozen=True)
class Entry:
    name: str
    port: int
    context: int
    images: bool
    max_tokens: int | None


@dataclass(frozen=True)
class Wanted:
    name: str
    title: str
    runtime: str
    port: int
    context: int
    images: bool
    thinking: bool
    options: dict  # from the runtime's description, for a provider that has to be created


def _port(provider: dict) -> int | None:
    """The port of a provider on this PC, or None for any other."""
    try:
        url = urlsplit(provider.get("baseUrl", ""))
        return (url.port or 80) if url.hostname in LOCAL else None
    except ValueError:
        return None


def _images(model: dict) -> bool:
    return "image" in model.get("input", [])


class Pi:
    def __init__(self, file: Path, backups: Path):
        self.file, self.backups = file, backups

    def _load(self) -> tuple[dict, str]:
        try:
            text = self.file.read_text("utf-8")
        except FileNotFoundError:
            if self.file.parent.is_dir():  # Pi is here, but has no models of its own yet
                return {"providers": {}}, '{"providers": {}}\n'
            raise HarnessError(f"Pi's model list wasn't found at {self.file}.") from None
        except (OSError, ValueError) as e:
            raise HarnessError(f"Pi's model list can't be read: {e}") from None
        try:
            data = json.loads(text)
            for provider in data["providers"].values():
                models = provider.get("models", [])
                if not isinstance(models, list) or not all(isinstance(m, dict) and isinstance(m.get("id"), str) for m in models):
                    raise TypeError
        except json.JSONDecodeError as e:
            raise HarnessError(f"Pi's model list has a mistake at line {e.lineno}: {e.msg}. Nothing was changed.") from None
        except (AttributeError, KeyError, TypeError):
            raise HarnessError("Pi's model list doesn't look as expected. Nothing was changed.") from None
        return data, text

    def _save(self, data: dict, before: str) -> None:
        indent = re.search(r"\n([ \t]+)", before)
        text = json.dumps(data, indent=indent[1] if indent else 2, ensure_ascii=False) + ("\n" if before.endswith("\n") else "")
        if json.loads(before) != data:
            backup(self.file, self.backups)
            write_atomic(self.file, text)

    @staticmethod
    def _local(data: dict) -> list[tuple[int, dict]]:
        return [(port, p) for p in data["providers"].values() if (port := _port(p)) is not None]

    def entries(self) -> list[Entry]:
        if not self.file.exists():
            return []
        return [Entry(m["id"], port, m.get("contextWindow", 0), _images(m), m.get("maxTokens"))
                for port, provider in self._local(self._load()[0]) for m in provider.get("models", [])]

    def default_model(self) -> str | None:
        try:
            return json.loads(self.file.with_name("settings.json").read_text("utf-8")).get("defaultModel")
        except (OSError, ValueError, AttributeError):
            return None

    def put(self, wanted: Wanted) -> None:
        data, before = self._load()
        local = self._local(data)
        target = next((p for port, p in local if port == wanted.port), None)
        if target is None:
            name, n = wanted.runtime, 1
            while name in data["providers"]:
                n += 1
                name = f"{wanted.runtime}-{n}"
            target = {"name": wanted.runtime, "baseUrl": f"http://127.0.0.1:{wanted.port}/v1", "api": "openai-completions",
                      "apiKey": "none", **wanted.options, "models": []}
            data["providers"][name] = target
        homes = [p for _, p in local if any(m["id"] == wanted.name for m in p.get("models", []))]
        home = target if target in homes else homes[0] if homes else None
        if home is None:
            entry = {"id": wanted.name, "name": wanted.title, "reasoning": wanted.thinking, "input": ["text"],
                     "contextWindow": wanted.context, "maxTokens": min(wanted.context // 4, 32768)}
        else:
            entry = next(m for m in home["models"] if m["id"] == wanted.name)
        if home is not target:
            if home is not None:
                home["models"].remove(entry)
            target.setdefault("models", []).append(entry)
        entry["contextWindow"] = wanted.context
        if _images(entry) != wanted.images:
            entry["input"] = ["text", "image"] if wanted.images else ["text"]
        self._save(data, before)

    def remove(self, name: str) -> None:
        data, before = self._load()
        for _, provider in self._local(data):
            if "models" in provider:
                provider["models"] = [m for m in provider["models"] if m["id"] != name]
        self._save(data, before)
