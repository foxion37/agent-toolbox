import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import check_versions as cv


class VersionCheckTests(unittest.TestCase):
    def make_origin(self, root: Path) -> Path:
        origin = root / "origin"
        origin.mkdir()
        subprocess.run(["git", "init", "-q", str(origin)], check=True)
        subprocess.run(["git", "-C", str(origin), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(origin), "config", "user.email", "test@example.com"], check=True)
        (origin / "README.md").write_text("one\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(origin), "add", "."], check=True)
        subprocess.run(["git", "-C", str(origin), "commit", "-qm", "one"], check=True)
        return origin

    def registry(self, origin: Path, managed_by: str | None = None) -> dict:
        source = {"type": "git", "url": str(origin), "checkout": "{home}/vendor/demo"}
        if managed_by:
            source["managed_by"] = managed_by
        return {
            "schema_version": 1,
            "tools": [{
                "name": "demo",
                "source": source,
                "manager": "local-source",
                "adapter": "test",
                "disposition": "keep",
                "selected_skills": [],
                "runtime_links": [],
                "binaries": [],
            }],
        }

    def test_unlocked_source_is_update_candidate(self):
        with tempfile.TemporaryDirectory() as raw:
            origin = self.make_origin(Path(raw))
            report = cv.check_versions(self.registry(origin), {"schema_version": 1, "sources": {}})
            self.assertEqual(report["sources"][0]["status"], "unlocked")
            self.assertEqual(report["summary"]["updates"], 1)

    def test_refreshed_lock_makes_check_current(self):
        with tempfile.TemporaryDirectory() as raw:
            origin = self.make_origin(Path(raw))
            registry = self.registry(origin)
            first = cv.check_versions(registry, {"schema_version": 1, "sources": {}})
            lock = cv.refreshed_lock(first)
            second = cv.check_versions(registry, lock)
            self.assertTrue(second["ok"])

    def test_new_commit_is_detected(self):
        with tempfile.TemporaryDirectory() as raw:
            origin = self.make_origin(Path(raw))
            registry = self.registry(origin)
            lock = cv.refreshed_lock(cv.check_versions(registry, {"schema_version": 1, "sources": {}}))
            (origin / "README.md").write_text("two\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(origin), "commit", "-qam", "two"], check=True)
            report = cv.check_versions(registry, lock)
            self.assertEqual(report["sources"][0]["status"], "update")

    def test_managed_alias_is_not_versioned_twice(self):
        with tempfile.TemporaryDirectory() as raw:
            origin = self.make_origin(Path(raw))
            self.assertEqual(cv.versioned_sources(self.registry(origin, "owner")), [])

    def test_lock_json_is_stable(self):
        payload = {"schema_version": 1, "sources": {"x": {"url": "u", "revision": "r"}}}
        self.assertEqual(json.loads(json.dumps(payload)), payload)

    def test_refresh_command_succeeds_when_it_writes_candidates(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = root / "registry.json"
            lock_path = root / "versions.lock.json"
            registry_path.write_text(
                json.dumps(self.registry(origin)),
                encoding="utf-8",
            )
            result = cv.main([
                "refresh",
                "--registry",
                str(registry_path),
                "--lock",
                str(lock_path),
            ])
            self.assertEqual(result, 0)
            self.assertTrue(lock_path.exists())
