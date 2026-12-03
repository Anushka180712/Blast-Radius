from blast_radius import gitlog


def test_mine_attributes_changes_to_functions(repo):
    commits = gitlog.mine(str(repo))
    assert len(commits) == 5
    newest = commits[0]
    assert newest.subject == "Add yearly report"
    assert ("src/shop/reports.py", "yearly") in newest.functions

    fixes = [c for c in commits if c.fixes]
    assert len(fixes) == 3
    for c in fixes:
        assert ("src/shop/core.py", "parse") in c.functions
        assert ("src/shop/core.py", "normalize") not in c.functions
        assert set(c.files) == {"src/shop/core.py", "tests/test_api.py"}
    assert {n for c in fixes for n in c.issues} == {10, 11, 12}


def test_head_info(repo):
    info = gitlog.head_info(str(repo))
    assert len(info["head"]) == 40
    assert info["url"] == ""


def test_not_a_repository(tmp_path):
    assert gitlog.mine(str(tmp_path)) == []
    assert gitlog.head_info(str(tmp_path)) == {}


def test_issue_pattern_ignores_urls_and_anchors():
    assert gitlog.ISSUE_RE.findall("fixes #12, see #7") == ["12", "7"]
    assert gitlog.ISSUE_RE.findall("docs/page#3 and a#4") == []


def test_public_url_drops_credentials():
    assert gitlog.public_url("https://user:ghp_secret@github.com/o/r.git") == "https://github.com/o/r.git"
    assert gitlog.public_url("https://github.com/o/r") == "https://github.com/o/r"
    assert gitlog.public_url("git@github.com:o/r.git") == "git@github.com:o/r.git"
    assert gitlog.public_url("") == ""
