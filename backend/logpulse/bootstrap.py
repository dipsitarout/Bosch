"""First-start data bootstrap for hosted deployments (Render / Railway).

Processing the complete BGL.log peaks at ~8.5 GiB RAM, but serving the processed result needs ~1-1.5 GiB. So a hosted instance
does not reprocess: on first start it downloads a bundle of the already-processed data (made with `python -m logpulse.bootstrap
--make <out.tar.gz>` on a machine that processed BGL.log) and unpacks it into LOGPULSE_DATA_DIR (a persistent disk).

  LOGPULSE_DATA_BUNDLE_URL     https URL of the .tar.gz bundle
  LOGPULSE_DATA_BUNDLE_SHA256  its SHA-256 (required: the bundle is rejected if it does not match)

Nothing happens when the data is already present or no URL is set. Extraction is restricted to regular files and directories
inside the data directory (no links, no absolute paths, no '..').
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from .config import DATA_DIR

INCLUDE = ("processed", "models", "reports")          # raw BGL.log, exports and the local SQLite audit DB are NOT bundled
MARKER = Path("processed") / "records.parquet"


SKIP = ("reports/test_runs",)                          # raw test logs: local machine paths, not needed to serve


def _skip_local(ti: tarfile.TarInfo):
    if any(ti.name == s or ti.name.startswith(s + "/") for s in SKIP):
        return None
    ti.uid = ti.gid = 0; ti.uname = ti.gname = ""          # no local account names in the archive
    return ti


def make(out: str) -> str:
    """Pack the processed data into a .tar.gz and return its SHA-256."""
    with tarfile.open(out, "w:gz") as tf:
        for d in INCLUDE:
            p = DATA_DIR / d
            if not p.is_dir():
                raise SystemExit(f"missing {p} — process BGL.log first")
            tf.add(p, arcname=d, filter=_skip_local)
    h = _sha256(Path(out))
    print(f"wrote {out} ({Path(out).stat().st_size / 2**20:.0f} MiB)\nsha256 {h}")
    return h


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _safe_members(tf: tarfile.TarFile, root: Path):
    root = root.resolve()
    for m in tf.getmembers():
        if not (m.isfile() or m.isdir()):
            raise ValueError(f"bundle entry {m.name!r} is not a regular file or directory")
        if m.name.split("/")[0] not in INCLUDE:
            raise ValueError(f"unexpected bundle entry {m.name!r}")
        if not (root / m.name).resolve().is_relative_to(root):
            raise ValueError(f"bundle entry {m.name!r} escapes the data directory")
        yield m


def ensure() -> str:
    if (DATA_DIR / MARKER).exists():
        return "data already present"
    url = os.environ.get("LOGPULSE_DATA_BUNDLE_URL", "").strip()
    want = os.environ.get("LOGPULSE_DATA_BUNDLE_SHA256", "").strip().lower()
    if not url:
        return "no LOGPULSE_DATA_BUNDLE_URL — start empty (upload BGL.log from Dataset Setup)"
    if not url.startswith("https://") or len(want) != 64:
        raise SystemExit("LOGPULSE_DATA_BUNDLE_URL must be https and LOGPULSE_DATA_BUNDLE_SHA256 a 64-hex SHA-256")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as tmp:
        tgz = Path(tmp) / "bundle.tar.gz"
        print(f"downloading data bundle …", flush=True)
        with urllib.request.urlopen(url, timeout=120) as r, open(tgz, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
        got = _sha256(tgz)
        if got != want:
            raise SystemExit(f"data bundle SHA-256 mismatch (got {got[:16]}…) — not extracted")
        stage = Path(tmp) / "x"
        with tarfile.open(tgz, "r:gz") as tf:
            tf.extractall(stage, members=list(_safe_members(tf, stage)), filter="data")
        for d in INCLUDE:
            if (DATA_DIR / d).exists():
                shutil.rmtree(DATA_DIR / d)
            shutil.move(str(stage / d), str(DATA_DIR / d))
    return f"data bundle verified and unpacked into {DATA_DIR}"


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--make":
        make(sys.argv[2])
    else:
        print(ensure(), flush=True)
