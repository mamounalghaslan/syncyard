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
    provider: str
    port: int
    context: int
    images: bool
    max_tokens: int


def chosen(entries: list[Entry], name: str, port: int) -> Entry | None:
    """The entry that counts if a model is in Pi more than once: one on the right port, or else the first."""
    named = [e for e in entries if e.name == name]
    return next((e for e in named if e.port == port), named[0] if named else None)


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
        url = urlsplit(str(provider.get("baseUrl")))
        return (url.port or 80) if url.hostname in LOCAL else None
    except ValueError:
        return None


def _images(model: dict) -> bool:
    return isinstance(model.get("input"), list) and "image" in model["input"]


def _number(value: object) -> int:
    return value if isinstance(value, int) else 0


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
    def _local(data: dict) -> dict[str, int]:
        """The providers on this PC, with their ports."""
        return {key: port for key, p in data["providers"].items() if (port := _port(p)) is not None}

    def _entries(self, data: dict) -> list[Entry]:
        return [Entry(m["id"], key, port, _number(m.get("contextWindow")), _images(m), _number(m.get("maxTokens")))
                for key, port in self._local(data).items() for m in data["providers"][key].get("models", [])]

    def entries(self) -> list[Entry]:
        if not self.file.exists():
            return []
        return self._entries(self._load()[0])

    def default_model(self) -> str | None:
        try:
            return json.loads(self.file.with_name("settings.json").read_text("utf-8")).get("defaultModel")
        except (OSError, ValueError, AttributeError):
            return None

    def put(self, *wanted: Wanted) -> None:
        """Add or update models, in one write."""
        data, before = self._load()
        for one in wanted:
            self._put(data, one)
        self._save(data, before)

    def _put(self, data: dict, wanted: Wanted) -> None:
        providers, known = data["providers"], chosen(self._entries(data), wanted.name, wanted.port)
        if known and known.port == wanted.port:
            target = known.provider
        else:
            target = next((key for key, port in self._local(data).items() if port == wanted.port), None)
        if target is None:
            target, n = wanted.runtime, 1
            while target in providers:
                n += 1
                target = f"{wanted.runtime}-{n}"
            providers[target] = {"name": wanted.runtime, "baseUrl": f"http://127.0.0.1:{wanted.port}/v1", "api": "openai-completions",
                                 "apiKey": "none", **wanted.options, "models": []}
        if known:
            entry = next(m for m in providers[known.provider]["models"] if m["id"] == wanted.name)
        else:
            entry = {"id": wanted.name, "name": wanted.title, "reasoning": wanted.thinking, "input": ["text"],
                     "contextWindow": wanted.context, "maxTokens": min(wanted.context // 4, 32768)}
        if not known or known.provider != target:
            if known:
                providers[known.provider]["models"].remove(entry)
            providers[target].setdefault("models", []).append(entry)
        entry["contextWindow"] = wanted.context
        if _images(entry) != wanted.images:
            entry["input"] = ["text", "image"] if wanted.images else ["text"]

    def remove(self, name: str, provider: str) -> None:
        data, before = self._load()
        if provider in self._local(data):
            held = data["providers"][provider]
            held["models"] = [m for m in held.get("models", []) if m["id"] != name]
        self._save(data, before)
