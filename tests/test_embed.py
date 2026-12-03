import math

from blast_radius.embed import DIM, embed, function_text, tokens


def test_tokens_split_identifiers():
    assert tokens("verifySignature_with_TTL") == ["verify", "signature", "ttl"]


def test_vectors_are_normalised_and_deterministic():
    v = embed("parse the order payload")
    assert len(v) == DIM
    assert math.isclose(sum(x * x for x in v), 1.0, rel_tol=1e-9)
    assert v == embed("parse the order payload")


def test_empty_text_is_zero_vector():
    assert embed("") == [0.0] * DIM


def test_related_text_scores_higher():
    def cos(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    q = embed("summarise monthly orders")
    near = embed(function_text("monthly", "monthly", "src/shop/reports.py", "Summarise orders per month."))
    far = embed(function_text("_write", "FileStore._write", "src/shop/core.py", ""))
    assert cos(q, near) > cos(q, far)
