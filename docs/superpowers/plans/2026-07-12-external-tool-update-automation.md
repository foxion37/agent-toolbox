# External Tool Update Automation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 활성 외부 도구의 최신 안정 버전을 매주 확인하고, 시험판을 제외한 업데이트마다 독립 PR을 만들며, 승인된 revision만 로컬에 반영하는 Toolbox 기능을 구축한다.

**Architecture:** `version_resolver.py`가 GitHub Release, tag, 원격 `HEAD`를 하나의 결과 모델로 바꾸고, `check_versions.py`가 registry, 승인 lockfile, 활성 상태 스냅샷을 비교해 보고서와 PR 후보를 만든다. GitHub Actions는 후보별 PR만 생성하고, 로컬 `toolbox update`는 병합된 lockfile의 고정 revision을 staging에서 검증한 뒤 적용한다.

**Tech Stack:** Python 3.12 표준 라이브러리, `unittest`, Git CLI, GitHub REST API, GitHub Actions, `gh` CLI, JSON

## Global Constraints

- 구현은 실패하는 테스트부터 작성한다. 기존 테스트 19개를 삭제하거나 약화하지 않는다.
- 정기 실행은 매주 일요일 04:00 KST이며 cron은 `0 19 * * 6`이다.
- 안정 Release와 안정 tag만 PR 대상으로 삼는다. prerelease, beta, rc는 보고만 한다.
- CI는 자동 merge, `toolbox update`, `reconcile --apply`, plugin cache 수정을 실행하지 않는다.
- 각 PR은 도구 하나와 `versions.lock.json` 항목 하나만 바꾼다.
- `source.managed_by` 항목은 상위 원본과 함께 처리하고 독립 PR을 만들지 않는다.
- 로컬 업데이트는 clean checkout과 승인 revision만 허용한다. 기존 사용자 변경은 건드리지 않는다.
- GitHub API는 `GITHUB_TOKEN`을 사용하며 토큰, 환경 변수 값, 사용자 로컬 경로를 출력하거나 lockfile에 기록하지 않는다.
- 새 Python 패키지를 추가하지 않는다. SemVer 판정은 표준 라이브러리로 구현한다.
- 명령은 shell 문자열이 아니라 argv 배열로 registry에 저장하고 실행한다.

## File Map

- Create: `scripts/version_resolver.py` - SemVer, Release, tag, `HEAD` 조회와 고정 commit SHA 해석
- Modify: `scripts/check_versions.py` - lockfile v2, 활성 상태, 상태 집계, JSON과 Markdown 보고, PR 후보 출력
- Modify: `toolbox_core.py` - registry 정책 검증, 활성 상태 스냅샷, 승인 revision 로컬 업데이트와 검증
- Modify: `registry.json` - 13개 독립 원격의 확인 정책, 업데이트 전략, 검증 명령
- Modify: `versions.lock.json` - `version`, `revision`, `source_kind`을 갖는 schema v2
- Create: `active-tools.lock.json` - registry digest와 실제 활성 도구 이름
- Create: `scripts/apply_update_candidate.py` - 보고서의 도구 하나만 lockfile에 반영
- Create: `tests/test_version_resolver.py` - resolver 단위 테스트
- Modify: `tests/test_check_versions.py` - 상태 모델, 부분 실패, 활성 필터, 후보 분리 테스트
- Modify: `tests/test_toolbox.py` - snapshot과 승인 revision 업데이트, 복구 테스트
- Create: `tests/test_apply_update_candidate.py` - 단일 lock 항목 patch와 branch key 테스트
- Modify: `.github/workflows/ci.yml` - 새 JSON과 Python 파일 검증
- Modify: `.github/workflows/weekly-version-audit.yml` - 일요일 일정, 보고서, 도구별 PR matrix
- Modify: `.github/workflows/refresh-version-lock.yml` - 선택한 도구의 수동 PR 재생성
- Modify: `README.md`, `docs/AUTOMATION.md`, `docs/REGISTRY.md`, `docs/RUNBOOK.md` - 운영 절차와 안전 경계

---

### Task 1: 안정 버전 판정 모델

**Files:**
- Create: `scripts/version_resolver.py`
- Create: `tests/test_version_resolver.py`

**Interfaces:**
- Produces: `ResolvedVersion`, `VersionResolution`, `UnsupportedVersion`, `parse_semver_tag()`, `select_release()`, `select_tag()`
- Consumes: registry의 `version_policy.kind`, `tag_pattern`, `version_scheme`

- [ ] **Step 1: SemVer와 Release 선택 실패 테스트 작성**

