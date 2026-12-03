import shutil
import subprocess

import pytest

from blast_radius import diff, impact
from blast_radius.store import Store


@pytest.fixture()
def work(repo, tmp_path):
    copy = tmp_path / "work"
    shutil.copytree(repo, copy)
    return copy


def test_working_tree_diff_maps_to_functions(work, store_path):
    core = work / "src/shop/core.py"
    core.write_text(core.read_text().replace("k.lower()", "k.strip().lower()"))
    with Store(store_path) as db:
        target = diff.resolve_diff(db, str(work))
        assert target.ids == ["shop.core:normalize"]
        report = impact.analyse(db, target)
    assert report["target"]["kind"] == "diff"
    assert report["dependents"]["total"] >= 4


def test_clean_tree_is_reported(work, store_path):
    with Store(store_path) as db, pytest.raises(impact.TargetError) as err:
        diff.resolve_diff(db, str(work))
    assert err.value.code == "empty_diff"


def test_revision_range(work, store_path):
    with Store(store_path) as db:
        target = diff.resolve_diff(db, str(work), "HEAD~1")
    assert target.ids == ["shop.reports:yearly"]


@pytest.mark.parametrize("rev", ["--output=/tmp/x", "-p", "a b", "x" * 200])
def test_option_like_revisions_are_refused(work, rev):
    with pytest.raises(ValueError):
        diff.changed_lines(str(work), rev)


def test_unknown_revision(work):
    with pytest.raises(RuntimeError):
        diff.changed_lines(str(work), "no-such-branch")
    subprocess.run(["git", "-C", str(work), "status"], check=True, capture_output=True)
