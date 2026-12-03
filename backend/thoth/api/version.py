from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version

from fastapi import APIRouter

router = APIRouter(prefix="/api/version", tags=["version"])

PACKAGE_NAME = "thoth"


def get_version() -> str | None:
    """pyproject.toml の version（パッケージのメタデータ）を返す。取得できなければ None。"""
    try:
        return package_version(PACKAGE_NAME)
    except PackageNotFoundError:
        return None


@router.get("")
def version() -> dict[str, str | None]:
    return {"version": get_version()}
