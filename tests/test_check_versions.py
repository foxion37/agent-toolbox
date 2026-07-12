import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import check_versions as cv
from scripts.version_resolver import (
    ResolvedVersion,
    UnsupportedVersion,
    VersionResolution,
)
from toolbox_core import ToolboxError, registry_digest


class VersionCheckTests(unittest.TestCase):
    def registry_with_tools(self, *names):
        return {
            "schema_version": 1,
            "tools": [
                {
                    "name": name,
                    "source": {
                        "type": "git",
                        "url": f"https://github.com/example/{name}.git",
                        "checkout": f"{{home}}/vendor/{name}",
                    },
                    "manager": "local-source",
                    "adapter": "test",
                    "disposition": "keep",
                    "selected_skills": [],
                    "runtime_links": [],
                    "binaries": [],
                    "version_policy": {"kind": "github-release"},
                    "update_strategy": {"kind": "source-linked"},
                    "verification": {
                        "smoke_command": [
                            "git",
                            "-C",
                            "{source}",
                            "rev-parse",
                            "HEAD",
                        ]
                    },
                }
                for name in names
            ],
        }

    def lock_for(self, name, revision, *, url=None):
        return {
            "schema_version": 2,
            "sources": {
                name: {
                    "url": url or f"https://github.com/example/{name}.git",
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

    @staticmethod
    def resolution(revision="same", *, prereleases=()):
        return VersionResolution(
            stable=ResolvedVersion(
                "v1.0.0",
                revision,
                "github-release",
                "https://example.test/releases/v1.0.0",
            ),
            prereleases=tuple(prereleases),
        )

    def test_report_keeps_other_results_when_one_source_fails(self):
        registry = self.registry_with_tools("current", "broken", "inactive")
        lock = self.lock_for("current", revision="same")
        active = self.active_snapshot(registry, "current", "broken")

        def resolver(tool, token):
            if tool["name"] == "broken":
                raise RuntimeError("rate limited")
            return self.resolution(prereleases=("v1.1.0-rc.1",))

        report = cv.check_versions(registry, lock, active, resolver, token=None)
        statuses = {item["name"]: item["status"] for item in report["sources"]}
        self.assertEqual(
            statuses,
            {"broken": "error", "current": "current", "inactive": "inactive"},
        )
        self.assertEqual(report["summary"]["errors"], 1)
        self.assertEqual(report["summary"]["prereleases"], 1)

    def test_update_candidates_include_only_active_stable_updates(self):
        report = {
            "snapshot_valid": True,
            "sources": [
                {
                    "name": "one",
                    "status": "update",
                    "active": True,
                    "latest": {"version": "v2.0.0", "revision": "new"},
                },
                {
                    "name": "two",
                    "status": "inactive",
                    "active": False,
                    "latest": {"version": "v2.0.0", "revision": "new"},
                },
                {
                    "name": "three",
                    "status": "prerelease-only",
                    "active": True,
                    "latest": None,
                },
            ],
        }
        self.assertEqual(
            [item["name"] for item in cv.update_candidates(report)], ["one"]
        )

    def test_unsupported_policy_is_separate_from_remote_error(self):
        registry = self.registry_with_tools("unsupported")
        active = self.active_snapshot(registry, "unsupported")

        def resolver(tool, token):
            raise UnsupportedVersion("repository has no stable release or prerelease")

        report = cv.check_versions(
            registry,
            {"schema_version": 2, "sources": {}},
            active,
            resolver,
            token=None,
        )
        self.assertEqual(report["sources"][0]["status"], "unsupported")
        self.assertEqual(report["summary"]["errors"], 0)
        self.assertEqual(report["summary"]["unsupported"], 1)

    def test_invalid_snapshot_still_resolves_all_sources_but_has_no_candidates(self):
        registry = self.registry_with_tools("one", "two")
        lock = {
            "schema_version": 2,
            "sources": {
                **self.lock_for("one", "old")["sources"],
                **self.lock_for("two", "old")["sources"],
            },
        }
        active = self.active_snapshot(registry, "one", "two")
        active["registry_digest"] = "outdated"
        calls = []

        def resolver(tool, token):
            calls.append(tool["name"])
            return self.resolution("new")

        report = cv.check_versions(registry, lock, active, resolver, token=None)
        self.assertEqual(calls, ["one", "two"])
        self.assertFalse(report["snapshot_valid"])
        self.assertEqual(report["update_candidates"], [])
        self.assertEqual(cv.update_candidates(report), [])

    def test_invalid_snapshot_representation_still_resolves_sources(self):
        registry = self.registry_with_tools("one")
        calls = []

        def resolver(tool, token):
            calls.append(tool["name"])
            return self.resolution("new")

        report = cv.check_versions(
            registry,
            self.lock_for("one", "old"),
            {
                "active_tools": [],
                "snapshot_error": "active snapshot is not valid JSON",
            },
            resolver,
            token=None,
        )

        self.assertEqual(calls, ["one"])
        self.assertFalse(report["snapshot_valid"])
        self.assertEqual(
            report["snapshot_error"], "active snapshot is not valid JSON"
        )
        self.assertEqual(report["update_candidates"], [])

    def test_status_order_covers_unlocked_source_changed_update_and_prerelease(self):
        registry = self.registry_with_tools(
            "unlocked", "source-changed", "update", "prerelease"
        )
        lock = {
            "schema_version": 2,
            "sources": {
                **self.lock_for("source-changed", "same", url="https://old.test")[
                    "sources"
                ],
                **self.lock_for("update", "old")["sources"],
                **self.lock_for("prerelease", "old")["sources"],
            },
        }
        active = self.active_snapshot(registry, *[tool["name"] for tool in registry["tools"]])

        def resolver(tool, token):
            if tool["name"] == "prerelease":
                return VersionResolution(stable=None, prereleases=("v2.0.0-rc.1",))
            return self.resolution("new" if tool["name"] == "update" else "same")

        report = cv.check_versions(registry, lock, active, resolver, token=None)
        statuses = {item["name"]: item["status"] for item in report["sources"]}
        self.assertEqual(
            statuses,
            {
                "prerelease": "prerelease-only",
                "source-changed": "source-changed",
                "unlocked": "unlocked",
                "update": "update",
            },
        )

    def test_managed_alias_is_not_versioned_twice(self):
        registry = self.registry_with_tools("owner", "alias")
        registry["tools"][1]["source"]["managed_by"] = "owner"
        self.assertEqual(
            [tool["name"] for tool in cv.versioned_sources(registry)], ["owner"]
        )

    def test_load_lock_requires_exact_v2_source_shape(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "versions.lock.json"
            payload = self.lock_for("one", "same")
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(cv.load_lock(path), payload)

            payload["sources"]["one"]["extra"] = "not-allowed"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ToolboxError, "exactly"):
                cv.load_lock(path)

    def test_load_active_snapshot_validates_contract(self):
        registry = self.registry_with_tools("one")
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "active-tools.lock.json"
            payload = self.active_snapshot(registry, "one")
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(cv.load_active_snapshot(path), payload)

            payload["active_tools"] = ["one", "one"]
            path.write_text(json.dumps(payload), encoding="utf-8")
            invalid = cv.load_active_snapshot(path)
            self.assertEqual(invalid["active_tools"], [])
            self.assertIn("sorted unique", invalid["snapshot_error"])

    def test_cli_missing_malformed_or_invalid_snapshot_still_reports(self):
        registry = self.registry_with_tools("one")
        lock = self.lock_for("one", "old")
        invalid_payloads = {
            "missing": None,
            "malformed": "{not-json",
            "schema-invalid": json.dumps(
                {
                    "schema_version": 99,
                    "generated_at": "2026-07-12T00:00:00+00:00",
                    "registry_digest": registry_digest(registry),
                    "active_tools": ["one"],
                }
            ),
        }

        for case, active_payload in invalid_payloads.items():
            with self.subTest(case=case), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                registry_path = root / "registry.json"
                lock_path = root / "versions.lock.json"
                active_path = root / "private" / "active-tools.lock.json"
                registry_path.write_text(json.dumps(registry), encoding="utf-8")
                lock_path.write_text(json.dumps(lock), encoding="utf-8")
                if active_payload is not None:
                    active_path.parent.mkdir()
                    active_path.write_text(active_payload, encoding="utf-8")
                stdout = io.StringIO()

                with mock.patch.object(
                    cv, "resolve_tool_version", return_value=self.resolution("new")
                ) as resolver, contextlib.redirect_stdout(stdout):
                    result = cv.main(
                        [
                            "check",
                            "--registry",
                            str(registry_path),
                            "--lock",
                            str(lock_path),
                            "--active",
                            str(active_path),
                        ]
                    )

                report = json.loads(stdout.getvalue())
                self.assertEqual(result, 2)
                resolver.assert_called_once()
                self.assertFalse(report["snapshot_valid"])
                self.assertTrue(report["snapshot_error"])
                self.assertEqual(report["update_candidates"], [])
                self.assertNotIn(str(root), stdout.getvalue())

    def test_public_reports_redact_paths_and_tokens_but_keep_public_urls(self):
        registry = self.registry_with_tools("broken")
        active = self.active_snapshot(registry, "broken")
        secret_error = (
            "failed at /Users/example/private with ghp_abcdefghijklmnopqrstuvwxyz123456 "
            "github_pat_11AA_secret_value and Bearer bearer-secret; "
            "see https://github.com/example/broken/releases"
        )

        def resolver(tool, token):
            raise RuntimeError(secret_error)

        report = cv.check_versions(
            registry,
            {"schema_version": 2, "sources": {}},
            active,
            resolver,
            token=None,
        )
        json_payload = json.dumps(report)
        markdown_payload = cv.markdown(report)

        for payload in (json_payload, markdown_payload):
            self.assertNotIn("/Users/example/private", payload)
            self.assertNotIn("ghp_", payload)
            self.assertNotIn("github_pat_", payload)
            self.assertNotIn("bearer-secret", payload)
            self.assertIn("https://github.com/example/broken/releases", payload)

    def test_cli_stderr_redacts_load_error_path_and_tokens(self):
        stderr = io.StringIO()
        error = ToolboxError(
            "cannot read /Users/example/private: ghp_abcdefghijklmnopqrstuvwxyz123456 "
            "github_pat_11AA_secret_value Bearer bearer-secret"
        )

        with mock.patch.object(cv, "load_registry", side_effect=error), (
            contextlib.redirect_stderr(stderr)
        ):
            result = cv.main(["check"])

        payload = stderr.getvalue()
        self.assertEqual(result, 2)
        self.assertNotIn("/Users/example/private", payload)
        self.assertNotIn("ghp_", payload)
        self.assertNotIn("github_pat_", payload)
        self.assertNotIn("bearer-secret", payload)

    def test_cli_keeps_json_on_stdout_and_writes_only_requested_outputs(self):
        registry = self.registry_with_tools("one")
        lock = self.lock_for("one", "same")
        active = self.active_snapshot(registry, "one")
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            registry_path = root / "registry.json"
            lock_path = root / "versions.lock.json"
            active_path = root / "active-tools.lock.json"
            json_output = root / "report.json"
            markdown_output = root / "report.md"
            registry_path.write_text(json.dumps(registry), encoding="utf-8")
            lock_path.write_text(json.dumps(lock), encoding="utf-8")
            active_path.write_text(json.dumps(active), encoding="utf-8")
            stdout = io.StringIO()

            with mock.patch.object(
                cv, "resolve_tool_version", return_value=self.resolution()
            ), contextlib.redirect_stdout(stdout):
                result = cv.main(
                    [
                        "check",
                        "--registry",
                        str(registry_path),
                        "--lock",
                        str(lock_path),
                        "--active",
                        str(active_path),
                        "--json-output",
                        str(json_output),
                        "--markdown-output",
                        str(markdown_output),
                    ]
                )

            self.assertEqual(result, 0)
            self.assertEqual(json.loads(stdout.getvalue()), json.loads(json_output.read_text()))
            self.assertIn("# 외부 도구 버전 점검", markdown_output.read_text())

    def test_refresh_command_is_removed(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cv.build_parser().parse_args(["refresh"])


if __name__ == "__main__":
    unittest.main()
