#!/usr/bin/env python3
"""Apply one active stable update candidate to the version lock."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


TOKEN_PATTERNS = (
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]+\b"),
    re.compile(r"\bBearer\s+[^\s,;]+", re.IGNORECASE),
)
HTTP_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
POSIX_PATH_PATTERN = re.compile(r"(?<![\w:])/(?:[^/\s:]+/)*[^/\s:]+")
WINDOWS_PATH_PATTERN = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s]+\\)*[^\\\s]+")
SENSITIVE_QUERY_KEY = re.compile(
    r"(?:token|secret|password|passwd|api[_-]?key|auth)", re.IGNORECASE
)


def _safe_component(value: object, label: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z._-]+", "-", str(value)).strip("-._")
    safe = re.sub(r"\.{2,}", ".", safe)
    if not safe:
        raise ValueError(f"{label} has no safe branch-name characters")
    return safe


def branch_key(name: str, version: str) -> str:
    """Return a deterministic Git-safe branch key for a candidate."""
    safe_name = _safe_component(name, "tool name")
    safe_version = _safe_component(version, "version")
    if safe_version.lower().endswith(".lock"):
        safe_version += "-version"
    return f"automation/update-{safe_name}-{safe_version}"


def _candidate(report: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    sources = report.get("sources")
    if not isinstance(sources, list):
        raise ValueError("report sources must be a list")
    matches = [
        item
        for item in sources
        if isinstance(item, Mapping) and item.get("name") == name
    ]
    if (
        len(matches) != 1
        or matches[0].get("status") != "update"
        or matches[0].get("active") is not True
    ):
        raise ValueError(f"{name} is not an active stable update candidate")
    return matches[0]


def apply_candidate(
    lock: dict[str, Any], report: Mapping[str, Any], name: str
) -> dict[str, Any]:
    """Replace exactly one existing lock source with its stable candidate."""
    sources = lock.get("sources")
    if lock.get("schema_version") != 2 or not isinstance(sources, dict):
        raise ValueError("lock must use schema_version 2 and contain sources")
    if name not in sources:
        raise ValueError(f"{name} is not present in the version lock")

    item = _candidate(report, name)
    latest = item.get("latest")
    if not isinstance(latest, Mapping):
        raise ValueError(f"{name} has no stable version payload")
    fields = {
        "url": item.get("url"),
        "version": latest.get("version"),
        "revision": latest.get("revision"),
        "source_kind": latest.get("source_kind"),
    }
    if not all(isinstance(value, str) and value for value in fields.values()):
        raise ValueError(f"{name} candidate fields must be non-empty strings")

    sources[name] = fields
    return lock


def _sanitize_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        hostname = parts.hostname or ""
        netloc = hostname
        if parts.port is not None:
            netloc = f"{hostname}:{parts.port}"
        query = urlencode(
            [
                (
                    key,
                    "[redacted]"
                    if SENSITIVE_QUERY_KEY.search(key)
                    or item.startswith("/")
                    or re.match(r"^[A-Za-z]:\\", item)
                    else item,
                )
                for key, item in parse_qsl(parts.query, keep_blank_values=True)
            ]
        )
        return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    except (TypeError, ValueError):
        return "[redacted-url]"


def _public_text(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").replace("`", "'")
    for pattern in TOKEN_PATTERNS:
        text = pattern.sub("[redacted-token]", text)

    urls: list[str] = []

    def preserve_url(match: re.Match[str]) -> str:
        urls.append(_sanitize_url(match.group(0)))
        return f"PUBLICURL{len(urls) - 1}PLACEHOLDER"

    text = HTTP_URL_PATTERN.sub(preserve_url, text)
    text = POSIX_PATH_PATTERN.sub("[redacted-path]", text)
    text = WINDOWS_PATH_PATTERN.sub("[redacted-path]", text)
    for index, url in enumerate(urls):
        text = text.replace(f"PUBLICURL{index}PLACEHOLDER", url)
    return text


def render_pr_body(
    candidate: Mapping[str, Any], approved: Mapping[str, Any]
) -> str:
    """Render stable, prerelease, and local-apply review evidence."""
    latest = candidate["latest"]
    prereleases = ", ".join(
        _public_text(version) for version in candidate.get("prereleases", [])
    ) or "없음"
    name = _public_text(candidate["name"])
    return "\n".join(
        [
            f"- 도구: `{name}`",
            "- 이전 버전: "
            f"`{_public_text(approved.get('version', approved.get('revision', '-')))}`",
            f"- 새 안정 버전: `{_public_text(latest['version'])}`",
            f"- 확인 방식: `{_public_text(latest['source_kind'])}`",
            f"- 원문: {_public_text(latest['url'])}",
            f"- 제외한 시험판: {prereleases}",
            "",
            "병합 뒤 로컬 반영:",
            "```bash",
            f"toolbox update {name} --lock versions.lock.json",
            "toolbox doctor",
            "```",
            "",
            "자동 merge하지 않습니다.",
        ]
    ) + "\n"


def _read_object(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read {label}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tool", required=True)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--body-output", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        report = _read_object(args.report, "version report")
        lock = _read_object(args.lock, "version lock")
        candidate = _candidate(report, args.tool)
        approved = lock.get("sources", {}).get(args.tool)
        if not isinstance(approved, Mapping):
            raise ValueError(f"{args.tool} is not present in the version lock")
        updated = apply_candidate(lock, report, args.tool)
        body = render_pr_body(candidate, approved)
        key = branch_key(args.tool, candidate["latest"]["version"])
        lock_payload = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
        args.lock.write_text(lock_payload, encoding="utf-8")
        args.body_output.write_text(body, encoding="utf-8")
        print(key)
        return 0
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(_public_text(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
