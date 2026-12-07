"""Drain log template miner (He et al., ICWS 2017), implemented from the paper.

Messages are first masked (see parser.mask_message) so typed placeholders such as
<NUM>, <HEX>, <LOC> are already constant. Drain then groups masked messages by
token count and a fixed-depth prefix tree, and merges messages whose positional
token similarity exceeds `sim_threshold`. Positions that differ become <*>.

Cluster ids are stable once assigned (a cluster's template may become more
general, but its id never changes), so ids can be written to storage incrementally.
"""
from __future__ import annotations

from dataclasses import dataclass, field

WILDCARD = "<*>"


def _has_digit(tok: str) -> bool:
    return any(c.isdigit() for c in tok)


@dataclass
class Cluster:
    cid: int
    tokens: list[str]
    size: int = 0

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


@dataclass
class _Node:
    children: dict = field(default_factory=dict)
    clusters: list = field(default_factory=list)


class Drain:
    def __init__(self, depth: int = 4, sim_threshold: float = 0.5, max_children: int = 100):
        if depth < 3:
            raise ValueError("depth must be >= 3")
        self.depth = depth - 2  # number of prefix-token levels
        self.st = sim_threshold
        self.max_children = max_children
        self.root = _Node()
        self.clusters: list[Cluster] = []
        self._cache: dict[str, int] = {}

    # -- public -----------------------------------------------------------
    def add(self, masked: str) -> int:
        """Return the cluster id for a masked message, creating/merging clusters as needed."""
        cid = self._cache.get(masked)
        if cid is not None:
            self.clusters[cid].size += 1
            return cid
        tokens = masked.split() or ["<EMPTY>"]
        leaf = self._leaf(tokens)
        best, best_sim = None, -1.0
        for c in leaf.clusters:
            sim = self._sim(c.tokens, tokens)
            if sim > best_sim:
                best, best_sim = c, sim
        if best is not None and best_sim >= self.st:
            best.tokens = [a if a == b else WILDCARD for a, b in zip(best.tokens, tokens)]
            best.size += 1
            cid = best.cid
        else:
            c = Cluster(cid=len(self.clusters), tokens=list(tokens), size=1)
            self.clusters.append(c)
            leaf.clusters.append(c)
            cid = c.cid
        self._cache[masked] = cid
        return cid

    def match(self, masked: str) -> int | None:
        """Read-only lookup used at inference time (e.g. for SYNTHETIC streams)."""
        cid = self._cache.get(masked)
        if cid is not None:
            return cid
        tokens = masked.split() or ["<EMPTY>"]
        best, best_sim = None, -1.0
        for c in self.clusters:
            if len(c.tokens) != len(tokens):
                continue
            sim = self._sim(c.tokens, tokens)
            if sim > best_sim:
                best, best_sim = c, sim
        return best.cid if best is not None and best_sim >= self.st else None

    def export(self) -> list[dict]:
        return [{"cid": c.cid, "template": c.template, "size": c.size} for c in self.clusters]

    def state(self) -> dict:
        return {
            "depth": self.depth + 2,
            "st": self.st,
            "max_children": self.max_children,
            "clusters": [c.tokens for c in self.clusters],
            "cache": self._cache,
        }

    @classmethod
    def from_state(cls, st: dict) -> "Drain":
        d = cls(st["depth"], st["st"], st["max_children"])
        for i, toks in enumerate(st["clusters"]):
            c = Cluster(cid=i, tokens=list(toks), size=0)
            d.clusters.append(c)
            d._leaf(toks).clusters.append(c)
        d._cache = dict(st["cache"])
        return d

    # -- internals --------------------------------------------------------
    @staticmethod
    def _sim(tpl: list[str], toks: list[str]) -> float:
        same = 0
        for a, b in zip(tpl, toks):
            if a == WILDCARD:
                continue
            if a == b:
                same += 1
        return same / len(toks)

    def _leaf(self, tokens: list[str]) -> _Node:
        node = self.root.children.setdefault(len(tokens), _Node())
        for tok in tokens[: self.depth]:
            key = WILDCARD if _has_digit(tok) else tok
            if key in node.children:
                node = node.children[key]
            elif WILDCARD in node.children and len(node.children) >= self.max_children:
                node = node.children[WILDCARD]
            elif len(node.children) + 1 >= self.max_children:
                node = node.children.setdefault(WILDCARD, _Node())
            else:
                node = node.children.setdefault(key, _Node())
        return node
