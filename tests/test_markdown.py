from pathlib import Path

from blast_radius import render
from blast_radius.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_impact_as_a_comment(store_path, capsys):
    assert main(["--store", store_path, "impact", "parse", "--markdown"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(render.MARKDOWN_MARKER)
    assert "### Blast radius: risk " in out
    assert "| `handle` | direct |" in out
    assert "```\npytest " in out
    assert "\x1b[" not in out


def test_text_from_history_cannot_ping_or_inject():
    assert render._md("thanks @carol <script>x</script> | *bold*") == (
        "thanks &#64;carol &lt;script&gt;x&lt;/script&gt; \\| \\*bold\\*"
    )
    assert render._md("two\nlines") == "two lines"


def test_a_diff_with_no_python_still_gets_a_comment(store_path, repo, capsys):
    args = ["--store", store_path, "diff", "--repo", str(repo)]
    assert main([*args, "--markdown"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(render.MARKDOWN_MARKER)
    assert "touches no Python function" in out
    assert main(args) == 2  # without --markdown it is still an error


def test_the_action_finds_its_own_comment():
    action = (ROOT / "action.yml").read_text()
    assert f"marker='{render.MARKDOWN_MARKER}'" in action
    assert "### Blast radius: risk" in action
