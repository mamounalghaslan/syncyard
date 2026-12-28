"""Which drive a folder is on, and whether that drive is mounted. Only ever reads."""
import getpass
import os
import re
from dataclasses import dataclass
from pathlib import Path

MOUNTS = Path("/proc/self/mountinfo")  # what is mounted now
EXPECTED = Path("/etc/fstab")  # what should be
WAITING = "autofs"  # holds the place of a drive that is mounted once someone looks at it
IN_MEMORY = ("tmpfs", "ramfs", "overlay")  # nobody plugs these in


@dataclass(frozen=True)
class Drive:
    point: str  # where it is mounted, or should be
    mounted: bool


def look(folder: str) -> Drive | None:
    """The drive a folder is on, also when the folder can't be seen. None if that is the PC's own, or nothing says that it should be another."""
    place, mounts = Path(os.path.realpath(folder)), _mounts()
    around = [str(p) for p in (place, *place.parents)]
    now = next((p for p in around if p in mounts), "/")
    wanted = max(next((p for p in around if p in _expected()), ""), _plugged(place), key=len)
    if len(Path(wanted).parts) > len(Path(now).parts):
        return Drive(wanted, False)
    kind, source = mounts.get(now, ("", ""))
    return None if now == "/" or kind in IN_MEMORY or source == mounts.get("/", ("", ""))[1] else Drive(now, True)


def _plugged(place: Path) -> str:
    """Where a drive that was plugged in is mounted by the desktop: /run/media/you/its name."""
    found = re.match(rf"(/run)?/media/{re.escape(getpass.getuser())}/[^/]+", str(place))
    return found[0] if found else ""


def _lines(file: Path) -> list[list[str]]:
    """The words of each line. A space inside a word is written as \\040."""
    try:
        lines = file.read_bytes().splitlines()
    except OSError:
        return []
    return [[os.fsdecode(re.sub(rb"\\([0-3][0-7]{2})", lambda m: bytes([int(m[1], 8)]), word)) for word in line.split()] for line in lines]


def _mounts() -> dict[str, tuple[str, str]]:
    """The kind and the source of what is mounted at each place. The last one at a place hides the others."""
    found = {}
    for words in _lines(MOUNTS):
        try:
            kind, source = words[words.index("-", 6) + 1:][:2]
            if kind != WAITING:
                found[words[4]] = kind, source
        except (IndexError, ValueError):
            pass
    return found


def _expected() -> set[str]:
    return {os.path.normpath(words[1]) for words in _lines(EXPECTED) if len(words) > 2 and not words[0].startswith("#") and words[1].startswith("/")}
