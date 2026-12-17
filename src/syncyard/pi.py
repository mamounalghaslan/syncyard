"""Keeps the models in Pi's models.json right, and touches nothing else there."""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .files import backup, write_atomic
from .scan import Thinking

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
    how: Thinking | None = None  # how its thinking is controlled, if known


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


def _thinking(how: Thinking, provider: dict) -> dict:
    """The part of an entry that makes Pi offer only the thinking levels that work."""
    levels = {level: level if level in how.efforts else None for level in ("minimal", "low", "medium", "high")}
    levels |= {level: level for level in ("xhigh", "max") if level in how.efforts}
    if not any(levels.values()):
        levels["high"] = "high"  # on or off is all there is
    compat = provider.get("compat")
    style = compat.get("thinkingFormat", "openai") if isinstance(compat, dict) else "openai"
    if not how.switch:
        levels = {"off": next((word for word in ("none", "off") if word in how.efforts), None)} | levels
    elif style == "openai":
        levels = {"off": "none"} | levels  # otherwise Pi sends nothing, and the model goes on thinking
    if not how.efforts or style != "qwen-chat-template":
        return {"thinkingLevelMap": levels}
    # That format can only turn thinking on and off, so this model also needs its effort sent
    values = {"enable_thinking": {"$var": "thinking.enabled"}, "preserve_thinking": True} if how.switch else {}
    return {"thinkingLevelMap": levels, "compat": {"thinkingFormat": "chat-template",
                                                   "chatTemplateKwargs": values | {"reasoning_effort": {"$var": "thinking.effort"}}}}


class Pi:
    def __init__(self, file: Path, state: Path):
        self.file, self.backups, self.removed = file, state / "backups", state / "pi-removed.json"

    def _remembered(self) -> dict[str, dict]:
        """The entries that were removed, to put back if their model is added again."""
        try:
            found = json.loads(self.removed.read_text("utf-8"))
            return {name: entry for name, entry in found.items() if isinstance(entry, dict) and entry.get("id") == name}
        except (OSError, ValueError, AttributeError):
            return {}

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
            target, n = f"syncyard-{wanted.runtime}", 1  # Pi has providers of its own, such as llama.cpp, and refuses a second one
            while target in providers:
                n += 1
                target = f"syncyard-{wanted.runtime}-{n}"
            providers[target] = {"name": wanted.runtime, "baseUrl": f"http://127.0.0.1:{wanted.port}/v1", "api": "openai-completions",
                                 "apiKey": "none", **wanted.options, "models": []}
        if known:
            entry = next(m for m in providers[known.provider]["models"] if m["id"] == wanted.name)
        else:
            entry = self._remembered().get(wanted.name) or {
                "id": wanted.name, "name": wanted.title, "reasoning": wanted.thinking, "input": ["text"],
                "contextWindow": wanted.context, "maxTokens": min(wanted.context // 4, 32768)}
        if not known or known.provider != target:
            if known:
                providers[known.provider]["models"].remove(entry)
            providers[target].setdefault("models", []).append(entry)
        if wanted.how and entry.get("reasoning") and "thinkingLevelMap" not in entry and "compat" not in entry:
            entry |= _thinking(wanted.how, providers[target])
        entry["contextWindow"] = wanted.context
        if _images(entry) != wanted.images:
            entry["input"] = ["text", "image"] if wanted.images else ["text"]

    def remove(self, name: str, provider: str) -> None:
        data, before = self._load()
        if provider in self._local(data):
            held = data["providers"][provider]
            gone = {name: m for m in held.get("models", []) if m["id"] == name}
            if gone:
                write_atomic(self.removed, json.dumps(self._remembered() | gone, indent=2, ensure_ascii=False) + "\n")
            held["models"] = [m for m in held.get("models", []) if m["id"] != name]
        self._save(data, before)
