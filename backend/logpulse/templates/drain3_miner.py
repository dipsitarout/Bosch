"""Drain3 template mining (https://github.com/logpai/Drain3), used as LogPulse's template engine of record.

Input to Drain3 is the *masked* message produced by `ingest.parser.mask_message` (tested in tests/test_parser.py):
variable fields are already typed placeholders (<LOC>, <IP>, <MAC>, <HEX>, <PATH>, <NUM>). Drain3 then
groups masked messages into clusters; any further token it generalises becomes "<*>".

Assignment rule: each distinct masked message is sent to Drain3 once, in order of first appearance in BGL.log.
Later records with an identical masked message reuse that cluster id (same as Drain3 matching an identical
string to its existing cluster). Cluster ids are Drain3's own (1, 2, 3, ... in creation order); template_id =
cluster_id - 1 and event_id = "E<cluster_id>".
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import version

from drain3 import TemplateMiner
from drain3.template_miner_config import TemplateMinerConfig

ENGINE = "Drain3"


@dataclass
class ClusterView:
    cid: int            # 0-based template_id
    cluster_id: int     # Drain3 cluster id
    template: str
    size: int           # number of distinct masked messages Drain3 saw for this cluster


class Drain3Miner:
    def __init__(self, depth: int, sim_th: float, max_children: int, max_clusters: int | None = None,
                 parametrize_numeric_tokens: bool = True, extra_delimiters: list[str] | None = None):
        cfg = TemplateMinerConfig()
        cfg.drain_depth = depth
        cfg.drain_sim_th = sim_th
        cfg.drain_max_children = max_children
        cfg.drain_max_clusters = max_clusters
        cfg.parametrize_numeric_tokens = parametrize_numeric_tokens
        cfg.drain_extra_delimiters = list(extra_delimiters or [])
        cfg.masking_instructions = []          # masking already applied by mask_message
        cfg.profiling_enabled = False
        self.cfg = cfg
        self.miner = TemplateMiner(persistence_handler=None, config=cfg)
        self._cache: dict[str, int] = {}
        self.change_log: dict[str, int] = {}

    # same interface as the previous in-house Drain
    def add(self, masked: str) -> int:
        cid = self._cache.get(masked)
        if cid is None:
            r = self.miner.add_log_message(masked)
            self.change_log[r["change_type"]] = self.change_log.get(r["change_type"], 0) + 1
            cid = int(r["cluster_id"]) - 1
            self._cache[masked] = cid
        return cid

    @property
    def clusters(self) -> list[ClusterView]:
        return sorted((ClusterView(c.cluster_id - 1, c.cluster_id, c.get_template(), c.size)
                       for c in self.miner.drain.clusters), key=lambda c: c.cid)

    def parameters(self) -> dict:
        c = self.cfg
        return {"engine": ENGINE, "drain3_version": version("drain3"), "depth": c.drain_depth,
                "similarity_threshold": c.drain_sim_th, "max_children": c.drain_max_children,
                "max_clusters": c.drain_max_clusters, "parametrize_numeric_tokens": c.parametrize_numeric_tokens,
                "extra_delimiters": c.drain_extra_delimiters, "drain3_masking": "none (pre-masked by mask_message)",
                "preprocessing_masks": ["<LOC>", "<IP>", "<MAC>", "<HEX>", "<PATH>", "<NUM>"],
                "wildcard": "<*>"}

    def state(self) -> dict:
        return {"parameters": self.parameters(), "change_log": self.change_log,
                "n_distinct_masked_messages": len(self._cache),
                "clusters": [{"cluster_id": c.cluster_id, "template_id": c.cid, "template": c.template, "size": c.size}
                             for c in self.clusters],
                "assignments": self._cache}