```python
import unittest

from scripts.version_resolver import parse_semver_tag, select_release, select_tag


class VersionResolverTests(unittest.TestCase):
    def test_stable_release_wins_and_prerelease_is_reported(self):
        releases = [
            {"tag_name": "v1.4.137-rc.0", "draft": False, "prerelease": True, "published_at": "2026-07-12T01:00:47Z"},
            {"tag_name": "v1.4.136", "draft": False, "prerelease": False, "published_at": "2026-07-11T22:16:20Z"},
            {"tag_name": "v1.4.138", "draft": True, "prerelease": False, "published_at": "2026-07-12T02:00:00Z"},
        ]
        stable, prereleases = select_release(releases)
        self.assertEqual(stable["tag_name"], "v1.4.136")
        self.assertEqual([item["tag_name"] for item in prereleases], ["v1.4.137-rc.0"])

    def test_only_prerelease_has_no_stable_candidate(self):
        releases = [
            {"tag_name": "v2.0.0-rc.1", "draft": False, "prerelease": True, "published_at": "2026-07-12T01:00:47Z"}
        ]
        stable, prereleases = select_release(releases)
        self.assertIsNone(stable)
        self.assertEqual([item["tag_name"] for item in prereleases], ["v2.0.0-rc.1"])

    def test_semver_tag_uses_numeric_order(self):
        pattern = r"^v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$"
        self.assertEqual(parse_semver_tag("v4.17.0", pattern), (4, 17, 0))
        self.assertIsNone(parse_semver_tag("release-July", pattern))
        self.assertEqual(select_tag(["v4.9.0", "v4.17.0", "v4.17.0-rc.1"], pattern), ("v4.17.0", ["v4.17.0-rc.1"]))
        self.assertEqual(select_tag(["v5.0.0-rc.1"], pattern), (None, ["v5.0.0-rc.1"]))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 테스트가 import 오류로 실패하는지 확인**

Run: `python3 -m unittest tests.test_version_resolver -v`

Expected: `ERROR`와 `ModuleNotFoundError: No module named 'scripts.version_resolver'`

- [ ] **Step 3: 순수 판정 함수 최소 구현**

```python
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
        if re.search(r"(?:^|[-.])(alpha|beta|rc)(?:[-.]|\d|$)", tag, re.IGNORECASE):
            prereleases.append(tag)
            continue
        parsed = parse_semver_tag(tag, pattern)
        if parsed is not None:
            stable.append((parsed, tag))
    latest = max(stable)[1] if stable else None
    return latest, sorted(prereleases, reverse=True)
```

- [ ] **Step 4: resolver 테스트 통과 확인**

Run: `python3 -m unittest tests.test_version_resolver -v`

Expected: 3 tests, `OK`

- [ ] **Step 5: 첫 단위 commit**

```bash
git add scripts/version_resolver.py tests/test_version_resolver.py
git commit -m "feat: add stable version selection model"
```

---

### Task 2: GitHub Release, tag, HEAD 조회

**Files:**
- Modify: `scripts/version_resolver.py`
- Modify: `tests/test_version_resolver.py`

**Interfaces:**
- Produces: `parse_github_repo(url)`, `github_json(path, token)`, `resolve_tag_commit(repo, tag, get_json)`, `resolve_tool_version(tool, token) -> VersionResolution`
- Consumes: Task 1의 `ResolvedVersion`, `select_release()`, `select_tag()`

- [ ] **Step 1: URL, annotated tag, 오류 대체 금지 테스트 작성**

```python
from unittest.mock import patch

from scripts.version_resolver import parse_github_repo, resolve_tag_commit, resolve_tool_version


def test_parse_github_repo_accepts_registered_url(self):
    self.assertEqual(parse_github_repo("https://github.com/stablyai/orca.git"), "stablyai/orca")


def test_annotated_tag_resolves_to_commit(self):
    responses = {
        "/repos/owner/repo/git/ref/tags/v1.2.3": {"object": {"type": "tag", "sha": "tag-sha"}},
        "/repos/owner/repo/git/tags/tag-sha": {"object": {"type": "commit", "sha": "commit-sha"}},
    }
    self.assertEqual(resolve_tag_commit("owner/repo", "v1.2.3", responses.__getitem__), "commit-sha")


def test_release_api_failure_does_not_fall_back_to_head(self):
    tool = {
        "name": "demo",
        "source": {"url": "https://github.com/owner/repo.git"},
        "version_policy": {"kind": "github-release"},
    }
    with patch("scripts.version_resolver.github_json", side_effect=RuntimeError("rate limited")):
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            resolve_tool_version(tool, "token")
```

- [ ] **Step 2: 새 테스트가 정의 누락으로 실패하는지 확인**

Run: `python3 -m unittest tests.test_version_resolver -v`

Expected: `ImportError`에 `parse_github_repo` 또는 `resolve_tool_version` 표시

- [ ] **Step 3: GitHub와 Git 조회 구현**

```python
import json
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable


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
```

`resolve_tool_version()`은 policy별로 한 경로만 실행한다. `github-release`는 `/releases?per_page=100`, `github-tag`는 `/tags?per_page=100`, `git-head`는 `remote_head()`를 사용한다. Release와 tag는 `resolve_tag_commit()`으로 고정 SHA를 얻는다. 안정 버전 없이 시험판만 있으면 `VersionResolution(stable=None, prereleases=("v2.0.0-rc.1",))`처럼 반환한다. 안정 버전과 시험판이 모두 없거나 policy를 해석할 수 없으면 `UnsupportedVersion`을 발생시킨다. 네트워크 오류가 나면 다른 policy로 바꾸지 않고 원래 예외를 호출자에게 돌려준다.

- [ ] **Step 4: 전체 resolver 테스트 통과 확인**

Run: `python3 -m unittest tests.test_version_resolver -v`

Expected: 6 tests, `OK`

- [ ] **Step 5: 조회 계층 commit**

```bash
git add scripts/version_resolver.py tests/test_version_resolver.py
git commit -m "feat: resolve GitHub releases tags and heads"
```

---

### Task 3: 활성 상태 스냅샷

**Files:**
- Modify: `toolbox_core.py:18-87,201-258,428-467`
- Modify: `tests/test_toolbox.py`

**Interfaces:**
- Produces: `registry_digest(registry)`, `active_tool_names(registry, report)`, `build_active_snapshot(registry, report, now)`, CLI `toolbox snapshot-active --output active-tools.lock.json`
- Consumes: 기존 `audit()`, `link_specs()`, `source.managed_by`

- [ ] **Step 1: 활성 부모, digest, 개인정보 제외 테스트 작성**

```python
import datetime as dt


