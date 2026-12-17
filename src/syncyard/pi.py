"""Keeps the models in Pi's models.json right, and touches nothing else there."""
import json
import re
from collections.abc import Collection
from dataclasses import dataclass, replace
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
    ours: bool = False  # in a provider that was seen on a runtime's port


def chosen(entries: list[Entry], name: str, port: int) -> Entry | None:
    """The entry that counts if a model is in Pi more than once: one on the right port, or else on a runtime's old port, or else the first."""
    named = [e for e in entries if e.name == name]
    return max(named, key=lambda e: (e.port == port, e.ours), default=None)  # the first of equals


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
    guessed: tuple[str, ...] = ()  # values the runtime's description says nothing about: for a new entry only


def _port(provider: dict) -> int | None:
    """The port of a provider on this PC, or None for any other."""
    try:
        url = urlsplit(str(provider.get("baseUrl")))
        return (url.port or 80) if url.hostname in LOCAL else None
    except ValueError:
        return None


def _at_port(url: str, port: int) -> str:
    parts = urlsplit(url)
    place = parts.netloc[:parts.netloc.rindex(":")] if parts.port else parts.netloc
    return parts._replace(netloc=f"{place}:{port}").geturl()


def _parse(text: str) -> tuple[object, bool]:
    """Read JSON the way Pi does, with // comments and trailing commas. The second answer is whether it had comments."""
    plain = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*', lambda m: m[1] or "", text)
    tidy = re.sub(r'("(?:\\.|[^"\\])*")|,(\s*[}\]])', lambda m: m[1] or m[2], plain)
    return json.loads(tidy), plain != text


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
        self.file, self.backups, self.removed, self.seen = file, state / "backups", state / "pi-removed.json", state / "pi-providers.json"

    def _seen(self) -> dict[str, int]:
        """The providers that were on a runtime's port, with that port. Any other may belong to another server."""
        try:
            return {key: port for key, port in json.loads(self.seen.read_text("utf-8")).items() if isinstance(port, int)}
        except (OSError, ValueError, AttributeError):
            return {}

    def see(self, used: Collection[int]) -> None:
        """Remember which providers are on these ports, so they can follow if a runtime gets another one."""
        try:
            local = self._local(self._load()[0])
        except HarnessError:
            return
        before = self._seen()
        now = {key: port for key, port in local.items() if port in used or before.get(key) == port}
        if now != before:
            write_atomic(self.seen, json.dumps(now, indent=2, ensure_ascii=False) + "\n")

    def _remembered(self) -> dict[str, dict]:
        """The entries that were removed, to put back if their model is added again."""
        try:
            found = json.loads(self.removed.read_text("utf-8"))
            return {name: entry for name, entry in found.items() if isinstance(entry, dict) and entry.get("id") == name}
        except (OSError, ValueError, AttributeError):
            return {}

    def _load(self) -> tuple[dict, str]:
        try:
            text = self.file.read_text("utf-8-sig")
        except FileNotFoundError:
            if self.file.parent.is_dir():  # Pi is here, but has no models of its own yet
                return {"providers": {}}, '{"providers": {}}\n'
            raise HarnessError(f"Pi's model list wasn't found at {self.file}.") from None
        except (OSError, ValueError) as e:
            raise HarnessError(f"Pi's model list can't be read: {e}") from None
        try:
            data, _ = _parse(text)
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
        was, comments = _parse(before)
        if was == data:
            return
        if comments:
            raise HarnessError("Pi's model list has comments, which would be lost, so nothing was changed. Remove them to let Syncyard change it.")
        indent = re.search(r"\n([ \t]+)", before)
        text = json.dumps(data, indent=indent[1] if indent else 2, ensure_ascii=False) + ("\n" if before.endswith("\n") else "")
        backup(self.file, self.backups)
        write_atomic(self.file, text)

    @staticmethod
    def _local(data: dict) -> dict[str, int]:
        """The providers on this PC, with their ports."""
        return {key: port for key, p in data["providers"].items() if (port := _port(p)) is not None}

    def _entries(self, data: dict) -> list[Entry]:
        seen = self._seen()
        return [Entry(m["id"], key, _port(m) or port, _number(m.get("contextWindow")), _images(m), _number(m.get("maxTokens")), seen.get(key) == port)
                for key, port in self._local(data).items() for m in data["providers"][key].get("models", [])]

    def entries(self) -> list[Entry]:
        if not self.file.exists():
            return []
        return self._entries(self._load()[0])

    def default(self) -> tuple[str, str]:
        """The provider and name of the model Pi starts with, as far as they are set."""
        try:
            settings, _ = _parse(self.file.with_name("settings.json").read_text("utf-8-sig"))
            found = settings.get("defaultProvider", ""), settings.get("defaultModel", "")
        except (OSError, ValueError, AttributeError):
            return "", ""
        return found if all(isinstance(part, str) for part in found) else ("", "")

    def lost_default(self) -> tuple[str, str] | None:
        """Pi's default, if it isn't in its provider any more. Pi then quietly uses any other model.

        A provider may also have models that only Pi knows, so this needs a sign that the default was listed here."""
        provider, name = self.default()
        try:
            data, _ = self._load()
        except HarnessError:
            return None
        if provider not in self._local(data) or "models" not in data["providers"][provider]:
            return None
        if name in [m["id"] for m in data["providers"][provider]["models"]]:
            return None
        ours = [e for e in self._entries(data) if e.ours]
        known = self._seen().get(provider) == self._local(data)[provider] or name in self._remembered() or name in [e.name for e in ours]
        return (provider, name) if known else None

    def put(self, *wanted: Wanted, ports: dict[str, int] = {}, used: Collection[int] = ()) -> None:
        """Add or update models, in one write. `ports` says where every known model belongs, `used` lists the runtimes' ports."""
        data, before = self._load()
        remembered = self._remembered()
        count = len(remembered)
        for one in wanted:
            self._put(data, one, remembered, ports, used)
        self._save(data, before)
        if len(remembered) < count:
            self._remember(remembered)
        self.see(used)

    def _put(self, data: dict, wanted: Wanted, remembered: dict[str, dict], ports: dict[str, int], used: Collection[int]) -> None:
        providers, known = data["providers"], chosen(self._entries(data), wanted.name, wanted.port)
        entry = known and next(m for m in providers[known.provider]["models"] if m["id"] == wanted.name)
        if known and known.port != wanted.port and _port(entry):
            del entry["baseUrl"]  # an address of its own, which is out of date
            known = replace(known, port=_port(providers[known.provider]))
        if known and known.port == wanted.port:
            target = known.provider
        else:
            target = next((key for key, port in self._local(data).items() if port == wanted.port), None)
        if target is None and known and known.ours and known.port not in used and all(
                ports.get(m["id"]) == wanted.port for m in providers[known.provider]["models"]):
            # The whole provider got a new port. Its name stays, because Pi's default and other settings refer to it
            target = known.provider
            providers[target]["baseUrl"] = _at_port(providers[target]["baseUrl"], wanted.port)
        if target is None:
            target, n = f"syncyard-{wanted.runtime}", 1  # Pi has providers of its own, such as llama.cpp, and refuses a second one
            while target in providers:
                n += 1
                target = f"syncyard-{wanted.runtime}-{n}"
            providers[target] = {"name": wanted.runtime, "baseUrl": f"http://127.0.0.1:{wanted.port}/v1", "api": "openai-completions",
                                 "apiKey": "none", **wanted.options, "models": []}
        new = not known and wanted.name not in remembered
        if not known:
            entry = remembered.pop(wanted.name, None)
            if entry and _port(entry):
                del entry["baseUrl"]  # it may be out of date by now
            entry = entry or {
                "id": wanted.name, "name": wanted.title, "reasoning": wanted.thinking, "input": ["text"],
                "contextWindow": wanted.context, "maxTokens": min(wanted.context // 4, 32768)}
        if not known or known.provider != target:
            if known:
                providers[known.provider]["models"].remove(entry)
                own = {key: entry[key] for key in ("thinkingLevelMap", "compat") if key in entry}
                if own and wanted.how and own == _thinking(wanted.how, providers[known.provider]):
                    for key in own:  # written here for the old provider, so written again below
                        del entry[key]
            providers[target].setdefault("models", []).append(entry)
        if wanted.how and entry.get("reasoning") and "thinkingLevelMap" not in entry and "compat" not in entry:
            entry |= _thinking(wanted.how, providers[target])
        if new or "context" not in wanted.guessed:
            entry["contextWindow"] = wanted.context
        if _images(entry) != wanted.images and (new or "images" not in wanted.guessed):
            entry["input"] = ["text", "image"] if wanted.images else ["text"]

    def _remember(self, entries: dict[str, dict]) -> None:
        write_atomic(self.removed, json.dumps(entries, indent=2, ensure_ascii=False) + "\n")

    def remove(self, name: str, provider: str, leftover: bool = False) -> None:
        """A leftover copy never replaces what is remembered of the model."""
        data, before = self._load()
        if provider in self._local(data):
            held = data["providers"][provider]
            gone = {name: m for m in held.get("models", []) if m["id"] == name}
            remembered = self._remembered()
            if gone and not (leftover and name in remembered):
                self._remember(remembered | gone)
            held["models"] = [m for m in held.get("models", []) if m["id"] != name]
        self._save(data, before)
