import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path

from fastapi.testclient import TestClient

from thoth.api import version as version_api
from thoth.main import app


def _pyproject_version() -> str:
    path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with path.open("rb") as f:
        return tomllib.load(f)["project"]["version"]


def test_version_returns_pyproject_version():
    res = TestClient(app).get("/api/version")
    assert res.status_code == 200
    assert res.json() == {"version": _pyproject_version()}


def test_version_returns_null_when_package_not_found(monkeypatch):
    def raise_not_found(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(version_api, "package_version", raise_not_found)
    res = TestClient(app).get("/api/version")
    assert res.status_code == 200
    assert res.json() == {"version": None}