def test_active_snapshot_promotes_managed_parent_and_omits_paths(self):
    registry = {
        "schema_version": 1,
        "tools": [
            {"name": "parent", "source": {"managed_by": None}, "disposition": "keep"},
            {"name": "child", "source": {"managed_by": "parent"}, "disposition": "keep"},
        ],
    }
    report = {
        "tools": [
            {"name": "parent", "source": "/Users/test/vendor/parent", "status": "ok"},
            {"name": "child", "source": "/Users/test/vendor/parent", "status": "ok"},
        ],
        "links": [{"tool": "child", "kind": "binary", "path": "/Users/test/bin/child", "target": "/cache/child", "status": "ok"}],
    }
    snapshot = tb.build_active_snapshot(registry, report, dt.datetime(2026, 7, 12, tzinfo=dt.timezone.utc))
    self.assertEqual(snapshot["active_tools"], ["parent"])
    self.assertEqual(len(snapshot["registry_digest"]), 64)
    self.assertNotIn("/Users/test", json.dumps(snapshot))


def test_snapshot_digest_changes_with_registry(self):
    first = {"schema_version": 1, "tools": [{"name": "a"}]}
    second = {"schema_version": 1, "tools": [{"name": "b"}]}
    self.assertNotEqual(tb.registry_digest(first), tb.registry_digest(second))
```

- [ ] **Step 2: 새 테스트의 AttributeError 확인**

Run: `python3 -m unittest tests.test_toolbox.ToolboxTests.test_active_snapshot_promotes_managed_parent_and_omits_paths -v`

Expected: `AttributeError: module 'toolbox_core' has no attribute 'build_active_snapshot'`

- [ ] **Step 3: snapshot 순수 함수와 CLI 구현**

```python
import hashlib


