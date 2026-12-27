"""How many likes a model's page on Hugging Face has. The only part of Syncyard that goes online, and only when asked."""
import http.client
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from .scan import PART

HUB = "https://huggingface.co"
PATIENCE = 15  # seconds for one answer
LARGEST_ANSWER = 5_000_000
MOST_PROOFS = 30  # pages with the right file that are asked for its revision
TOO_MANY = "Hugging Face says that was too many requests. Try again in five minutes."
TROUBLE = "Hugging Face can't be reached, or its answer wasn't understood."


class Unreachable(RuntimeError):
    """There is no use in asking on; the message is shown to the user."""


@dataclass(frozen=True)
class Source:
    """What a download with Hugging Face's own tools leaves beside a file."""
    revision: str
    file: str  # its path inside the page
    folder: str  # the name of the folder it was downloaded into


def source(file: Path, top: Path) -> Source | None:
    """Look in the file's folder and the ones above it, up to the model folder."""
    for folder in [f for f in file.parents if f.is_relative_to(top)]:
        inside = file.relative_to(folder)
        try:
            with open(folder / ".cache/huggingface/download" / f"{inside}.metadata", "rb") as note:
                revision = note.read(100).decode("latin-1").partition("\n")[0].strip()
        except OSError:
            continue
        return Source(revision, str(inside), folder.name) if re.fullmatch("[0-9a-f]{40}", revision) else None
    return None


def searches(source: Source) -> list[str]:
    """What to search for, best first: a file's name says more than its page's name, such as how it was made smaller."""
    words = [PART.sub("", Path(source.file).stem)]
    if words[0].lower() in ("model", "config"):
        return [source.folder]
    for _ in range(3):
        shorter = re.sub(r"[-.][^-.]*$", "", words[-1])
        if not re.search("[-.]", shorter):
            break
        words.append(shorter)
    return [*words, source.folder]


class _SameServer(urllib.request.HTTPRedirectHandler):
    """A page that was renamed sends to its new address; anywhere else is no answer."""
    def redirect_request(self, request, answer, code, message, headers, address):
        if urlsplit(address)[:2] != urlsplit(request.full_url)[:2]:
            return None
        return super().redirect_request(request, answer, code, message, headers, address)


def _ask(address: str):
    """The answer, or None if there is nothing at that address."""
    try:
        with urllib.request.build_opener(_SameServer).open(address, timeout=PATIENCE) as answer:
            return json.loads(answer.read(LARGEST_ANSWER))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):  # also what a private page answers
            return None
        raise Unreachable(TOO_MANY if e.code == 429 else TROUBLE) from None
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise Unreachable(TROUBLE) from None


def _likes(page: object) -> int:
    count = page.get("likes") if isinstance(page, dict) else None
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise Unreachable(TROUBLE)
    return count


def is_page(name: object) -> bool:
    return isinstance(name, str) and bool(re.fullmatch(r"[\w.-]+/[\w.-]+", name, re.ASCII)) and not {".", ".."} & set(name.split("/"))


def likes(page: str, hub: str = HUB) -> int | None:
    """How many likes a page has, or None if it's gone."""
    answer = _ask(f"{hub}/api/models/{quote(page)}")
    return None if answer is None else _likes(answer)


def _has(page: dict, file: str) -> bool:
    files = page.get("siblings")
    return isinstance(files, list) and any(isinstance(f, dict) and f.get("rfilename") == file for f in files)


def find(source: Source, hub: str = HUB) -> tuple[str, int] | None:
    """The page a file came from, with its likes: the one that has both the file and its revision."""
    seen: set[str] = set()
    for words in searches(source):
        pages = _ask(f"{hub}/api/models?" + urlencode({"search": words, "full": "true", "limit": 100, "sort": "downloads", "direction": -1}))
        if not isinstance(pages, list):
            raise Unreachable(TROUBLE)
        for page in pages:
            if not isinstance(page, dict) or not is_page(name := page.get("id")) or name in seen or not _has(page, source.file):
                continue
            if len(seen) == MOST_PROOFS:
                return None
            seen.add(name)
            if page.get("sha") == source.revision or _ask(f"{hub}/api/models/{quote(name)}/revision/{source.revision}") is not None:
                return name, _likes(page)
    return None
