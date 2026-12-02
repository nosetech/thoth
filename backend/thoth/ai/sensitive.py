"""機密情報らしき文字列の検出（#20）。

AI の分析結果とは別に、ルールベースでも検出する（AI の見落としを補う。決定的で、結果の値は常に
伏せ字にして保存・表示・通知する）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 種別: api_key / token / password / private_key / other
KINDS = ("api_key", "token", "password", "private_key", "other")

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}")),
    ("api_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}")),
    ("token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}")),
    ("token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("token", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    ("token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]{16,}=*")),
    (
        "api_key",
        re.compile(
            r"(?i)\b[\w.\-]*(?:api[_\-]?key|apikey|secret[_\-]?key|access[_\-]?key)\b\s*[=:]\s*[\"']?[^\s\"',;]{8,}"
        ),
    ),
    (
        "token",
        re.compile(r"(?i)\b[\w.\-]*(?:token|secret)\b\s*[=:]\s*[\"']?[^\s\"',;]{8,}"),
    ),
    (
        "password",
        re.compile(r"(?i)\b[\w.\-]*(?:password|passwd|pwd)\b\s*[=:]\s*[\"']?[^\s\"',;]{3,}"),
    ),
    ("password", re.compile(r"(?i)://[^/\s:@]+:[^/\s@]{3,}@")),
]
MAX_FINDINGS = 20
EXCERPT_LIMIT = 200


@dataclass(frozen=True)
class Finding:
    kind: str
    excerpt: str  # 値を伏せ字にした抜粋
    count: int = 1

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "excerpt": self.excerpt, "count": self.count}


def mask_value(value: str) -> str:
    """値を伏せ字にする（先頭 2 文字だけ残し、長さは隠す）。"""
    return (value[:2] if len(value) > 8 else "") + "●●●●"


def redact(text: str) -> str:
    """行内の機密情報らしき部分を伏せ字にした文字列を返す。"""
    out = text
    for _kind, pat in _PATTERNS:
        out = pat.sub(lambda m: _mask_match(m.group(0)), out)
    return out


def _mask_match(s: str) -> str:
    # key=value 形式は値だけを伏せる。それ以外は全体を伏せる
    m = re.match(r"^(.*?[=:]\s*[\"']?)(.+)$", s, re.DOTALL)
    if m and not s.startswith(("-----", "eyJ", "sk-", "AKIA", "AIza")):
        return m.group(1) + mask_value(m.group(2))
    return mask_value(s)


def scan(lines: list[str]) -> list[Finding]:
    """ログ行から機密情報らしき文字列を探す。同じ種別・同じ伏せ字の抜粋は件数にまとめる。"""
    found: dict[tuple[str, str], int] = {}
    for line in lines:
        seen: set[str] = set()
        for kind, pat in _PATTERNS:
            if kind not in seen and pat.search(line):  # 1 行に複数の種別があれば種別ごとに記録
                seen.add(kind)
                key = (kind, redact(" ".join(line.split()))[:EXCERPT_LIMIT])
                found[key] = found.get(key, 0) + 1
    return [Finding(k, ex, n) for (k, ex), n in list(found.items())[:MAX_FINDINGS]]
