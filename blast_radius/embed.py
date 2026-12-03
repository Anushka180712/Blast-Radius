"""A small, dependency-free text embedder for code search.

Vectors are built with the hashing trick over identifier sub-words and
character trigrams, then L2-normalised. It measures shared vocabulary rather
than meaning, which is a good fit for code: ``"verify the signature"`` should
find ``Signer.verify_signature``. Swapping in a learned model only requires
producing vectors of the same dimension.
"""

from __future__ import annotations

import hashlib
import math
import re

DIM = 256
_WORD = re.compile(r"[A-Za-z][a-z]+|[A-Z]+(?![a-z])|\d+")
_STOPWORDS = "a an and are as at be by for from if in into is it of on or that the this to with self cls none return"
_STOP = frozenset(_STOPWORDS.split())


def tokens(text: str) -> list[str]:
    words = [w.lower() for w in _WORD.findall(text.replace("_", " "))]
    return [w for w in words if w not in _STOP and len(w) > 1]


def _bucket(feature: str) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    value = int.from_bytes(digest, "little")
    return value % DIM, (1.0 if (value >> 63) & 1 else -1.0)


def embed(text: str) -> list[float]:
    vec = [0.0] * DIM
    for word in tokens(text):
        idx, sign = _bucket("w:" + word)
        vec[idx] += 2.0 * sign
        padded = f"^{word}$"
        for i in range(len(padded) - 2):
            idx, sign = _bucket("t:" + padded[i : i + 3])
            vec[idx] += 0.5 * sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        return vec
    return [v / norm for v in vec]


def function_text(name: str, qualname: str, path: str, doc: str) -> str:
    """The text a function is indexed by: its names count twice, the docstring once."""
    return f"{qualname} {name} {path.rsplit('/', 1)[-1][:-3]} {doc}"
