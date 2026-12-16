"""Writing files so that a crash, a link or a mistake never costs the user anything."""
import os
import shutil
import tempfile
import time
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Replace a file in one step. A link stays a link, and the file keeps its permissions."""
    real = Path(os.path.realpath(path))
    real.parent.mkdir(parents=True, exist_ok=True)
    mode = real.stat().st_mode & 0o777 if real.exists() else 0o600
    handle, temporary = tempfile.mkstemp(dir=real.parent, prefix=f".{real.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, real)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def backup(path: Path, folder: Path, keep: int = 20) -> None:
    if not path.exists():
        return
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copy2(path, folder / f"{path.name}.{time.time_ns()}")
    for old in sorted(folder.glob(f"{path.name}.*"))[:-keep]:
        old.unlink(missing_ok=True)
