"""Merkle tree for forward-book commits.

leaf  = SHA-256(0x00 ‖ canonical JSON(record))
node  = SHA-256(0x01 ‖ left ‖ right)
The tree is ordered by leaf index (the order records were committed) and padded to the next power of
two with EMPTY = SHA-256(0x00 ‖ "LIFELINE_BOOK_EMPTY"). No sorted pairs, no odd-node promotion.
A single-leaf tree has root == that leaf. An empty tree has root == EMPTY.
A proof is the list of sibling hashes bottom-up; the leaf index gives the left/right side.
"""
from __future__ import annotations

from typing import Any

from .canonical import canonical_json, sha256

EMPTY = sha256(b"\x00LIFELINE_BOOK_EMPTY")


def leaf_hash(record: Any) -> bytes:
    return sha256(b"\x00" + canonical_json(record))


def node_hash(left: bytes, right: bytes) -> bytes:
    return sha256(b"\x01" + left + right)


def _levels(leaves: list[bytes]) -> list[list[bytes]]:
    if not leaves:
        return [[EMPTY]]
    n = 1
    while n < len(leaves):
        n *= 2
    level = list(leaves) + [EMPTY] * (n - len(leaves))
    levels = [level]
    while len(level) > 1:
        level = [node_hash(level[i], level[i + 1]) for i in range(0, len(level), 2)]
        levels.append(level)
    return levels


def merkle_root(leaves: list[bytes]) -> bytes:
    return _levels(leaves)[-1][0]


def merkle_proof(leaves: list[bytes], index: int) -> list[bytes]:
    if not 0 <= index < len(leaves):
        raise IndexError("leaf index out of range")
    proof = []
    for level in _levels(leaves)[:-1]:
        proof.append(level[index ^ 1])
        index //= 2
    return proof


def verify_proof(leaf: bytes, index: int, proof: list[bytes], root: bytes) -> bool:
    h = leaf
    for sib in proof:
        h = node_hash(h, sib) if index % 2 == 0 else node_hash(sib, h)
        index //= 2
    return index == 0 and h == root