def registry_digest(registry: Mapping[str, Any]) -> str:
    canonical = json.dumps(registry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def active_tool_names(registry: Mapping[str, Any], report: Mapping[str, Any]) -> list[str]:
    parents = {
        str(tool["name"]): str(tool["source"].get("managed_by") or tool["name"])
        for tool in registry["tools"]
        if _active(tool)
    }
    linked = {
        parents[str(item["tool"])]
        for item in report["links"]
        if item["status"] == "ok" and item["kind"] in {"runtime", "binary"}
    }
    return sorted(linked)


def build_active_snapshot(
    registry: Mapping[str, Any], report: Mapping[str, Any], now: dt.datetime
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(),
        "registry_digest": registry_digest(registry),
        "active_tools": active_tool_names(registry, report),
    }
```

`build_parser()`에 `snapshot-active`와 필수 `--output`을 추가한다. `main()`은 `audit()` 결과에 문제가 있으면 파일을 쓰지 않고 종료 코드 1을 반환한다. 정상이면 `json.dumps(payload, ensure_ascii=False, indent=2) + "\n"`을 `--output`에 쓴다.

- [ ] **Step 4: snapshot과 기존 Toolbox 테스트 통과 확인**

Run: `python3 -m unittest tests.test_toolbox -v`

Expected: 기존 13개 이상과 새 2개, 모두 `OK`

- [ ] **Step 5: 활성 상태 commit**

```bash
git add toolbox_core.py tests/test_toolbox.py
git commit -m "feat: snapshot active external tools"
```

---

### Task 4: 상태 보고와 도구별 PR 후보

**Files:**
- Modify: `scripts/check_versions.py`
- Modify: `tests/test_check_versions.py`

**Interfaces:**
- Produces: `load_lock()`, `load_active_snapshot()`, `check_versions(registry, lock, active, resolver)`, `update_candidates(report)`, lock schema v2
- Consumes: Task 2의 `resolve_tool_version()`, Task 3의 registry digest

- [ ] **Step 1: 부분 실패, 비활성, 시험판, 후보 분리 테스트 작성**

```python
from scripts.version_resolver import ResolvedVersion, UnsupportedVersion, VersionResolution
from toolbox_core import registry_digest


def registry_with_tools(self, *names):
    return {
        "schema_version": 1,
        "tools": [
            {
                "name": name,
                "source": {"type": "git", "url": f"https://github.com/example/{name}.git", "checkout": f"{{home}}/vendor/{name}"},
                "manager": "local-source",
                "adapter": "test",
                "disposition": "keep",
                "selected_skills": [],
                "runtime_links": [],
                "binaries": [],
                "version_policy": {"kind": "github-release"},
                "update_strategy": {"kind": "source-linked"},
                "verification": {"smoke_command": ["git", "-C", "{source}", "rev-parse", "HEAD"]},
            }
            for name in names
        ],
    }


def lock_for(self, name, revision):
    return {
        "schema_version": 2,
        "sources": {
            name: {
                "url": f"https://github.com/example/{name}.git",
                "version": "v1.0.0",
                "revision": revision,
                "source_kind": "github-release",
            }
        },
    }


def active_snapshot(self, registry, *names):
    return {
        "schema_version": 1,
        "generated_at": "2026-07-12T00:00:00+00:00",
        "registry_digest": registry_digest(registry),
        "active_tools": sorted(names),
    }


def test_report_keeps_other_results_when_one_source_fails(self):
    registry = self.registry_with_tools("current", "broken", "inactive")
    lock = self.lock_for("current", revision="same")
    active = self.active_snapshot(registry, "current", "broken")

    def resolver(tool, token):
        if tool["name"] == "broken":
            raise RuntimeError("rate limited")
        return VersionResolution(
            stable=ResolvedVersion("v1.0.0", "same", "github-release", "https://example.test"),
            prereleases=("v1.1.0-rc.1",),
        )

    report = cv.check_versions(registry, lock, active, resolver, token=None)
    statuses = {item["name"]: item["status"] for item in report["sources"]}
    self.assertEqual(statuses, {"broken": "error", "current": "current", "inactive": "inactive"})
    self.assertEqual(report["summary"]["errors"], 1)
    self.assertEqual(report["summary"]["prereleases"], 1)


def test_update_candidates_include_only_active_stable_updates(self):
    report = {
        "sources": [
            {"name": "one", "status": "update", "active": True, "latest": {"version": "v2.0.0", "revision": "new"}},
            {"name": "two", "status": "inactive", "active": False, "latest": {"version": "v2.0.0", "revision": "new"}},
            {"name": "three", "status": "prerelease-only", "active": True, "latest": None},
        ]
    }
    self.assertEqual([item["name"] for item in cv.update_candidates(report)], ["one"])


def test_unsupported_policy_is_separate_from_remote_error(self):
    registry = self.registry_with_tools("unsupported")
    active = self.active_snapshot(registry, "unsupported")

    def resolver(tool, token):
        raise UnsupportedVersion("repository has no stable release or prerelease")

    report = cv.check_versions(registry, {"schema_version": 2, "sources": {}}, active, resolver, token=None)
    self.assertEqual(report["sources"][0]["status"], "unsupported")
    self.assertEqual(report["summary"]["errors"], 0)
```

- [ ] **Step 2: 기존 함수 signature 불일치로 실패하는지 확인**

Run: `python3 -m unittest tests.test_check_versions -v`

Expected: `TypeError` 또는 누락 helper의 `AttributeError`

- [ ] **Step 3: lock v2와 상태 비교 구현**

`versions.lock.json` schema v2의 각 원본은 다음 shape만 허용한다.

```json
{
  "url": "https://github.com/code-yeongyu/lazycodex.git",
  "version": "v4.17.0",
  "revision": "f39306f1adab6ff155fd736cc7376d27156472bc",
  "source_kind": "github-release"
}
```

`check_versions()`는 독립 원본마다 resolver를 한 번 호출한다. snapshot의 `registry_digest`가 현재 registry와 다르면 모든 원격 조회는 수행하되 `snapshot_valid=false`로 보고하고 후보 목록을 비운다. `UnsupportedVersion`은 `unsupported`, 다른 조회 예외는 `error`로 기록한다. status 판정 순서는 `error`, `unsupported`, `inactive`, `unlocked`, `source-changed`, `update`, `prerelease-only`, `current`로 고정한다. `VersionResolution.stable`이 없고 prerelease가 있으면 `prerelease-only`다.

```python
def update_candidates(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not report["snapshot_valid"]:
        return []
    return sorted(
        [item for item in report["sources"] if item["active"] and item["status"] == "update"],
        key=lambda item: item["name"],
    )
```

CLI에 `--active`, `--json-output`, `--markdown-output`을 추가한다. 표준 출력에는 JSON을 유지하고 파일 출력은 명시된 경로에만 쓴다. `refresh` 명령은 제거하고 단일 후보 적용은 Task 5의 스크립트에 맡긴다.

- [ ] **Step 4: check_versions 테스트 통과 확인**

Run: `python3 -m unittest tests.test_check_versions -v`

Expected: 기존 회귀 테스트를 v2 shape로 고친 결과와 새 테스트 모두 `OK`

- [ ] **Step 5: 보고 계층 commit**

```bash
git add scripts/check_versions.py tests/test_check_versions.py
git commit -m "feat: report active stable update candidates"
```

---

### Task 5: 후보 하나만 lockfile에 반영

**Files:**
- Create: `scripts/apply_update_candidate.py`
- Create: `tests/test_apply_update_candidate.py`

**Interfaces:**
- Produces: `branch_key(name, version)`, `apply_candidate(lock, report, name)`, `render_pr_body(candidate, approved)`, CLI `--tool --report --lock --body-output`
- Consumes: Task 4의 JSON report와 lock schema v2

- [ ] **Step 1: 단일 항목 변경과 idempotency 테스트 작성**

```python
import copy
import unittest

from scripts.apply_update_candidate import apply_candidate, branch_key, render_pr_body


class ApplyUpdateCandidateTests(unittest.TestCase):
    def test_only_selected_tool_changes(self):
        lock = {"schema_version": 2, "sources": {"one": {"revision": "old-1"}, "two": {"revision": "old-2"}}}
        report = {"sources": [{"name": "one", "status": "update", "active": True, "url": "u", "latest": {"version": "v2.0.0", "revision": "new-1", "source_kind": "github-release"}}]}
        result = apply_candidate(copy.deepcopy(lock), report, "one")
        self.assertEqual(result["sources"]["one"]["revision"], "new-1")
        self.assertEqual(result["sources"]["two"], {"revision": "old-2"})

    def test_branch_key_is_stable_and_safe(self):
        self.assertEqual(branch_key("stablyai-orca", "v1.4.136"), "automation/update-stablyai-orca-v1.4.136")

    def test_pr_body_contains_review_and_local_apply_evidence(self):
        candidate = {
            "name": "stablyai-orca",
            "url": "https://github.com/stablyai/orca.git",
            "latest": {"version": "v1.4.136", "revision": "new", "source_kind": "github-release", "url": "https://github.com/stablyai/orca/releases/tag/v1.4.136"},
            "prereleases": ["v1.4.137-rc.0"],
        }
        body = render_pr_body(candidate, {"version": "v1.4.135", "revision": "old"})
        self.assertIn("v1.4.135", body)
        self.assertIn("v1.4.136", body)
        self.assertIn("v1.4.137-rc.0", body)
        self.assertIn("toolbox update stablyai-orca", body)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: import 실패 확인**

Run: `python3 -m unittest tests.test_apply_update_candidate -v`

Expected: `ModuleNotFoundError: No module named 'scripts.apply_update_candidate'`

- [ ] **Step 3: 후보 적용 함수와 CLI 구현**

```python
import re
from typing import Any, Mapping


def branch_key(name: str, version: str) -> str:
    safe = re.sub(r"[^0-9A-Za-z._-]+", "-", version).strip("-")
    return f"automation/update-{name}-{safe}"


def apply_candidate(lock: dict[str, Any], report: Mapping[str, Any], name: str) -> dict[str, Any]:
    matches = [item for item in report["sources"] if item["name"] == name]
    if len(matches) != 1 or matches[0]["status"] != "update" or not matches[0]["active"]:
        raise ValueError(f"{name} is not an active stable update candidate")
    item = matches[0]
    latest = item["latest"]
    lock["sources"][name] = {
        "url": item["url"],
        "version": latest["version"],
        "revision": latest["revision"],
        "source_kind": latest["source_kind"],
    }
    return lock


def render_pr_body(candidate: Mapping[str, Any], approved: Mapping[str, Any]) -> str:
    latest = candidate["latest"]
    prereleases = ", ".join(candidate.get("prereleases", [])) or "없음"
    return "\n".join([
        f"- 도구: `{candidate['name']}`",
        f"- 이전 버전: `{approved.get('version', approved.get('revision', '-'))}`",
        f"- 새 안정 버전: `{latest['version']}`",
        f"- 확인 방식: `{latest['source_kind']}`",
        f"- 원문: {latest['url']}",
        f"- 제외한 시험판: {prereleases}",
        "",
        "병합 뒤 로컬 반영:",
        "```bash",
        f"toolbox update {candidate['name']} --lock versions.lock.json",
        "toolbox doctor",
        "```",
        "",
        "자동 merge하지 않습니다.",
    ]) + "\n"
