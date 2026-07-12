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

    def test_tag_pattern_filters_invalid_prerelease_tags(self):
        pattern = r"^v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$"
        self.assertEqual(select_tag(["docs-rc1", "v5.0.0-rc.1"], pattern), (None, ["v5.0.0-rc.1"]))


if __name__ == "__main__":
    unittest.main()
