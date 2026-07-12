import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts import apply_update_candidate as auc
from scripts.apply_update_candidate import apply_candidate, branch_key, render_pr_body


class ApplyUpdateCandidateTests(unittest.TestCase):
    def candidate(self, name="one"):
        return {
            "name": name,
            "status": "update",
            "active": True,
            "url": f"https://github.com/example/{name}.git",
            "approved": {
                "url": f"https://github.com/example/{name}.git",
                "version": "v1.0.0",
                "revision": "old-1",
                "source_kind": "github-release",
            },
            "latest": {
                "version": "v2.0.0",
                "revision": "new-1",
                "source_kind": "github-release",
                "url": f"https://github.com/example/{name}/releases/tag/v2.0.0",
            },
            "prereleases": ["v2.1.0-rc.1"],
        }

    def lock(self):
        return {
            "schema_version": 2,
            "sources": {
                "one": {
                    "url": "https://github.com/example/one.git",
                    "version": "v1.0.0",
                    "revision": "old-1",
                    "source_kind": "github-release",
                },
                "two": {
                    "url": "https://github.com/example/two.git",
                    "version": "v1.0.0",
                    "revision": "old-2",
                    "source_kind": "github-release",
                },
            },
        }

    def test_only_selected_tool_changes_and_reapply_is_idempotent(self):
        lock = self.lock()
        original_other = copy.deepcopy(lock["sources"]["two"])
        report = {"sources": [self.candidate()]}

        result = apply_candidate(copy.deepcopy(lock), report, "one")
        reapplied = apply_candidate(copy.deepcopy(result), report, "one")

        self.assertEqual(
            result["sources"]["one"],
            {
                "url": "https://github.com/example/one.git",
                "version": "v2.0.0",
                "revision": "new-1",
                "source_kind": "github-release",
            },
        )
        self.assertEqual(result["sources"]["two"], original_other)
        self.assertEqual(reapplied, result)

    def test_rejects_non_candidate_duplicate_and_unknown_tool(self):
        lock = self.lock()
        inactive = self.candidate()
        inactive["active"] = False
        cases = {
            "inactive": {"sources": [inactive]},
            "duplicate": {"sources": [self.candidate(), self.candidate()]},
            "unknown": {"sources": [self.candidate("missing")]},
        }

        for label, report in cases.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                apply_candidate(copy.deepcopy(lock), report, "one")

    def test_branch_key_is_stable_and_safe(self):
        self.assertEqual(
            branch_key("stablyai-orca", "v1.4.136"),
            "automation/update-stablyai-orca-v1.4.136",
        )
        self.assertEqual(
            branch_key("../Tool Name", "release/1 + local"),
            "automation/update-Tool-Name-release-1-local",
        )
        self.assertEqual(
            branch_key("tool", "v1..2.lock"),
            "automation/update-tool-v1.2.lock-version",
        )

    def test_pr_body_contains_review_and_local_apply_evidence_without_secrets(self):
        candidate = self.candidate("stablyai-orca")
        candidate["latest"]["version"] = "v1.4.136"
        candidate["latest"]["url"] = (
            "https://user:secret@example.test/releases/v1.4.136?token=ghp_"
            + "a" * 24
        )
        candidate["prereleases"] = ["v1.4.137-rc.0", "/Users/alice/private"]
        approved = {"version": "v1.4.135", "revision": "old"}

        body = render_pr_body(candidate, approved)

        self.assertIn("v1.4.135", body)
        self.assertIn("v1.4.136", body)
        self.assertIn("v1.4.137-rc.0", body)
        self.assertIn("toolbox update stablyai-orca", body)
        self.assertIn("toolbox doctor", body)
        self.assertNotIn("secret", body)
        self.assertNotIn("ghp_", body)
        self.assertNotIn("/Users/alice", body)

    def test_pr_body_drops_url_fragments_with_secrets_or_local_paths(self):
        fragments = {
            "token": "access_token=supersecret",
            "local_path": "/Users/alice/private",
        }

        for label, fragment in fragments.items():
            with self.subTest(label=label):
                candidate = self.candidate()
                candidate["latest"]["url"] = (
                    "https://example.test/release?channel=stable#" + fragment
                )

                body = render_pr_body(
                    candidate, {"version": "v1.0.0", "revision": "old-1"}
                )

                self.assertIn(
                    "https://example.test/release?channel=stable", body
                )
                self.assertNotIn("#", body)
                self.assertNotIn("supersecret", body)
                self.assertNotIn("/Users/alice/private", body)

    def test_cli_writes_outputs_and_returns_two_for_non_candidate(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            lock_path = root / "versions.lock.json"
            report_path = root / "report.json"
            body_path = root / "body.md"
            lock_path.write_text(json.dumps(self.lock()), encoding="utf-8")
            report_path.write_text(
                json.dumps({"sources": [self.candidate()]}), encoding="utf-8"
            )
            stdout = io.StringIO()

            with contextlib.redirect_stdout(stdout):
                result = auc.main(
                    [
                        "--tool",
                        "one",
                        "--report",
                        str(report_path),
                        "--lock",
                        str(lock_path),
                        "--body-output",
                        str(body_path),
                    ]
                )

            self.assertEqual(result, 0)
            self.assertEqual(
                stdout.getvalue(), "automation/update-one-v2.0.0\n"
            )
            self.assertEqual(
                json.loads(lock_path.read_text(encoding="utf-8"))["sources"][
                    "one"
                ]["revision"],
                "new-1",
            )
            self.assertTrue(body_path.read_text(encoding="utf-8").endswith("\n"))

            unchanged = lock_path.read_text(encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                result = auc.main(
                    [
                        "--tool",
                        "missing",
                        "--report",
                        str(report_path),
                        "--lock",
                        str(lock_path),
                        "--body-output",
                        str(body_path),
                    ]
                )
            self.assertEqual(result, 2)
            self.assertEqual(lock_path.read_text(encoding="utf-8"), unchanged)

            unsafe = self.candidate("💥")
            unsafe_lock = self.lock()
            unsafe_lock["sources"]["💥"] = unsafe_lock["sources"].pop("one")
            lock_path.write_text(json.dumps(unsafe_lock), encoding="utf-8")
            report_path.write_text(
                json.dumps({"sources": [unsafe]}), encoding="utf-8"
            )
            unchanged = lock_path.read_text(encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                result = auc.main(
                    [
                        "--tool",
                        "💥",
                        "--report",
                        str(report_path),
                        "--lock",
                        str(lock_path),
                        "--body-output",
                        str(body_path),
                    ]
                )
            self.assertEqual(result, 2)
            self.assertEqual(lock_path.read_text(encoding="utf-8"), unchanged)


if __name__ == "__main__":
    unittest.main()
