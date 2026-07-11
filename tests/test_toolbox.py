import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import toolbox_core as tb


class ToolboxTests(unittest.TestCase):
    def context(self, root: Path, registry: Path) -> tb.Context:
        return tb.Context(
            home=root / "home",
            data_home=root / "data",
            bin_dir=root / "home/.local/bin",
            registry_path=registry,
        )

    def make_origin(self, root: Path) -> Path:
        origin = root / "origin"
        origin.mkdir()
        subprocess.run(["git", "init", "-q", str(origin)], check=True)
        subprocess.run(["git", "-C", str(origin), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(origin), "config", "user.email", "test@example.com"], check=True)
        (origin / "skills/demo").mkdir(parents=True)
        (origin / "skills/demo/SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(origin), "add", "."], check=True)
        subprocess.run(["git", "-C", str(origin), "commit", "-qm", "init"], check=True)
        return origin

    def make_registry(self, root: Path, origin: Path) -> Path:
        path = root / "registry.json"
        path.write_text(json.dumps({
            "schema_version": 1,
            "tools": [{
                "name": "demo",
                "source": {"type": "git", "url": str(origin), "checkout": "{home}/vendor/demo"},
                "manager": "local-source", "adapter": "skill-links", "disposition": "keep",
                "skill_root": "{source}/skills", "runtime_roots": ["{home}/.codex/skills"],
                "selected_skills": ["demo"], "runtime_links": [], "binaries": []
            }]
        }), encoding="utf-8")
        return path

    def test_load_registry_rejects_duplicate_names(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "registry.json"
            tool = {"name": "x", "source": {"type": "git", "url": "x"}, "manager": "m", "adapter": "a", "disposition": "keep", "selected_skills": [], "runtime_links": [], "binaries": []}
            path.write_text(json.dumps({"schema_version": 1, "tools": [tool, tool]}))
            with self.assertRaises(tb.ToolboxError):
                tb.load_registry(path)

    def test_reconcile_is_dry_run_by_default(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            result = tb.reconcile(registry, context, apply=False)
            self.assertFalse(result["applied"])
            self.assertFalse((context.home / "vendor/demo").exists())

    def test_reconcile_clones_and_links_then_audit_passes(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            link = context.home / ".codex/skills/demo"
            self.assertTrue(link.is_symlink())
            self.assertEqual(
                link.readlink(),
                context.home / "developer/skills/vendor-packages/demo/demo",
            )
            self.assertTrue(tb.audit(registry, context)["ok"])

    def test_occupied_link_path_is_backed_up(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            target = root / "target"
            target.mkdir()
            path = root / "home/.codex/skills/demo"
            path.mkdir(parents=True)
            context = self.context(root, root / "registry.json")
            self.assertEqual(tb._replace_link(path, target, context), "linked")
            self.assertTrue(path.is_symlink())
            self.assertTrue(any((context.data_home / "backups").rglob("demo")))

    def test_remove_disposition_creates_no_links(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text())
            data["tools"][0]["disposition"] = "remove"
            registry_path.write_text(json.dumps(data))
            registry = tb.load_registry(registry_path)
            self.assertEqual(list(tb.link_specs(registry, self.context(root, registry_path))), [])

    def test_duplicate_link_path_is_rejected_before_apply(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text())
            duplicate = dict(data["tools"][0])
            duplicate["name"] = "second"
            duplicate["source"] = dict(duplicate["source"])
            duplicate["runtime_links"] = [{
                "path": "{home}/.codex/skills/demo",
                "target": "{source}/skills/demo",
            }]
            duplicate["selected_skills"] = []
            data["tools"].append(duplicate)
            registry_path.write_text(json.dumps(data))
            with self.assertRaises(tb.ToolboxError):
                tb.reconcile(tb.load_registry(registry_path), self.context(root, registry_path), apply=True)

    def test_git_error_is_reported(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            source = root / "home/vendor/demo"
            (source / ".git").mkdir(parents=True)
            report = tb.audit(tb.load_registry(registry_path), self.context(root, registry_path))
            self.assertEqual(report["tools"][0]["status"], "git-error")

    def test_second_update_is_unchanged(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            result = tb.update_tools(registry, context, ["demo"])
            self.assertEqual(result["actions"][0]["action"], "unchanged")


if __name__ == "__main__":
    unittest.main()
