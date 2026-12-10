"""The nightly clean-up removes exports unchanged for EXPORT_KEEP_DAYS, and nothing else."""
from __future__ import annotations

import os
import time

import pytest

import config
from services import jobs_cleanup

DAY = 86400


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAGELLON_HOME_DIR", str(tmp_path))
    monkeypatch.setattr(jobs_cleanup, "EXPORT_KEEP_DAYS", 7.0)
    return tmp_path


def _age(path, days):
    old = time.time() - days * DAY
    for root, dirs, files in os.walk(path, topdown=False):
        for name in dirs + files:
            os.utime(os.path.join(root, name), (old, old), follow_symlinks=False)
    os.utime(path, (old, old), follow_symlinks=False)


def _export(home, session, name, days, source=None):
    root = home / "exports" / session / name
    (root / "Picks").mkdir(parents=True)
    (root / "Picks" / "a.star").write_text("data_")
    if source is not None:
        (root / "Images").mkdir()
        os.symlink(source, root / "Images" / "a.mrc")
    _age(root, days)
    return root


def test_old_exports_go_new_ones_stay(home):
    old = _export(home, "s1", "old", days=8)
    new = _export(home, "s1", "new", days=2)
    result = jobs_cleanup.clean_exports()
    assert not old.exists() and new.exists()
    assert result["removed"] == 1 and result["kept"] == 1


def test_links_go_but_what_they_point_to_stays(home, tmp_path_factory):
    source = tmp_path_factory.mktemp("session") / "image.mrc"
    source.write_text("image")
    root = _export(home, "s1", "old", days=10, source=source)
    jobs_cleanup.clean_exports()
    assert not root.exists()
    assert source.read_text() == "image"


def test_an_export_still_being_written_stays(home):
    root = _export(home, "s1", "big.part", days=9)
    (root / "Picks" / "b.star").write_text("data_")   # written just now
    jobs_cleanup.clean_exports()
    assert root.exists()


def test_session_folder_stays_for_the_next_export(home):
    _export(home, "s1", "old", days=8)
    jobs_cleanup.clean_exports()
    assert (home / "exports" / "s1").is_dir()


def test_zero_days_turns_it_off(home, monkeypatch):
    monkeypatch.setattr(jobs_cleanup, "EXPORT_KEEP_DAYS", 0.0)
    root = _export(home, "s1", "old", days=30)
    assert jobs_cleanup.clean_exports()["removed"] == 0
    assert root.exists()


def test_no_exports_folder(home):
    assert jobs_cleanup.clean_exports() == {"removed": 0, "freed_gb": 0.0, "kept": 0}
