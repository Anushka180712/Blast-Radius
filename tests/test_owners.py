import pytest

from blast_radius.owners import owners_of, parse

RULES = parse(
    """
# comment
*                 @everyone
*.md              @docs
/src/             @core
src/shop/api.py   @api-team @alice someone@example.com
docs/**/*.py      @docs-code
build/            @release   # trailing comment
/src/shop/legacy.py
"""
)


@pytest.mark.parametrize(
    "path, owners",
    [
        ("setup.py", ["@everyone"]),
        ("README.md", ["@docs"]),
        ("guide/intro.md", ["@docs"]),
        ("src/shop/core.py", ["@core"]),
        ("src/shop/api.py", ["@api-team", "@alice"]),
        ("docs/a/b/conf.py", ["@docs-code"]),
        ("tools/build/run.py", ["@release"]),
        ("src/shop/legacy.py", []),  # listed with no owners: deliberately unowned
    ],
)
def test_last_matching_rule_wins(path, owners):
    assert owners_of(path, RULES)[0] == owners


def test_anchored_patterns_stay_at_the_root():
    rules = parse("/src/ @core\n")
    assert owners_of("vendor/src/x.py", rules) == ([], None)
