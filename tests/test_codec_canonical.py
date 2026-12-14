"""Canonical JSON, commits and the book Merkle tree."""
import hashlib

import pytest

from lifeline.codec.canonical import canonical_json, dec, evidence_commit, fixed, terms_commit
from lifeline.codec.merkle import EMPTY, leaf_hash, merkle_proof, merkle_root, node_hash, verify_proof


def test_canonical_sorted_compact_utf8():
    assert canonical_json({"b": 1, "a": [True, None, "x"], "é": "ü"}) == '{"a":[true,null,"x"],"b":1,"é":"ü"}'.encode()
    # RFC 8785 sorts by UTF-16 code units: U+1F600 (surrogate 0xD83D) sorts BEFORE U+E000
    pua = chr(0xE000)
    assert canonical_json({pua: 2, "\U0001F600": 1}).decode() == '{"\U0001F600":1,"' + pua + '":2}'
    assert canonical_json({"k": "e\u0301"}) == canonical_json({"k": "\u00e9"})  # NFC


@pytest.mark.parametrize("bad", [1.5, b"x", {1: 2}, object()])
def test_canonical_rejects(bad):
    with pytest.raises(TypeError):
        canonical_json({"v": bad})


def test_dec_and_fixed():
    assert dec(0.000123456789012345) == "0.000123456789012"
    assert dec(1234567890123456) == "1234567890120000"
    assert dec(0) == "0" and dec("1.50") == "1.5"
    assert fixed(0.1, 6) == "0.100000"


def test_commits_domain_separated():
    doc = {"a": 1}
    assert terms_commit(doc) == hashlib.sha256(b"LIFELINE_TERMS_V1\x00" + b'{"a":1}').digest()
    assert evidence_commit(doc) == hashlib.sha256(b"LIFELINE_EVIDENCE_V1\x00" + b'{"a":1}').digest()


@pytest.mark.parametrize("n", [1, 2, 3, 5, 8, 13])
def test_merkle_proofs(n):
    recs = [{"id": i} for i in range(n)]
    leaves = [leaf_hash(r) for r in recs]
    root = merkle_root(leaves)
    for i in range(n):
        assert verify_proof(leaves[i], i, merkle_proof(leaves, i), root)
    assert not verify_proof(leaf_hash({"id": 999}), 0, merkle_proof(leaves, 0), root)
    if n > 1:
        assert not verify_proof(leaves[0], 1, merkle_proof(leaves, 0), root)


def test_merkle_shape():
    a, b, c = (leaf_hash({"i": i}) for i in range(3))
    assert leaf_hash({"i": 0}) == hashlib.sha256(b'\x00{"i":0}').digest()
    assert merkle_root([]) == EMPTY
    assert merkle_root([a]) == a
    assert merkle_root([a, b]) == node_hash(a, b)
    assert merkle_root([a, b, c]) == node_hash(node_hash(a, b), node_hash(c, EMPTY))
