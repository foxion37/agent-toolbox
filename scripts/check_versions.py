#!/usr/bin/env python3
"""Compare registry Git sources with an approved revision lockfile."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from toolbox_core import ToolboxError, load_registry  # noqa: E402


DEFAULT_REGISTRY = ROOT / "registry.json"
DEFAULT_LOCK = ROOT / "versions.lock.json"


def load_lock(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": 1, "sources": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolboxError(f"cannot read version lock {path}: {exc}") from exc
    if data.get("schema_version") != 1 or not isinstance(data.get("sources"), dict):
        raise ToolboxError("version lock must use schema_version 1 and contain sources")
    return data


def versioned_sources(registry: Mapping[str, Any]) -> list[dict[str, str]]:
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    for tool in registry["tools"]:
        if tool["disposition"] in {"disabled", "legacy-disabled", "remove"}:
            continue
        source = tool["source"]
        if source.get("managed_by"):
            continue
        name = str(tool["name"])
        if name in seen:
            raise ToolboxError(f"duplicate versioned source: {name}")
        seen.add(name)
        sources.append({"name": name, "url": str(source["url"])})
    return sorted(sources, key=lambda item: item["name"])


def remote_head(url: str) -> str:
    try:
        result = subprocess.run(
            ["git", "ls-remote", url, "HEAD"],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ToolboxError(f"cannot query {url}: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise ToolboxError(f"git ls-remote failed for {url}: {detail}")
    line = result.stdout.strip().splitlines()
    if not line:
        raise ToolboxError(f"git ls-remote returned no HEAD for {url}")
    return line[0].split()[0]


def check_versions(
    registry: Mapping[str, Any], lock: Mapping[str, Any]
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    locked_sources = lock["sources"]
    for source in versioned_sources(registry):
        name, url = source["name"], source["url"]
        approved = locked_sources.get(name, {})
        approved_revision = approved.get("revision") if isinstance(approved, dict) else None
        try:
            latest = remote_head(url)
        except ToolboxError as exc:
            errors.append({"name": name, "url": url, "error": str(exc)})
            records.append({
                "name": name,
                "url": url,
                "approved_revision": approved_revision,
                "latest_revision": None,
                "status": "error",
            })
            continue
        if approved_revision is None:
            status = "unlocked"
        elif approved.get("url") != url:
            status = "source-changed"
        elif approved_revision != latest:
            status = "update"
        else:
            status = "current"
        records.append({
            "name": name,
            "url": url,
            "approved_revision": approved_revision,
            "latest_revision": latest,
            "status": status,
        })
    updates = [item for item in records if item["status"] != "current" and item["status"] != "error"]
    return {
        "ok": not errors and not updates,
        "summary": {
            "total": len(records),
            "current": sum(item["status"] == "current" for item in records),
            "updates": len(updates),
            "errors": len(errors),
        },
        "sources": records,
        "errors": errors,
    }


def refreshed_lock(report: Mapping[str, Any]) -> dict[str, Any]:
    if report["errors"]:
        raise ToolboxError("refusing to refresh lock while remote checks are failing")
    return {
        "schema_version": 1,
        "sources": {
            item["name"]: {
                "url": item["url"],
                "revision": item["latest_revision"],
            }
            for item in report["sources"]
        },
    }


def markdown(report: Mapping[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# 외부 도구 버전 점검",
        "",
        f"- 등록 원본: {summary['total']}개",
        f"- 최신: {summary['current']}개",
        f"- 갱신 후보: {summary['updates']}개",
        f"- 확인 실패: {summary['errors']}개",
        "",
        "| 원본 | 상태 | 승인 revision | 원격 revision |",
        "|---|---|---|---|",
    ]
    for item in report["sources"]:
        approved = (item["approved_revision"] or "-")[:12]
        latest = (item["latest_revision"] or "-")[:12]
        lines.append(f"| {item['name']} | {item['status']} | `{approved}` | `{latest}` |")
    if report["errors"]:
        lines.extend(["", "## 확인 실패"])
        for item in report["errors"]:
            lines.append(f"- `{item['name']}`: {item['error']}")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["check", "refresh"])
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--lock", type=Path, default=DEFAULT_LOCK)
    parser.add_argument("--markdown", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        registry = load_registry(args.registry)
        lock = load_lock(args.lock)
        report = check_versions(registry, lock)
        if args.command == "refresh":
            payload = refreshed_lock(report)
            args.lock.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        print(markdown(report) if args.markdown else json.dumps(report, ensure_ascii=False, indent=2))
        if args.command == "refresh":
            return 0
        if report["errors"]:
            return 2
        if report["summary"]["updates"]:
            return 3
        return 0
    except ToolboxError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
