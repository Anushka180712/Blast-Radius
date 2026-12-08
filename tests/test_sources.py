import subprocess

import pytest

from blast_radius import sources
from blast_radius.cli import main
from blast_radius.store import Store


@pytest.fixture(autouse=True)
def private_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.mark.parametrize(
    ("target", "url"),
    [
        ("https://github.com/pallets/click", True),
        ("git@github.com:pallets/click.git", True),
        ("file:///srv/git/shop", True),
        ("../shop", False),
        ("ftp://example.com/x", False),
        ("--upload-pack=evil", False),
    ],
)
def test_is_url(target, url):
    assert sources.is_url(target) is url


def test_a_local_repository_builds_once(repo, tmp_path):
    store = str(tmp_path / "shop.rl")
    src, stats = sources.prepare(str(repo / "src"), store)  # any folder inside the repository
    assert src.repo == str(repo) and stats["Function"] > 0
    with Store(store) as db:
        assert db.meta()["name"] == repo.name
    _, again = sources.prepare(str(repo), store)
    assert again == {}  # HEAD has not moved, so nothing is rebuilt
    _, forced = sources.prepare(str(repo), store, rebuild=True)
    assert forced


def test_a_git_url_is_cloned_into_the_cache(repo, tmp_path):
    url = repo.as_uri()
    src, stats = sources.prepare(url)
    assert src.url == url and stats["Commit"] > 0
    assert src.repo.startswith(str(tmp_path / "cache"))
    with Store(src.store) as db:
        assert db.meta()["name"] == repo.name  # the project's name, not a cache key
    assert subprocess.run(["git", "-C", src.repo, "rev-parse", "HEAD"], capture_output=True).returncode == 0
    _, again = sources.prepare(url)  # pulls, finds nothing new
    assert again == {}


def test_refuses_what_is_neither(tmp_path, capsys):
    with pytest.raises(FileNotFoundError):
        sources.locate(str(tmp_path / "missing"))
    with pytest.raises(ValueError):
        sources.locate("--upload-pack=evil")
    with pytest.raises(ValueError):
        sources.locate(str(tmp_path))  # a folder, but not a repository


def test_cli_builds_without_serving(repo, tmp_path, capsys):
    store = str(tmp_path / "cli.rl")
    assert main(["--store", store, "open", str(repo), "--no-serve"]) == 0
    assert "built " in capsys.readouterr().out
    assert main(["--store", store, "open", str(repo), "--no-serve"]) == 0
    assert "up to date" in capsys.readouterr().out


def test_pasted_urls_get_their_scheme_back():
    assert sources.normalise(" github.com/pallets/click ") == "https://github.com/pallets/click"
    assert sources.normalise("www.github.com/a/b") == "https://github.com/a/b"
    assert sources.normalise("~/code/app") == "~/code/app"
