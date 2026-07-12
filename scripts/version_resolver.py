from __future__ import annotations

import json
import re
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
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


JsonGetter = Callable[[str], Any]


def parse_github_repo(url: str) -> str:
    prefix = "https://github.com/"
    if not url.startswith(prefix):
        raise ValueError(f"unsupported GitHub URL: {url}")
    return url.removeprefix(prefix).removesuffix(".git")


def github_json(path: str, token: str | None) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2026-03-10",
        "User-Agent": "toolbox-version-audit",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"GitHub API {exc.code} for {path}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub API unavailable for {path}: {exc.reason}") from exc


def resolve_tag_commit(repo: str, tag: str, get_json: JsonGetter) -> str:
    current = get_json(f"/repos/{repo}/git/ref/tags/{tag}")["object"]
    for _depth in range(5):
        if current["type"] == "commit":
            return str(current["sha"])
        if current["type"] != "tag":
            raise RuntimeError(f"tag {tag} points to unsupported object {current['type']}")
        current = get_json(f"/repos/{repo}/git/tags/{current['sha']}")["object"]
    if current["type"] == "commit":
        return str(current["sha"])
    raise RuntimeError(f"tag {tag} did not resolve to a commit")


def remote_head(url: str) -> str:
    completed = subprocess.run(
        ["git", "ls-remote", url, "HEAD"],
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(f"git ls-remote failed for {url}: {detail}")
    return completed.stdout.split()[0]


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


def resolve_tool_version(tool: Mapping[str, Any], token: str | None) -> VersionResolution:
    source = tool["source"]
    policy = tool["version_policy"]
    url = str(source["url"])
    kind = policy.get("kind")

    if kind == "git-head":
        revision = remote_head(url)
        if url.startswith("https://github.com/"):
            details_url = f"{url.removesuffix('.git')}/commit/{revision}"
        else:
            details_url = url
        return VersionResolution(
            stable=ResolvedVersion(
                version=f"sha-{revision[:12]}",
                revision=revision,
                source_kind="git-head",
                url=details_url,
            )
        )

    if kind not in {"github-release", "github-tag"}:
        raise UnsupportedVersion(f"unsupported version policy: {kind}")

    repo = parse_github_repo(url)
    get_json = lambda path: github_json(path, token)
    include_prereleases = bool(policy.get("include_prerelease_report", True))

    if kind == "github-release":
        releases = github_json(f"/repos/{repo}/releases?per_page=100", token)
        stable_release, prerelease_items = select_release(releases)
        prereleases = tuple(str(item["tag_name"]) for item in prerelease_items) if include_prereleases else ()
        if stable_release is None:
            if prereleases:
                return VersionResolution(stable=None, prereleases=prereleases)
            raise UnsupportedVersion("repository has no stable release or prerelease")
        tag = str(stable_release["tag_name"])
        return VersionResolution(
            stable=ResolvedVersion(
                version=tag,
                revision=resolve_tag_commit(repo, tag, get_json),
                source_kind="github-release",
                url=f"https://github.com/{repo}/releases/tag/{tag}",
            ),
            prereleases=prereleases,
        )

    if policy.get("version_scheme", "semver") != "semver":
        raise UnsupportedVersion(f"unsupported version scheme: {policy.get('version_scheme')}")
    pattern = policy.get("tag_pattern")
    if not isinstance(pattern, str):
        raise UnsupportedVersion("github-tag policy requires tag_pattern")
    tag_items = github_json(f"/repos/{repo}/tags?per_page=100", token)
    stable_tag, prerelease_tags = select_tag([str(item["name"]) for item in tag_items], pattern)
    prereleases = tuple(prerelease_tags) if include_prereleases else ()
    if stable_tag is None:
        if prereleases:
            return VersionResolution(stable=None, prereleases=prereleases)
        raise UnsupportedVersion("repository has no stable tag or prerelease")
    return VersionResolution(
        stable=ResolvedVersion(
            version=stable_tag,
            revision=resolve_tag_commit(repo, stable_tag, get_json),
            source_kind="github-tag",
            url=f"https://github.com/{repo}/tree/{stable_tag}",
        ),
        prereleases=prereleases,
    )
