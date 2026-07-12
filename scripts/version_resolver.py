from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class ResolvedVersion:
    version: str
    revision: str
    source_kind: str
    url: str


@dataclass(frozen=True)
class VersionResolution:
    stable: ResolvedVersion | None
    prereleases: tuple[str, ...] = ()


class UnsupportedVersion(RuntimeError):
    pass


def parse_semver_tag(tag: str, pattern: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(pattern, tag)
    if match is None:
        return None
    version = match.groupdict().get("version", match.group(0)).lstrip("v")
    core, separator, suffix = version.partition("-")
    if separator and suffix:
        return None
    parts = core.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def select_release(releases: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any] | None, list[Mapping[str, Any]]]:
    published = [item for item in releases if not item.get("draft", False)]
    stable = [item for item in published if not item.get("prerelease", False)]
    prereleases = [item for item in published if item.get("prerelease", False)]
    latest = max(stable, key=lambda item: str(item["published_at"])) if stable else None
    return latest, sorted(
        prereleases,
        key=lambda item: str(item["published_at"]),
        reverse=True,
    )


def select_tag(tags: Sequence[str], pattern: str) -> tuple[str | None, list[str]]:
    stable: list[tuple[tuple[int, int, int], str]] = []
    prereleases: list[str] = []
    for tag in tags:
        if re.fullmatch(pattern, tag) is None:
            continue
        if re.search(r"(?:^|[-.])(alpha|beta|rc)(?:[-.]|\d|$)", tag, re.IGNORECASE):
            prereleases.append(tag)
            continue
        parsed = parse_semver_tag(tag, pattern)
        if parsed is not None:
            stable.append((parsed, tag))
    latest = max(stable)[1] if stable else None
    return latest, sorted(prereleases, reverse=True)
