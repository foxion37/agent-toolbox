import unittest
from unittest.mock import patch

from scripts.version_resolver import (
    parse_github_repo,
    parse_semver_tag,
    resolve_tag_commit,
    resolve_tool_version,
    select_release,
    select_tag,
)


class VersionResolverTests(unittest.TestCase):
    def test_parse_github_repo_accepts_registered_url(self):
        self.assertEqual(parse_github_repo("https://github.com/stablyai/orca.git"), "stablyai/orca")

    def test_annotated_tag_resolves_to_commit(self):
        responses = {
            "/repos/owner/repo/git/ref/tags/v1.2.3": {"object": {"type": "tag", "sha": "tag-sha"}},
            "/repos/owner/repo/git/tags/tag-sha": {"object": {"type": "commit", "sha": "commit-sha"}},
        }
        self.assertEqual(resolve_tag_commit("owner/repo", "v1.2.3", responses.__getitem__), "commit-sha")

    def test_annotated_tag_resolves_at_depth_limit(self):
        responses = {
            "/repos/owner/repo/git/ref/tags/v1.2.3": {"object": {"type": "tag", "sha": "tag-1"}},
            "/repos/owner/repo/git/tags/tag-1": {"object": {"type": "tag", "sha": "tag-2"}},
            "/repos/owner/repo/git/tags/tag-2": {"object": {"type": "tag", "sha": "tag-3"}},
            "/repos/owner/repo/git/tags/tag-3": {"object": {"type": "tag", "sha": "tag-4"}},
            "/repos/owner/repo/git/tags/tag-4": {"object": {"type": "tag", "sha": "tag-5"}},
            "/repos/owner/repo/git/tags/tag-5": {"object": {"type": "commit", "sha": "commit-sha"}},
        }
        self.assertEqual(resolve_tag_commit("owner/repo", "v1.2.3", responses.__getitem__), "commit-sha")

    def test_release_api_failure_does_not_fall_back_to_head(self):
        tool = {
            "name": "demo",
            "source": {"url": "https://github.com/owner/repo.git"},
            "version_policy": {"kind": "github-release"},
        }
        with patch("scripts.version_resolver.github_json", side_effect=RuntimeError("rate limited")), patch(
            "scripts.version_resolver.remote_head"
        ) as get_head:
            with self.assertRaisesRegex(RuntimeError, "rate limited"):
                resolve_tool_version(tool, "token")
        get_head.assert_not_called()

    def test_release_resolves_stable_tag_and_reports_prerelease(self):
        tool = {
            "name": "demo",
            "source": {"url": "https://github.com/owner/repo.git"},
            "version_policy": {"kind": "github-release"},
        }
        responses = {
            "/repos/owner/repo/releases?per_page=100": [
                {"tag_name": "v1.3.0-rc.1", "draft": False, "prerelease": True, "published_at": "2026-07-12T00:00:00Z"},
                {"tag_name": "v1.2.3", "draft": False, "prerelease": False, "published_at": "2026-07-11T00:00:00Z"},
            ],
            "/repos/owner/repo/git/ref/tags/v1.2.3": {"object": {"type": "commit", "sha": "commit-sha"}},
        }
        with patch("scripts.version_resolver.github_json", side_effect=lambda path, token: responses[path]):
            resolution = resolve_tool_version(tool, "token")
        self.assertEqual(resolution.stable.version, "v1.2.3")
        self.assertEqual(resolution.stable.revision, "commit-sha")
        self.assertEqual(resolution.stable.source_kind, "github-release")
        self.assertEqual(resolution.prereleases, ("v1.3.0-rc.1",))

    def test_release_with_only_prerelease_has_no_stable_version(self):
        tool = {
            "name": "demo",
            "source": {"url": "https://github.com/owner/repo.git"},
            "version_policy": {"kind": "github-release"},
        }
        releases = [
            {"tag_name": "v2.0.0-rc.1", "draft": False, "prerelease": True, "published_at": "2026-07-12T00:00:00Z"}
        ]
        with patch("scripts.version_resolver.github_json", return_value=releases):
            resolution = resolve_tool_version(tool, None)
        self.assertIsNone(resolution.stable)
        self.assertEqual(resolution.prereleases, ("v2.0.0-rc.1",))

    def test_github_tag_resolves_lightweight_tag(self):
        tool = {
            "name": "demo",
            "source": {"url": "https://github.com/owner/repo.git"},
            "version_policy": {
                "kind": "github-tag",
                "tag_pattern": r"^v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$",
                "version_scheme": "semver",
            },
        }
        responses = {
            "/repos/owner/repo/tags?per_page=100": [{"name": "v1.2.3"}],
            "/repos/owner/repo/git/ref/tags/v1.2.3": {"object": {"type": "commit", "sha": "commit-sha"}},
        }
        with patch("scripts.version_resolver.github_json", side_effect=lambda path, token: responses[path]):
            resolution = resolve_tool_version(tool, None)
        self.assertEqual(resolution.stable.version, "v1.2.3")
        self.assertEqual(resolution.stable.revision, "commit-sha")
        self.assertEqual(resolution.stable.source_kind, "github-tag")

    def test_git_head_uses_only_ls_remote_result(self):
        tool = {
            "name": "demo",
            "source": {"url": "https://example.test/repo.git"},
            "version_policy": {"kind": "git-head"},
        }
        with patch("scripts.version_resolver.remote_head", return_value="0123456789abcdef") as get_head:
            resolution = resolve_tool_version(tool, None)
        get_head.assert_called_once_with("https://example.test/repo.git")
        self.assertEqual(resolution.stable.version, "sha-0123456789ab")
        self.assertEqual(resolution.stable.revision, "0123456789abcdef")
        self.assertEqual(resolution.stable.source_kind, "git-head")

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

    def test_tag_pattern_filters_invalid_prerelease_tags(self):
        pattern = r"^v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$"
        self.assertEqual(select_tag(["docs-rc1", "v5.0.0-rc.1"], pattern), (None, ["v5.0.0-rc.1"]))


if __name__ == "__main__":
    unittest.main()