```

CLI는 report와 lock을 읽고 같은 lock 경로에 안정된 들여쓰기 2칸 JSON으로 쓴다. `--body-output`에는 `render_pr_body()` 결과를 쓴다. 성공 시 branch key를 표준 출력에 출력한다. 후보가 아니면 종료 코드 2로 끝낸다.

- [ ] **Step 4: 후보 적용 테스트 통과 확인**

Run: `python3 -m unittest tests.test_apply_update_candidate -v`

Expected: 3 tests, `OK`

- [ ] **Step 5: 후보 적용 commit**

```bash
git add scripts/apply_update_candidate.py tests/test_apply_update_candidate.py
git commit -m "feat: apply one approved version candidate"
```

---

### Task 6: 실제 registry 정책과 lockfile migration

**Files:**
- Modify: `registry.json`
- Modify: `versions.lock.json`
- Create: `active-tools.lock.json`
- Modify: `toolbox_core.py:63-87`
- Modify: `tests/test_toolbox.py`

**Interfaces:**
- Consumes: Tasks 1-5의 policy와 schema
- Produces: CI와 로컬 명령이 함께 쓰는 실제 데이터

- [ ] **Step 1: registry 정책 검증 실패 테스트 작성**

```python
def test_independent_source_requires_version_and_update_policies(self):
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        origin = self.make_origin(root)
        registry_path = self.make_registry(root, origin)
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        for field in ("version_policy", "update_strategy", "verification"):
            data["tools"][0].pop(field, None)
        registry_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(tb.ToolboxError, "version_policy"):
            tb.load_registry(registry_path)


def test_managed_source_inherits_policy(self):
    tool = {
        "name": "child",
        "source": {"type": "git", "url": "https://github.com/o/r.git", "managed_by": "parent"},
        "manager": "cache",
        "adapter": "generated",
        "disposition": "keep",
        "selected_skills": [],
        "runtime_links": [],
        "binaries": [],
    }
    tb.validate_tool_policy(tool)
```

- [ ] **Step 2: 정책 누락 테스트 실패 확인**

Run: `python3 -m unittest tests.test_toolbox.ToolboxTests.test_independent_source_requires_version_and_update_policies -v`

Expected: 정책 검증 전이므로 `AssertionError: ToolboxError not raised`

- [ ] **Step 3: 정책 schema 검증과 실제 mapping 추가**

독립 원격 정책은 다음 표와 정확히 맞춘다.

| 도구 | version policy | update strategy |
|---|---|---|
| lazycodex | github-release | official-installer |
| oh-my-claudecode | github-release | source-linked |
| superpowers | github-release | source-linked |
| gstack | git-head | source-linked |
| mattpocock-skills | github-release | source-linked |
| stablyai-orca | github-release | source-linked |
| emilkowalski-skills | git-head | source-linked |
| make-interfaces-feel-better | git-head | source-linked |
| vercel-skills | github-release | source-linked |
| youtube-fetcher | git-head | source-linked |
| refero-design | git-head | source-linked |
| bananatape | github-release | source-linked |
| last30days-skill | github-release | source-linked |

모든 Release 정책은 `^v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$`를 사용한다. `omo`는 `managed_by: lazycodex`를 유지한다.

`lazycodex`의 installer와 검증 argv는 다음과 같이 버전을 고정한다.

```json
{
  "install_command": ["npx", "--yes", "--package", "oh-my-openagent@{version_core}", "omo", "install", "--platform=codex", "--no-tui"],
  "version_command": ["omo", "--version"],
  "smoke_command": ["npx", "--yes", "--package", "oh-my-openagent@{version_core}", "omo", "doctor"]
}
```

source-linked 도구는 `version_command`를 생략하고 `smoke_command`를 `["git", "-C", "{source}", "rev-parse", "HEAD"]`로 둔다. `oh-my-claudecode`는 `version_command: ["omc", "--version"]`도 추가한다.

`load_registry()`는 독립 원본에 `version_policy`, `update_strategy`, `verification`이 있는지 확인한다. 다음 함수를 호출해 허용값과 argv 배열을 검증한다.

```python
def validate_tool_policy(tool: Mapping[str, Any]) -> None:
    if tool["source"].get("managed_by"):
        return
    for field in ("version_policy", "update_strategy", "verification"):
        if not isinstance(tool.get(field), dict):
            raise ToolboxError(f"{tool['name']}: missing {field}")
    if tool["version_policy"].get("kind") not in {"github-release", "github-tag", "git-head"}:
        raise ToolboxError(f"{tool['name']}: unsupported version_policy")
    if tool["update_strategy"].get("kind") not in {"source-linked", "official-installer"}:
        raise ToolboxError(f"{tool['name']}: unsupported update_strategy")
    for key in ("install_command", "version_command", "smoke_command"):
        command = tool["verification"].get(key)
        if command is not None and (not isinstance(command, list) or not all(isinstance(part, str) for part in command)):
            raise ToolboxError(f"{tool['name']}: {key} must be an argv array")
