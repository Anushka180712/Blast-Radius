import re
from pathlib import Path

from blast_radius import site
from blast_radius.cli import main


def test_snapshot_links_only_to_pages_it_wrote(db, tmp_path):
    out = tmp_path / "site"
    result = site.build(db, str(out), limit=5)
    pages = {p.name for p in (out / "f").iterdir()}
    assert result["pages"] == len(pages) >= 3
    home = (out / "index.html").read_text()
    assert "A static snapshot with" in home
    assert "/radius?" not in home and "/api/suggest" not in home
    for href in re.findall(r'href="(f/[^"]+)"', home):
        assert (out / href).is_file(), href
    report = (out / "f" / next(iter(pages))).read_text()
    assert 'href="../index.html"' in report
    assert '"live":false' in report and '"pages":{' in report


def test_cli(store_path, tmp_path, capsys):
    out = tmp_path / "site"
    assert main(["--store", store_path, "site", str(out), "--pages", "3"]) == 0
    assert "front page" in capsys.readouterr().out
    assert Path(out / "index.html").is_file()
