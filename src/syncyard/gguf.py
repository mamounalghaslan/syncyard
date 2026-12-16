"""Reads the facts at the start of a GGUF file."""
import mmap
import struct
from pathlib import Path

NUMBERS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
TEXT, LIST = 8, 9


def header(path: Path) -> dict | None:
    """Every number and text by name, without the lists. None if this isn't a whole GGUF header."""
    try:
        with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return _read(data)
    except (OSError, ValueError, struct.error):
        return None


def _read(data: mmap.mmap) -> dict:
    if data[:4] != b"GGUF":
        raise ValueError("not a GGUF file")
    at, size = 4, len(data)

    def number(kind: int):
        nonlocal at
        form = "<" + NUMBERS[kind]
        value, = struct.unpack_from(form, data, at)
        at += struct.calcsize(form)
        return value

    def text() -> bytes:
        nonlocal at
        length = number(10)
        if length > size - at:
            raise ValueError("cut short")
        at += length
        return data[at - length:at]

    def skip(kind: int) -> None:
        nonlocal at
        if kind == LIST:
            inner, count = number(4), number(10)
            if inner in NUMBERS:
                at += count * struct.calcsize("<" + NUMBERS[inner])
            else:
                for _ in range(count):
                    skip(inner)
        elif kind == TEXT:
            text()
        elif kind in NUMBERS:
            number(kind)
        else:
            raise ValueError("unknown kind of value")

    number(4), number(10)  # version, number of tensors
    found = {}
    for _ in range(number(10)):
        key, kind = text().decode("utf-8", "replace"), number(4)
        if kind == TEXT:
            found[key] = text().decode("utf-8", "replace")
        elif kind in NUMBERS:
            found[key] = number(kind)
        else:
            skip(kind)
    return found
