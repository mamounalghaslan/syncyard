import getpass

import pytest

from syncyard import drives
from syncyard.app import Refused
from syncyard.drives import Drive, look
from syncyard.scan import scan_all
from test_scan import MODEL, NOW, RUNTIMES, gguf, old

ROOT = "34 2 0:31 /@ / rw shared:1 - btrfs /dev/mapper/root rw\n60 34 0:31 /@home /home rw - btrfs /dev/mapper/root rw\n"


def mounted(*lines: tuple[str, str, str]) -> None:
    """What /proc/self/mountinfo says: the place, the kind and the drive of each mount beside the PC's own."""
    drives.MOUNTS.write_text(ROOT + "".join(f"70 34 8:33 / {place} rw shared:6 - {kind} {source} rw\n" for place, kind, source in lines))


def expected(*places: str) -> None:
    drives.EXPECTED.write_text("# drives\nUUID=1 / btrfs noatime 0 0\nUUID=2 none swap sw 0 0\n\n" + "".join(f"UUID=3\t{p}  ext4 nofail 0 2\n" for p in places))


@pytest.mark.parametrize("folder,drive", [
    ("/home/someone/models", None),
    ("/mnt/big/models/birds", Drive("/mnt/big", True)),
    ("/mnt/big", Drive("/mnt/big", True)),
    ("/mnt/bigger/models", None),
    ("/mnt/other/models", Drive("/mnt/other", False)),
    ("/mnt/my disk/models", Drive("/mnt/my disk", True)),
    ("/mnt/share/models", Drive("/mnt/share", True)),
    ("/mnt/asleep/models", Drive("/mnt/asleep", False)),
    (f"/run/media/{getpass.getuser()}/Stick/models", Drive(f"/run/media/{getpass.getuser()}/Stick", False)),
    ("/run/user/models", None),
    ("/mnt/big/inner/models", Drive("/mnt/big/inner", False))])
def test_look(folder, drive):
    mounted(("/mnt/big", "ext4", "/dev/sdc1"), ("/mnt/my\\040disk", "ext4", "/dev/sdd1"), ("/mnt/share", "nfs4", "nas:/share"),
            ("/mnt/asleep", "autofs", "systemd-1"), ("/run/user", "tmpfs", "tmpfs"))
    expected("/mnt/big", "/mnt/other", "/mnt/my\\040disk", "/mnt/asleep", "/mnt/big/inner")
    assert look(folder) == drive


def test_through_a_link(tmp_path):
    expected("/mnt/other")
    (tmp_path / "models").symlink_to("/mnt/other/models")
    assert look(str(tmp_path / "models")) == Drive("/mnt/other", False)


def test_a_pc_that_does_not_say():
    drives.MOUNTS.unlink()
    drives.EXPECTED.write_text("nonsense\n/dev/sda\n")
    assert look("/mnt/big/models") is None
    drives.EXPECTED.unlink()
    assert look("/mnt/big/models") is None


def test_a_folder_on_a_drive_that_is_not_mounted(tmp_path):
    """Also when the place it is mounted at is there and empty, which would look like a folder without models."""
    empty, gone = tmp_path / "empty", tmp_path / "gone" / "models"
    empty.mkdir()
    mounted()
    expected(str(empty), str(tmp_path / "gone"))
    s = scan_all([str(empty), str(gone)], RUNTIMES, NOW)
    assert s.errors == {str(empty): f"Its drive isn't mounted: {empty}", str(gone): f"Its drive isn't mounted: {tmp_path}/gone"}
    mounted((str(empty), "ext4", "/dev/sdc1"))
    s = scan_all([str(empty)], RUNTIMES, NOW)
    assert s.errors == {} and s.drives == {str(empty): Drive(str(empty), True)}


def test_models_that_are_there_count_whatever_is_mounted(tmp_path):
    gguf(tmp_path / "one.gguf", **MODEL)
    mounted()
    expected(str(tmp_path))
    old(tmp_path / "one.gguf")
    s = scan_all([str(tmp_path)], RUNTIMES, NOW)
    assert len(s.models) == 1 and s.errors == {} and s.drives == {str(tmp_path): Drive(str(tmp_path), False)}


def test_an_unmounted_drive_keeps_its_models(web, tmp_path):
    app, folder = web.app, tmp_path / "models"
    app.rescan()
    assert app.overview()["modelDirectories"] == [{"path": str(folder), "error": "", "drive": None}]
    for file in folder.iterdir():
        file.unlink()
    mounted()
    expected(str(folder))
    app.rescan()
    shown = app.overview()
    assert shown["modelDirectories"] == [{"path": str(folder), "error": f"Its drive isn't mounted: {folder}", "drive": {"point": str(folder), "mounted": False}}]
    assert [m["away"] for m in shown["models"]] == [True, True]
    with pytest.raises(Refused, match="isn't connected"):
        app.start("a", "First")
