"""Which files are source code, and how to find the functions in one version of a file.

Python is read with the standard library; JavaScript and TypeScript with tree-sitter
(``jsparse``). Everything that maps lines to functions (history, ``blast diff``, the guard)
asks here, so a language added here is supported everywhere.
"""

from __future__ import annotations

from . import jsparse
from .pyparse import function_ranges as _python_ranges

EXTENSIONS = (".py", *jsparse.EXTENSIONS)
GIT_PATHSPECS = [f"*{e}" for e in EXTENSIONS]


def is_source(path: str) -> bool:
    return path.endswith(".py") or jsparse.is_source(path)


def ranges_for(path: str, source: str) -> list[tuple[int, int, str]]:
    if path.endswith(".py"):
        return _python_ranges(source)
    if jsparse.is_source(path):
        return jsparse.function_ranges(source, path)
    return []
