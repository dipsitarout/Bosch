"""Hosted-deployment pieces: optional site password and the verified first-start data bundle."""
import base64
import hashlib
import io
import tarfile
from pathlib import Path

import pytest


def _basic(pw: str, user: str = "ops") -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


def test_password_guard(monkeypatch):
    from fastapi.testclient import TestClient
    from logpulse.api import app
    monkeypatch.setenv("LOGPULSE_PASSWORD", "s3cret-pass")
    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200                       # platform probe stays open
        r = c.get("/api/product")
        assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
        assert c.get("/", headers=_basic("wrong")).status_code == 401
        assert c.get("/api/product", headers={"Authorization": "Basic !!notb64"}).status_code == 401
        assert c.get("/api/product", headers=_basic("s3cret-pass")).status_code == 200
    monkeypatch.delenv("LOGPULSE_PASSWORD")
    with TestClient(app) as c:
        assert c.get("/api/product").status_code == 200                       # no password set → open, as before


def _bundle(tmp: Path, extra: tarfile.TarInfo | None = None) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in (("processed/records.parquet", b"PAR1"), ("models/m.joblib", b"m"), ("reports/r.json", b"{}")):
            ti = tarfile.TarInfo(name); ti.size = len(data); tf.addfile(ti, io.BytesIO(data))
        if extra is not None:
            tf.addfile(extra, io.BytesIO(b"x" * extra.size))
    b = buf.getvalue()
    return b, hashlib.sha256(b).hexdigest()


@pytest.fixture
def boot(monkeypatch, tmp_path):
    from logpulse import bootstrap as B
    monkeypatch.setattr(B, "DATA_DIR", tmp_path / "data")
    served = {}
    monkeypatch.setattr(B.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(served["b"]))
    monkeypatch.setenv("LOGPULSE_DATA_BUNDLE_URL", "https://example.invalid/bundle.tar.gz")
    return B, served, tmp_path / "data"


def test_bundle_is_verified_and_unpacked(boot, monkeypatch, tmp_path):
    B, served, data = boot
    served["b"], sha = _bundle(tmp_path)
    monkeypatch.setenv("LOGPULSE_DATA_BUNDLE_SHA256", "0" * 64)
    with pytest.raises(SystemExit, match="mismatch"):
        B.ensure()
    assert not (data / "processed").exists()
    monkeypatch.setenv("LOGPULSE_DATA_BUNDLE_SHA256", sha)
    assert "verified" in B.ensure()
    assert (data / "processed" / "records.parquet").read_bytes() == b"PAR1" and (data / "reports" / "r.json").exists()
    assert B.ensure() == "data already present"


@pytest.mark.parametrize("name,kind", [("../evil.txt", tarfile.REGTYPE), ("processed/../../evil.txt", tarfile.REGTYPE),
                                       ("raw/BGL.log", tarfile.REGTYPE), ("processed/link", tarfile.SYMTYPE)])
def test_bundle_rejects_unsafe_entries(boot, monkeypatch, tmp_path, name, kind):
    B, served, data = boot
    ti = tarfile.TarInfo(name); ti.type = kind; ti.size = 0 if kind == tarfile.SYMTYPE else 1
    if kind == tarfile.SYMTYPE:
        ti.linkname = "/etc/passwd"
    served["b"], sha = _bundle(tmp_path, ti)
    monkeypatch.setenv("LOGPULSE_DATA_BUNDLE_SHA256", sha)
    with pytest.raises(ValueError):
        B.ensure()
    assert not (data / "processed").exists() and not (tmp_path / "evil.txt").exists()


def test_bundle_needs_https_and_sha(boot, monkeypatch):
    B, _, _ = boot
    monkeypatch.setenv("LOGPULSE_DATA_BUNDLE_URL", "http://example.invalid/b.tgz")
    monkeypatch.setenv("LOGPULSE_DATA_BUNDLE_SHA256", "a" * 64)
    with pytest.raises(SystemExit, match="https"):
        B.ensure()