```

`tests/test_toolbox.py`의 `make_registry()` helper에도 유효한 `git-head`, `source-linked`, `smoke_command` 정책을 기본으로 넣는다. 정책 누락 테스트만 위 코드처럼 세 필드를 제거해 실패 경로를 만든다. 기존 Toolbox 테스트는 같은 유효 registry fixture를 계속 공유한다.

- [ ] **Step 4: 실제 snapshot과 lock v2 생성**

Run: `./toolbox snapshot-active --output active-tools.lock.json`

Expected: exit 0, 사용자 경로 없이 13개 독립 원본 중 runtime link 또는 managed child binary가 정상인 도구 이름 출력

Run: `GITHUB_TOKEN="$(gh auth token)" python3 scripts/check_versions.py check --active active-tools.lock.json --json-output /tmp/toolbox-version-report.json`

Expected: exit 3 when stable updates exist, `errors: 0`, `lazycodex`와 `stablyai-orca`가 서로 다른 stable update candidate이며 orca의 rc는 prerelease 보고에만 존재

`versions.lock.json`은 기존 승인 revision을 보존하면서 schema v2 필드를 채운다. 기존 revision이 Release/tag와 정확히 일치하지 않으면 `version`을 `sha-<12자리>`로 두고 `source_kind`을 `git-head`로 기록한다. 새 안정 버전은 자동 승인하지 않는다.

- [ ] **Step 5: registry, lock, snapshot 검증**

Run: `python3 -m json.tool registry.json >/dev/null && python3 -m json.tool versions.lock.json >/dev/null && python3 -m json.tool active-tools.lock.json >/dev/null`

Expected: exit 0

Run: `python3 -m unittest tests.test_toolbox tests.test_version_resolver tests.test_check_versions tests.test_apply_update_candidate -v`

Expected: all tests `OK`

- [ ] **Step 6: 실제 정책 commit**

```bash
git add registry.json versions.lock.json active-tools.lock.json toolbox_core.py tests/test_toolbox.py
git commit -m "feat: register external tool version policies"
```

---

### Task 7: 승인 revision 로컬 업데이트

**Files:**
- Modify: `toolbox_core.py:261-290,374-389,428-467`
- Modify: `tests/test_toolbox.py`

**Interfaces:**
- Produces: `load_version_lock(path)`, `_stage_revision(tool, revision, context)`, `_run_argv(argv, variables)`, `_apply_approved_revision(tool, approved, context)`, `update_tools(registry, lock, context, names)`
- Consumes: lock schema v2와 registry의 `update_strategy`, `verification`

- [ ] **Step 1: HEAD 대신 승인 revision 적용과 dirty 차단 테스트 작성**

```python
def test_update_uses_approved_revision_not_remote_head(self):
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        origin = self.make_origin(root)
        first = subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], check=True, text=True, stdout=subprocess.PIPE).stdout.strip()
        (origin / "README.md").write_text("new head\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(origin), "commit", "-qam", "new head"], check=True)
        registry_path = self.make_registry(root, origin)
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        data["tools"][0]["version_policy"] = {"kind": "git-head"}
        data["tools"][0]["update_strategy"] = {"kind": "source-linked"}
        data["tools"][0]["verification"] = {"smoke_command": ["git", "-C", "{source}", "rev-parse", "HEAD"]}
        registry_path.write_text(json.dumps(data), encoding="utf-8")
        registry = tb.load_registry(registry_path)
        context = self.context(root, registry_path)
        tb.reconcile(registry, context, apply=True)
        lock = {"schema_version": 2, "sources": {"demo": {"url": str(origin), "version": "v1.0.0", "revision": first, "source_kind": "git-head"}}}
        tb.update_tools(registry, lock, context, ["demo"])
        checkout = context.home / "vendor/demo"
        actual = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True, text=True, stdout=subprocess.PIPE).stdout.strip()
        self.assertEqual(actual, first)


def test_dirty_checkout_is_not_changed(self):
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        origin = self.make_origin(root)
        approved = subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], check=True, text=True, stdout=subprocess.PIPE).stdout.strip()
        registry_path = self.make_registry(root, origin)
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        data["tools"][0]["version_policy"] = {"kind": "git-head"}
        data["tools"][0]["update_strategy"] = {"kind": "source-linked"}
        data["tools"][0]["verification"] = {"smoke_command": ["git", "-C", "{source}", "rev-parse", "HEAD"]}
        registry_path.write_text(json.dumps(data), encoding="utf-8")
        registry = tb.load_registry(registry_path)
        context = self.context(root, registry_path)
        tb.reconcile(registry, context, apply=True)
        checkout = context.home / "vendor/demo"
        (checkout / "README.md").write_text("local change\n", encoding="utf-8")
        before = (checkout / "README.md").read_text(encoding="utf-8")
        lock = {"schema_version": 2, "sources": {"demo": {"url": str(origin), "version": "v1.0.0", "revision": approved, "source_kind": "git-head"}}}
        with self.assertRaisesRegex(tb.ToolboxError, "dirty checkout"):
            tb.update_tools(registry, lock, context, ["demo"])
        self.assertEqual((checkout / "README.md").read_text(encoding="utf-8"), before)
