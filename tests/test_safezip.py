"""Writing a .cbz must never damage the original, whatever goes wrong."""
import os
import types
import zipfile

import pytest

import safezip
from cbzmeta import comicinfo


def make_cbz(path, names=("001.jpg", "002.jpg"), extra=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            z.writestr(n, n.encode() * 200)
        for n, data in (extra or {}).items():
            z.writestr(n, data)
    return str(path)


def leftovers(folder):
    return [f for f in os.listdir(folder) if f.endswith(".tmp")]


def test_success_replaces_original(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz")
    with safezip.atomic_zip(cbz) as job:
        with zipfile.ZipFile(job.path, "w") as z:
            z.writestr("new.jpg", b"x")
            job.expect.append("new.jpg")
    assert zipfile.ZipFile(cbz).namelist() == ["new.jpg"]
    assert not leftovers(tmp_path)


def test_error_while_writing_keeps_original(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz")
    before = open(cbz, "rb").read()
    with pytest.raises(RuntimeError):
        with safezip.atomic_zip(cbz) as job:
            with zipfile.ZipFile(job.path, "w") as z:
                z.writestr("half.jpg", b"x")
                raise RuntimeError("crash mid-write")
    assert open(cbz, "rb").read() == before
    assert not leftovers(tmp_path)


def test_wrong_entry_list_is_rejected(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz")
    before = open(cbz, "rb").read()
    with pytest.raises(safezip.SafeWriteError):
        with safezip.atomic_zip(cbz) as job:
            with zipfile.ZipFile(job.path, "w") as z:
                z.writestr("1.jpg", b"x")
            job.expect.extend(["1.jpg", "2.jpg"])          # one page went missing
    assert open(cbz, "rb").read() == before
    assert not leftovers(tmp_path)


def test_corrupt_archive_is_rejected(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz")
    before = open(cbz, "rb").read()
    with pytest.raises(safezip.SafeWriteError):
        with safezip.atomic_zip(cbz) as job:
            with open(job.path, "wb") as f:
                f.write(b"not a zip")
    assert open(cbz, "rb").read() == before


def test_locked_file_is_retried_then_reported(tmp_path, monkeypatch):
    cbz = make_cbz(tmp_path / "a.cbz")
    monkeypatch.setattr(safezip, "REPLACE_DELAY", 0)
    real, calls = os.replace, {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with safezip.atomic_zip(cbz) as job:                 # succeeds on the third try
        with zipfile.ZipFile(job.path, "w") as z:
            z.writestr("ok.jpg", b"x")
    assert zipfile.ZipFile(cbz).namelist() == ["ok.jpg"]

    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(PermissionError("in use")))
    before = open(cbz, "rb").read()
    with pytest.raises(safezip.SafeWriteError, match="in use"):
        with safezip.atomic_zip(cbz) as job:
            with zipfile.ZipFile(job.path, "w") as z:
                z.writestr("never.jpg", b"x")
    assert open(cbz, "rb").read() == before
    assert not leftovers(tmp_path)


def test_not_enough_disk_space(tmp_path, monkeypatch):
    cbz = make_cbz(tmp_path / "a.cbz")
    monkeypatch.setattr(safezip.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=10))
    with pytest.raises(safezip.SafeWriteError, match="free disk space"):
        with safezip.atomic_zip(cbz, needed=10_000_000):
            pytest.fail("must not start writing")


def test_backup_keeps_old_copy_until_new_one_is_complete(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz")
    safezip.backup(cbz)
    assert zipfile.ZipFile(cbz + ".bak").namelist() == zipfile.ZipFile(cbz).namelist()
    assert not leftovers(tmp_path)


# ---- the real writers
XML = '<?xml version="1.0" encoding="utf-8"?><ComicInfo><Series>S</Series><Volume>1</Volume></ComicInfo>'


def test_insert_comicinfo_fast_path(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz")
    comicinfo.insert_comicinfo_into_cbz(cbz, XML)
    z = zipfile.ZipFile(cbz)
    assert z.testzip() is None
    assert sorted(z.namelist()) == ["001.jpg", "002.jpg", "ComicInfo.xml"]
    assert not leftovers(tmp_path)


def test_insert_comicinfo_replaces_existing(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz", extra={"ComicInfo.xml": "<ComicInfo><Series>Old</Series></ComicInfo>"})
    comicinfo.insert_comicinfo_into_cbz(cbz, XML)
    z = zipfile.ZipFile(cbz)
    assert z.testzip() is None
    assert z.namelist().count("ComicInfo.xml") == 1
    assert b"<Series>S</Series>" in z.read("ComicInfo.xml")
    assert [n for n in z.namelist() if n.endswith(".jpg")] == ["001.jpg", "002.jpg"]


def test_insert_failure_keeps_file_and_skips_undo(tmp_path, monkeypatch):
    cbz = make_cbz(tmp_path / "a.cbz")
    before = open(cbz, "rb").read()
    comicinfo.UNDO_LOG.clear()
    monkeypatch.setattr(os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk error")))
    with pytest.raises(OSError):
        comicinfo.insert_comicinfo_into_cbz(cbz, XML)
    assert open(cbz, "rb").read() == before
    assert not leftovers(tmp_path)
    assert cbz not in comicinfo.UNDO_LOG


def test_write_comicinfo_removes_it(tmp_path):
    cbz = make_cbz(tmp_path / "a.cbz", extra={"ComicInfo.xml": XML})
    comicinfo.write_comicinfo(cbz, None)
    assert zipfile.ZipFile(cbz).namelist() == ["001.jpg", "002.jpg"]


def test_editor_save_is_atomic(tmp_path):
    """editor.tab._write_cbz must not touch the chapter if the save fails."""
    pytest.importorskip("PySide6")
    from editor.tab import EditorPage
    work = tmp_path / "work"
    work.mkdir()
    pages = []
    for n in ("001.jpg", "002.jpg"):
        (work / n).write_bytes(n.encode() * 100)
        pages.append(types.SimpleNamespace(name=n, path=str(work / n)))
    cbz = make_cbz(tmp_path / "ch.cbz", names=("old1.jpg",))
    fake = types.SimpleNamespace(pages=pages, temp_dir=str(work))

    EditorPage._write_cbz(fake, cbz)
    assert zipfile.ZipFile(cbz).namelist() == ["001.jpg", "002.jpg"]

    before = open(cbz, "rb").read()
    (work / "002.jpg").unlink()                              # a page vanishes mid-save
    with pytest.raises(OSError):
        EditorPage._write_cbz(fake, cbz)
    assert open(cbz, "rb").read() == before
    assert not leftovers(tmp_path)
