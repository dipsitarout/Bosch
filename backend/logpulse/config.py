"""Central configuration for LogPulse.

All paths are derived from LOGPULSE_HOME (defaults to the repository root) so the
application can be relocated without code changes.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_env_file(path: Path) -> None:
    """Read KEY=VALUE lines from .env (git-ignored) without overriding variables that are already set (an empty value set
    on purpose, e.g. by the offline check, also wins). Docker passes the same file via env_file. Values are never logged."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if k and k not in os.environ:
            os.environ[k] = v


_load_env_file(REPO_ROOT / ".env")
HOME = Path(os.environ.get("LOGPULSE_HOME", REPO_ROOT))

DATA_DIR = Path(os.environ.get("LOGPULSE_DATA_DIR", HOME / "data"))
RAW_DIR = DATA_DIR / "raw"                 # original, unmodified BGL.log lives here
PROCESSED_DIR = DATA_DIR / "processed"     # parquet tables derived from the real log
MODEL_DIR = DATA_DIR / "models"            # trained model artefacts
REPORT_DIR = DATA_DIR / "reports"          # evaluation outputs / JSON summaries
SYNTHETIC_DIR = DATA_DIR / "synthetic"     # SYNTHETIC scenarios — never mixed with real data
FRONTEND_DIST = HOME / "frontend" / "dist"

EXPECTED_FILENAME = "BGL.log"
PARSER_VERSION = "1.2.0"
PIPELINE_VERSION = "1.0.0"


@dataclass
class PipelineConfig:
    """Processing configuration. Persisted into the manifest for reproducibility."""

    chunk_lines: int = 500_000
    # Drain template miner
    drain_depth: int = 4
    drain_similarity: float = 0.5
    drain_max_children: int = 100
    # Time windows
    window_minutes: int = 5
    # Incident (episode) construction: alerts of the same category separated by
    # more than this gap start a new episode.
    episode_gap_minutes: int = 60      # an onset requires >= 60 min without alerts (of that scope)
    # Major incident definition (prediction target)
    major_min_midplanes: int = 8
    major_min_records: int = 1000
    # Prediction task
    horizon_minutes: int = 60          # predict major-incident onset within next H minutes
    lookback_windows: int = 12         # 12 x 5 min = 1 h lookback for rolling features
    top_templates: int = 150           # template features used by the models
    # Discovery period = first half of the timeline; evaluation = second half (walk-forward)
    discovery_fraction: float = 0.5
    random_seed: int = 42

    def to_dict(self) -> dict:
        return asdict(self)


CONFIG = PipelineConfig()


def ensure_dirs() -> None:
    for d in (RAW_DIR, PROCESSED_DIR, MODEL_DIR, REPORT_DIR, SYNTHETIC_DIR):
        d.mkdir(parents=True, exist_ok=True)