```

- [ ] **Step 2: 기존 pull 동작 때문에 revision 테스트가 실패하는지 확인**

Run: `python3 -m unittest tests.test_toolbox.ToolboxTests.test_update_uses_approved_revision_not_remote_head -v`

Expected: FAIL, actual HEAD가 승인 revision과 다름

- [ ] **Step 3: staging과 source-linked 적용 구현**

`_stage_revision()`은 대상 checkout과 같은 파일시스템의 `.toolbox-staging`에 `git clone --no-checkout`을 실행하고 `git fetch origin <revision>`, `git checkout --detach <revision>` 순서로 준비한다. 현재 checkout의 origin과 lockfile URL이 다르거나 dirty면 staging 전에 중단한다.

source-linked 적용은 현재 checkout을 backup으로 옮기고 staged checkout을 `os.replace()`로 전환한다. `audit()`와 verification을 실행한 뒤 성공하면 backup을 지운다. 실패하면 새 checkout을 격리하고 backup을 원위치로 복구한다.

```python
def _run_argv(argv: Sequence[str], variables: Mapping[str, str]) -> str:
    command = [part.format_map(variables) for part in argv]
    completed = subprocess.run(command, check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if completed.returncode != 0:
        raise ToolboxError(f"verification failed: {' '.join(command)}: {completed.stdout.strip()}")
    return completed.stdout.strip()
```

official-installer는 먼저 승인 source checkout을 staging에 만들고, `{version_core}`를 `version.removeprefix("v")`로 치환한 `install_command`를 실행한다. `npm view oh-my-openagent@${VERSION_CORE} version`이 정확히 같은 버전을 반환한 경우에만 installer를 실행한다. installer 실패 시 source checkout을 바꾸지 않고 실패를 보고한다. plugin cache는 직접 수정하지 않는다.

- [ ] **Step 4: CLI에 `--lock`과 결과 검증 추가**

`toolbox update`에 기본값 `versions.lock.json`인 `--lock`을 추가한다. 결과는 도구별 `before_revision`, `approved_revision`, `action`, `version_output`, `smoke_output`을 JSON으로 출력한다. 출력에서 토큰과 환경 변수 값은 제외한다.

- [ ] **Step 5: 로컬 업데이트 테스트 통과 확인**

Run: `python3 -m unittest tests.test_toolbox -v`

Expected: 승인 revision, dirty 차단, 검증 실패 복구를 포함한 전체 테스트 `OK`

- [ ] **Step 6: 로컬 업데이트 commit**

```bash
git add toolbox_core.py tests/test_toolbox.py
git commit -m "feat: apply approved tool revisions safely"
```

---

### Task 8: 일요일 점검과 도구별 PR workflow

**Files:**
- Modify: `.github/workflows/weekly-version-audit.yml`
- Modify: `.github/workflows/refresh-version-lock.yml`
- Modify: `.github/workflows/ci.yml`
- Create: `tests/test_workflows.py`

**Interfaces:**
- Consumes: Task 4 JSON report, Task 5 candidate CLI
- Produces: 주간 보고 artifact, issue, 도구별 PR

- [ ] **Step 1: workflow 정적 실패 테스트 작성**

```python
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class WorkflowTests(unittest.TestCase):
    def test_weekly_schedule_and_safety_boundaries(self):
        text = (ROOT / ".github/workflows/weekly-version-audit.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "0 19 * * 6"', text)
        self.assertIn("strategy:", text)
        self.assertIn("matrix:", text)
        self.assertIn("scripts/apply_update_candidate.py", text)
        self.assertNotIn("toolbox update", text)
        self.assertNotIn("reconcile --apply", text)
        self.assertNotIn("gh pr merge", text)

    def test_ci_validates_all_json_files(self):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("active-tools.lock.json", text)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 현재 월요일 cron 때문에 실패하는지 확인**

Run: `python3 -m unittest tests.test_workflows -v`

Expected: FAIL, `cron: "0 19 * * 6"` missing

- [ ] **Step 3: 주간 workflow를 audit와 PR 두 job으로 변경**

`audit` job은 `contents: read`, `issues: write` 권한으로 JSON과 Markdown 보고서를 만들고 artifact를 올린다. job output `updates`는 `jq -c '[.sources[] | select(.status == "update" and .active == true)] | map({name, version: .latest.version})' version-report.json` 값이다.

`propose` job은 `needs.audit.outputs.updates != '[]'`일 때만 실행하고 다음 matrix를 사용한다.

```yaml
strategy:
  fail-fast: false
  matrix:
    include: ${{ fromJson(needs.audit.outputs.updates) }}
```

각 matrix 실행은 main을 checkout하고 artifact를 내려받은 뒤 다음 명령을 실행한다.

```bash
branch="$(python scripts/apply_update_candidate.py --tool "${TOOL}" --report version-report.json --lock versions.lock.json --body-output pr-body.md)"
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git switch -c "$branch"
git add versions.lock.json
git commit -m "chore: approve ${TOOL} ${VERSION}"
git push --force-with-lease origin "$branch"
existing="$(gh pr list --state open --head "$branch" --json number --jq '.[0].number // empty')"
if [ -z "$existing" ]; then
  gh pr create --base main --head "$branch" --title "${TOOL} ${VERSION} 업데이트" --body-file pr-body.md
else
  gh pr edit "$existing" --body-file pr-body.md
fi
```

환경 변수 `TOOL`, `VERSION`, `GH_TOKEN`은 matrix와 `github.token`에서 설정한다. PR 본문은 report의 이전 버전, 최신 안정 버전, source kind, Release 또는 compare URL, prerelease 목록, `toolbox update ${TOOL}` 명령을 포함한다.

- [ ] **Step 4: 수동 workflow를 선택 도구 방식으로 변경**

`workflow_dispatch.inputs.tool`을 필수 문자열로 받고 동일한 check와 candidate script를 실행한다. 선택 도구가 active stable update가 아니면 변경 없이 종료한다. 전체 lockfile refresh 코드는 제거한다.

- [ ] **Step 5: CI와 workflow 테스트 통과 확인**

Run: `python3 -m unittest tests.test_workflows -v`

Expected: 2 tests, `OK`

Run: `python3 -m unittest discover -s tests -v`

Expected: 전체 테스트 `OK`

- [ ] **Step 6: workflow commit**

```bash
git add .github/workflows/weekly-version-audit.yml .github/workflows/refresh-version-lock.yml .github/workflows/ci.yml tests/test_workflows.py
git commit -m "feat: propose one update PR per tool"
```

---

### Task 9: 문서, 전체 검증, 실제 dry-run

**Files:**
- Modify: `README.md`
- Modify: `docs/AUTOMATION.md`
- Modify: `docs/REGISTRY.md`
- Modify: `docs/RUNBOOK.md`

**Interfaces:**
- Consumes: 모든 구현 명령과 상태 이름
- Produces: 사용자가 실행할 운영 절차와 검증 기록

- [ ] **Step 1: 문서에 정확한 운영 명령 추가**

README와 RUNBOOK에 다음 순서를 적는다.

```bash
toolbox audit --json
toolbox snapshot-active --output active-tools.lock.json
GITHUB_TOKEN="$(gh auth token)" python3 scripts/check_versions.py check \
  --active active-tools.lock.json \
  --json-output /tmp/toolbox-version-report.json \
  --markdown-output /tmp/toolbox-version-report.md
toolbox update lazycodex --lock versions.lock.json
toolbox doctor
```

AUTOMATION에는 일요일 04:00 KST, 도구별 PR, 시험판 보고 전용, 자동 merge 금지를 적는다. REGISTRY에는 세 version policy, 두 lockfile, registry digest, argv 배열 치환 변수 `{source}`, `{version}`, `{version_core}`를 설명한다.

- [ ] **Step 2: 정적 검증 실행**

Run: `python3 -m json.tool registry.json >/dev/null && python3 -m json.tool versions.lock.json >/dev/null && python3 -m json.tool active-tools.lock.json >/dev/null`

Expected: exit 0

Run: `python3 -m compileall -q toolbox_core.py scripts tests`

Expected: exit 0

Run: `git diff --check`

Expected: exit 0, no output

- [ ] **Step 3: 전체 테스트 실행**

Run: `python3 -m unittest discover -s tests -v`

Expected: 모든 테스트 `OK`, 기존 19개 포함

- [ ] **Step 4: CLI 수동 QA**

Run: `./toolbox --help`

Expected: `audit`, `snapshot-active`, `reconcile`, `update`, `doctor` 표시

Run: `./toolbox update does-not-exist --lock versions.lock.json`

Expected: exit 2, `unknown tool(s): does-not-exist`, 파일 변경 없음

Run: `./toolbox snapshot-active --output /tmp/active-tools.lock.json`

Expected: exit 0, 사용자 경로 없이 활성 도구 이름과 현재 registry digest 기록

- [ ] **Step 5: 실제 원격 dry-run**

Run: `GITHUB_TOKEN="$(gh auth token)" python3 scripts/check_versions.py check --active /tmp/active-tools.lock.json --json-output /tmp/toolbox-version-report.json --markdown-output /tmp/toolbox-version-report.md`

Expected: 13개 독립 원격 각각 한 상태, 조회 오류 0, 시험판은 `prereleases`에만 존재, active stable update마다 서로 다른 후보 이름

Run: `jq -r '.sources[] | select(.status == "update" and .active == true) | [.name, .latest.version, .latest.source_kind] | @tsv' /tmp/toolbox-version-report.json`

Expected: 출력 행마다 도구가 한 번만 나타나며 `stablyai-orca`의 최신 rc는 안정 후보가 아님

- [ ] **Step 6: PR patch dry-run**

Run: `cp versions.lock.json /tmp/versions.lock.json && python3 scripts/apply_update_candidate.py --tool lazycodex --report /tmp/toolbox-version-report.json --lock /tmp/versions.lock.json`

Expected: branch key가 `automation/update-lazycodex-`로 시작하고, 원본 `versions.lock.json`은 바뀌지 않으며, 임시 lockfile의 lazycodex 항목 하나만 변경

Run: `git status --short`

Expected: 구현과 문서 변경 이외에 vendor checkout, runtime link, plugin cache 변경 없음

- [ ] **Step 7: 운영 문서와 최종 검증 commit**

```bash
git add README.md docs/AUTOMATION.md docs/REGISTRY.md docs/RUNBOOK.md
git commit -m "docs: document external tool update automation"
```

- [ ] **Step 8: 완료 전 최종 확인**

Run: `python3 -m unittest discover -s tests -v && ./toolbox audit --json >/tmp/toolbox-audit.json && ./toolbox doctor >/tmp/toolbox-doctor.json`

Expected: tests `OK`, audit와 doctor의 `ok` 값이 `true`

검증 결과에는 세 가지 런타임 가설을 기록한다. 첫째, Release API 실패가 `HEAD` 업데이트로 오인되지 않는지 오류 fixture로 확인한다. 둘째, dirty checkout이 실제 파일을 바꾸지 않는지 임시 Git 저장소로 확인한다. 셋째, 같은 후보를 두 번 적용해 branch key와 lockfile 결과가 같은지 반복 실행으로 확인한다.
