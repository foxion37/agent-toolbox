#!/usr/bin/env python3
"""Report remote versions and active stable update candidates."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.version_resolver import (  # noqa: E402
    UnsupportedVersion,
    VersionResolution,
    resolve_tool_version,
)
from toolbox_core import ToolboxError, load_registry, registry_digest  # noqa: E402


DEFAULT_REGISTRY = ROOT / "registry.json"
DEFAULT_LOCK = ROOT / "versions.lock.json"
DEFAULT_ACTIVE = ROOT / "active-tools.lock.json"
LOCK_SOURCE_FIELDS = {"url", "version", "revision", "source_kind"}
ACTIVE_SNAPSHOT_FIELDS = {
    "schema_version",
    "generated_at",
    "registry_digest",
    "active_tools",
}
Resolver = Callable[[Mapping[str, Any], str | None], VersionResolution]


TOKEN_PATTERNS = (
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]+\b"),
    re.compile(r"\bBearer\s+[^\s,;]+", re.IGNORECASE),
)
HTTP_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
POSIX_PATH_PATTERN = re.compile(r"(?<![\w:])/(?:[^/\s:]+/)*[^/\s:]+")
WINDOWS_PATH_PATTERN = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s]+\\)*[^\\\s]+")


def sanitize_public_error(value: object) -> str:
    """Remove local paths and common credentials from a public error string."""
    text = str(value)
    for pattern in TOKEN_PATTERNS:
        text = pattern.sub("[redacted-token]", text)

    urls: list[str] = []

    def preserve_url(match: re.Match[str]) -> str:
        urls.append(match.group(0))
        return f"PUBLICURL{len(urls) - 1}PLACEHOLDER"

    text = HTTP_URL_PATTERN.sub(preserve_url, text)
    text = POSIX_PATH_PATTERN.sub("[redacted-path]", text)
    text = WINDOWS_PATH_PATTERN.sub("[redacted-path]", text)
    for index, url in enumerate(urls):
        text = text.replace(f"PUBLICURL{index}PLACEHOLDER", url)
    return text


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ToolboxError(f"cannot read {label}: file is unavailable") from exc
    except json.JSONDecodeError as exc:
        raise ToolboxError(f"cannot read {label}: invalid JSON") from exc
    if not isinstance(data, dict):
        raise ToolboxError(f"{label} must be a JSON object")
    return data


def load_lock(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 2, "sources": {}}
    data = _read_json(path, "version lock")
    sources = data.get("sources")
    if data.get("schema_version") != 2 or not isinstance(sources, dict):
        raise ToolboxError(
            "version lock must use schema_version 2 and contain sources"
        )
    for name, source in sources.items():
        if not isinstance(name, str) or not isinstance(source, dict):
            raise ToolboxError("version lock source names and entries must be objects")
        if set(source) != LOCK_SOURCE_FIELDS:
            raise ToolboxError(
                f"version lock source {name} must contain exactly "
                "url, version, revision, and source_kind"
            )
        if not all(isinstance(source[field], str) for field in LOCK_SOURCE_FIELDS):
            raise ToolboxError(f"version lock source {name} fields must be strings")
    return data


def load_active_snapshot(path: Path) -> dict[str, Any]:
    try:
        data = _read_json(path, "active snapshot")
        if set(data) != ACTIVE_SNAPSHOT_FIELDS or data.get("schema_version") != 1:
            raise ToolboxError(
                "active snapshot must use schema_version 1 and contain only "
                "generated_at, registry_digest, and active_tools"
            )
        if not isinstance(data["generated_at"], str) or not isinstance(
            data["registry_digest"], str
        ):
            raise ToolboxError("active snapshot metadata must be strings")
        active_tools = data["active_tools"]
        if (
            not isinstance(active_tools, list)
            or not all(isinstance(name, str) for name in active_tools)
            or active_tools != sorted(set(active_tools))
        ):
            raise ToolboxError(
                "active snapshot active_tools must be a sorted unique list"
            )
        return data
    except ToolboxError as exc:
        return {
            "active_tools": [],
            "snapshot_error": sanitize_public_error(exc),
        }


def versioned_sources(registry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    sources: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for tool in registry["tools"]:
        if tool["disposition"] in {"disabled", "legacy-disabled", "remove"}:
            continue
        if tool["source"].get("managed_by"):
            continue
        name = str(tool["name"])
        if name in seen:
            raise ToolboxError(f"duplicate versioned source: {name}")
        seen.add(name)
        sources.append(tool)
    return sorted(sources, key=lambda item: str(item["name"]))


def _resolved_payload(resolution: VersionResolution) -> dict[str, str] | None:
    stable = resolution.stable
    if stable is None:
        return None
    return {
        "version": stable.version,
        "revision": stable.revision,
        "source_kind": stable.source_kind,
        "url": stable.url,
    }


def update_candidates(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not report["snapshot_valid"]:
        return []
    return sorted(
        [
            item
            for item in report["sources"]
            if item["active"] and item["status"] == "update"
        ],
        key=lambda item: item["name"],
    )


def check_versions(
    registry: Mapping[str, Any],
    lock: Mapping[str, Any],
    active: Mapping[str, Any],
    resolver: Resolver,
    token: str | None,
) -> dict[str, Any]:
    active_names = set(active.get("active_tools", []))
    raw_snapshot_error = active.get("snapshot_error")
    snapshot_error = (
        sanitize_public_error(raw_snapshot_error)
        if raw_snapshot_error is not None
        else None
    )
    if (
        snapshot_error is None
        and active.get("registry_digest") != registry_digest(registry)
    ):
        snapshot_error = "active snapshot registry digest does not match registry"
    snapshot_valid = snapshot_error is None
    locked_sources = lock["sources"]
    records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for tool in versioned_sources(registry):
        name = str(tool["name"])
        url = str(tool["source"]["url"])
        is_active = name in active_names
        approved = locked_sources.get(name)
        record: dict[str, Any] = {
            "name": name,
            "url": url,
            "active": is_active,
            "approved": approved if isinstance(approved, dict) else None,
            "latest": None,
            "prereleases": [],
        }

        try:
            resolution = resolver(tool, token)
        except UnsupportedVersion as exc:
            record["status"] = "unsupported"
            record["error"] = sanitize_public_error(exc)
        except Exception as exc:
            public_error = sanitize_public_error(exc)
            record["status"] = "error"
            record["error"] = public_error
            errors.append({"name": name, "url": url, "error": public_error})
        else:
            record["latest"] = _resolved_payload(resolution)
            record["prereleases"] = list(resolution.prereleases)
            if not is_active:
                status = "inactive"
            elif not isinstance(approved, dict):
                status = "unlocked"
            elif approved.get("url") != url:
                status = "source-changed"
            elif (
                resolution.stable is not None
                and approved.get("revision") != resolution.stable.revision
            ):
                status = "update"
            elif resolution.stable is None and resolution.prereleases:
                status = "prerelease-only"
            elif resolution.stable is None:
                status = "unsupported"
            else:
                status = "current"
            record["status"] = status
        records.append(record)

    summary = {
        "total": len(records),
        "current": sum(item["status"] == "current" for item in records),
        "updates": sum(item["status"] == "update" for item in records),
        "prereleases": sum(
            item["active"] and bool(item["prereleases"]) for item in records
        ),
        "prerelease_only": sum(
            item["status"] == "prerelease-only" for item in records
        ),
        "inactive": sum(item["status"] == "inactive" for item in records),
        "unsupported": sum(item["status"] == "unsupported" for item in records),
        "unlocked": sum(item["status"] == "unlocked" for item in records),
        "source_changed": sum(
            item["status"] == "source-changed" for item in records
        ),
        "errors": len(errors),
    }
    report: dict[str, Any] = {
        "ok": snapshot_valid and not errors,
        "snapshot_valid": snapshot_valid,
        "snapshot_error": snapshot_error,
        "summary": summary,
        "sources": records,
        "errors": errors,
    }
    report["update_candidates"] = update_candidates(report)
    return report


def markdown(report: Mapping[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# 외부 도구 버전 점검",
        "",
        f"- 활성 상태 스냅샷: {'유효' if report['snapshot_valid'] else '무효'}",
        f"- 등록 원본: {summary['total']}개",
        f"- 최신: {summary['current']}개",
        f"- 안정 버전 갱신 후보: {len(report['update_candidates'])}개",
        f"- 시험판이 확인된 활성 원본: {summary['prereleases']}개",
        f"- 비활성: {summary['inactive']}개",
        f"- 지원하지 않는 정책: {summary['unsupported']}개",
        f"- 확인 실패: {summary['errors']}개",
        "",
        "| 원본 | 활성 | 상태 | 승인 버전 | 최신 안정 버전 | 시험판 |",
        "|---|---|---|---|---|---|",
    ]
    if report.get("snapshot_error"):
        lines.insert(3, f"- 활성 상태 스냅샷 오류: {report['snapshot_error']}")
    for item in report["sources"]:
        approved = item["approved"] or {}
        latest = item["latest"] or {}
        prereleases = ", ".join(item["prereleases"]) or "-"
        lines.append(
            f"| {item['name']} | {'예' if item['active'] else '아니요'} | "
            f"{item['status']} | `{approved.get('version', '-')}` | "
            f"`{latest.get('version', '-')}` | {prereleases} |"
        )
    if report["errors"]:
        lines.extend(["", "## 확인 실패"])
        for item in report["errors"]:
            lines.append(f"- `{item['name']}`: {item['error']}")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check"])
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--active", type=Path, default=DEFAULT_ACTIVE)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--markdown-output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        registry = load_registry(args.registry)
        lock = load_lock(args.lock)
        active = load_active_snapshot(args.active)
        report = check_versions(
            registry,
            lock,
            active,
            resolve_tool_version,
            token=os.environ.get("GITHUB_TOKEN"),
        )
        json_payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        print(json_payload, end="")
        if args.json_output is not None:
            args.json_output.write_text(json_payload, encoding="utf-8")
        if args.markdown_output is not None:
            args.markdown_output.write_text(markdown(report), encoding="utf-8")
        if report["errors"] or not report["snapshot_valid"]:
            return 2
        if report["update_candidates"]:
            return 3
        return 0
    except (ToolboxError, OSError) as exc:
        print(
            json.dumps(
                {"ok": False, "error": sanitize_public_error(exc)},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
