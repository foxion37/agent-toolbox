import datetime as dt
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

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
                "selected_skills": ["demo"], "runtime_links": [], "binaries": [],
                "version_policy": {"kind": "git-head"},
                "update_strategy": {"kind": "source-linked"},
                "verification": {
                    "smoke_command": ["git", "-C", "{source}", "rev-parse", "HEAD"]
                },
            }]
        }), encoding="utf-8")
        return path

    def version_lock(self, origin: Path, revision: str, version: str = "v1.0.0") -> dict:
        return {
            "schema_version": 2,
            "sources": {
                "demo": {
                    "url": str(origin),
                    "version": version,
                    "revision": revision,
                    "source_kind": "git-head",
                }
            },
        }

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
            "source": {
                "type": "git",
                "url": "https://github.com/o/r.git",
                "managed_by": "parent",
            },
            "manager": "cache",
            "adapter": "generated",
            "disposition": "keep",
            "selected_skills": [],
            "runtime_links": [],
            "binaries": [],
        }
        tb.validate_tool_policy(tool)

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

    def test_link_replacement_uses_atomic_replace(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            target = root / "target"
            target.mkdir()
            path = root / "home/.codex/skills/demo"
            path.parent.mkdir(parents=True)
            path.symlink_to(root / "old-target")
            context = self.context(root, root / "registry.json")
            original_replace = os.replace
            with patch("toolbox_core.os.replace", wraps=original_replace) as replace:
                self.assertEqual(tb._replace_link(path, target, context), "linked")
            staged, destination = replace.call_args.args
            self.assertEqual(staged.parent, path.parent)
            self.assertEqual(destination, path)
            self.assertEqual(path.readlink(), target)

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

    def test_direct_source_skill_runtime_link_is_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text())
            data["tools"][0]["runtime_links"] = [{
                "path": "{home}/.hermes/skills/research/demo",
                "target": "{source}/skills/demo",
            }]
            registry_path.write_text(json.dumps(data))
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            report = tb.audit(registry, context)
            self.assertIn("runtime-link-ssot", [issue["check"] for issue in report["issues"]])
            with self.assertRaisesRegex(tb.ToolboxError, "must target a declared SSOT skill"):
                tb.reconcile(registry, context, apply=True)
            self.assertFalse((context.home / "vendor/demo").exists())

    def test_other_tool_ssot_runtime_link_is_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text())
            data["tools"][0]["runtime_links"] = [{
                "path": "{home}/.hermes/skills/research/demo",
                "target": "{home}/developer/skills/vendor-packages/other/demo",
            }]
            registry_path.write_text(json.dumps(data))
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            report = tb.audit(registry, context)
            self.assertIn("runtime-link-ssot", [issue["check"] for issue in report["issues"]])
            with self.assertRaisesRegex(tb.ToolboxError, "must target a declared SSOT skill"):
                tb.reconcile(registry, context, apply=True)
            self.assertFalse((context.home / "vendor/demo").exists())

    def test_noncanonical_tool_ssot_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            for target in [
                "{home}/developer/skills/vendor-packages/demo",
                "{home}/developer/skills/vendor-packages/demo/demo/extra",
            ]:
                with self.subTest(target=target):
                    registry_path = self.make_registry(root, origin)
                    data = json.loads(registry_path.read_text())
                    data["tools"][0]["runtime_links"] = [{
                        "path": "{home}/.hermes/skills/research/demo",
                        "target": target,
                    }]
                    registry_path.write_text(json.dumps(data))
                    registry = tb.load_registry(registry_path)
                    context = self.context(root, registry_path)
                    report = tb.audit(registry, context)
                    self.assertIn("runtime-link-ssot", [issue["check"] for issue in report["issues"]])
                    with self.assertRaisesRegex(tb.ToolboxError, "must target a declared SSOT skill"):
                        tb.reconcile(registry, context, apply=True)
                    self.assertFalse((context.home / "vendor/demo").exists())

    def test_runtime_link_target_is_normalized_before_replacement(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            external = root / "external/dir"
            external.mkdir(parents=True)
            (origin / "skills/demo/child").symlink_to(external, target_is_directory=True)
            subprocess.run(["git", "-C", str(origin), "add", "."], check=True)
            subprocess.run(["git", "-C", str(origin), "commit", "-qm", "child link"], check=True)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text())
            data["tools"][0]["runtime_links"] = [{
                "path": "{home}/.hermes/skills/research/demo",
                "target": "{home}/developer/skills/vendor-packages/demo/demo/child/..",
            }]
            registry_path.write_text(json.dumps(data))
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            link = context.home / ".hermes/skills/research/demo"
            canonical = context.home / "developer/skills/vendor-packages/demo/demo"
            self.assertEqual(link.readlink(), canonical)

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
            revision = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            result = tb.update_tools(
                registry, self.version_lock(origin, revision), context, ["demo"]
            )
            self.assertEqual(result["actions"][0]["action"], "unchanged")

    def test_load_version_lock_requires_schema_v2_and_exact_revision(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "versions.lock.json"
            path.write_text(json.dumps({"schema_version": 1, "sources": {}}))
            with self.assertRaisesRegex(tb.ToolboxError, "schema_version 2"):
                tb.load_version_lock(path)

            path.write_text(json.dumps({
                "schema_version": 2,
                "sources": {
                    "demo": {
                        "url": "https://example.com/demo.git",
                        "version": "v1.0.0",
                        "revision": "not-a-revision",
                        "source_kind": "git-head",
                    }
                },
            }))
            with self.assertRaisesRegex(tb.ToolboxError, "40-character"):
                tb.load_version_lock(path)

    def test_update_uses_approved_revision_not_remote_head(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            (origin / "README.md").write_text("new head\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(origin), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(origin), "commit", "-qm", "new head"], check=True)
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)

            result = tb.update_tools(
                registry, self.version_lock(origin, approved), context, ["demo"]
            )

            checkout = context.home / "vendor/demo"
            actual = subprocess.run(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            self.assertEqual(actual, approved)
            self.assertEqual(result["actions"][0]["approved_revision"], approved)
            self.assertEqual(result["actions"][0]["smoke_output"], approved)

    def test_dirty_checkout_is_not_changed_or_staged(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            checkout = context.home / "vendor/demo"
            marker = checkout / "README.md"
            marker.write_text("local change\n", encoding="utf-8")

            with patch("toolbox_core._stage_revision") as stage:
                with self.assertRaisesRegex(tb.ToolboxError, "dirty checkout"):
                    tb.update_tools(
                        registry, self.version_lock(origin, approved), context, ["demo"]
                    )
                stage.assert_not_called()
            self.assertEqual(marker.read_text(encoding="utf-8"), "local change\n")

    def test_lock_url_mismatch_is_rejected_before_staging(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            revision = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            lock = self.version_lock(origin, revision)
            lock["sources"]["demo"]["url"] = "https://example.com/wrong.git"

            with patch("toolbox_core._stage_revision") as stage:
                with self.assertRaisesRegex(tb.ToolboxError, "lock URL mismatch"):
                    tb.update_tools(registry, lock, context, ["demo"])
                stage.assert_not_called()

    def test_verification_failure_restores_previous_checkout(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            before = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            branch = subprocess.run(
                ["git", "-C", str(origin), "branch", "--show-current"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            (origin / "README.md").write_text("approved\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(origin), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(origin), "commit", "-qm", "approved"], check=True)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text(encoding="utf-8"))
            data["tools"][0]["verification"]["smoke_command"] = [
                "git", "-C", "{source}", "rev-parse", "missing-ref"
            ]
            registry_path.write_text(json.dumps(data), encoding="utf-8")
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            subprocess.run(["git", "-C", str(origin), "checkout", "--detach", before], check=True, stdout=subprocess.PIPE)
            tb.reconcile(registry, context, apply=True)
            subprocess.run(["git", "-C", str(origin), "checkout", branch], check=True, stdout=subprocess.PIPE)

            with self.assertRaisesRegex(tb.ToolboxError, "verification failed"):
                tb.update_tools(
                    registry, self.version_lock(origin, approved), context, ["demo"]
                )

            checkout = context.home / "vendor/demo"
            actual = subprocess.run(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            self.assertEqual(actual, before)
            self.assertFalse(any(checkout.parent.glob("demo-backup-*")))

    def test_audit_failure_restores_previous_checkout(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            checkout = context.home / "vendor/demo"
            before = subprocess.run(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            (origin / "README.md").write_text("approved\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(origin), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(origin), "commit", "-qm", "approved"], check=True)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()

            with patch("toolbox_core.audit", return_value={"ok": False}):
                with self.assertRaisesRegex(tb.ToolboxError, "post-update audit failed"):
                    tb.update_tools(
                        registry, self.version_lock(origin, approved), context, ["demo"]
                    )

            actual = subprocess.run(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            self.assertEqual(actual, before)

    def test_official_installer_preflight_mismatch_does_not_install(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text(encoding="utf-8"))
            data["tools"][0]["update_strategy"] = {"kind": "official-installer"}
            data["tools"][0]["verification"]["install_command"] = [
                "npx", "--yes", "--package", "oh-my-openagent@{version_core}",
                "omo", "install", "--platform=codex", "--no-tui",
            ]
            registry_path.write_text(json.dumps(data), encoding="utf-8")
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            (origin / "README.md").write_text("approved installer source\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(origin), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(origin), "commit", "-qm", "approved installer source"], check=True)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            before = subprocess.run(
                ["git", "-C", str(context.home / "vendor/demo"), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()

            with patch("toolbox_core._run_argv", return_value="9.9.9") as run:
                with self.assertRaisesRegex(tb.ToolboxError, "preflight version mismatch"):
                    tb.update_tools(
                        registry,
                        self.version_lock(origin, approved, "v1.0.0"),
                        context,
                        ["demo"],
                    )

            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ["npm", "view", "oh-my-openagent@1.0.0", "version"])
            after = subprocess.run(
                ["git", "-C", str(context.home / "vendor/demo"), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            self.assertEqual(after, before)

    def test_official_installer_uses_exact_approved_package_after_preflight(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text(encoding="utf-8"))
            data["tools"][0]["update_strategy"] = {"kind": "official-installer"}
            install_command = [
                "npx", "--yes", "--package", "oh-my-openagent@{version_core}",
                "omo", "install", "--platform=codex", "--no-tui",
            ]
            data["tools"][0]["verification"]["install_command"] = install_command
            registry_path.write_text(json.dumps(data), encoding="utf-8")
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            (origin / "README.md").write_text("approved installer source\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(origin), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(origin), "commit", "-qm", "approved installer source"], check=True)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()

            with patch(
                "toolbox_core._run_argv",
                side_effect=["1.0.0", "installed", approved],
            ) as run:
                result = tb.update_tools(
                    registry,
                    self.version_lock(origin, approved, "v1.0.0"),
                    context,
                    ["demo"],
                )

            self.assertEqual(run.call_args_list[0].args[0], [
                "npm", "view", "oh-my-openagent@1.0.0", "version"
            ])
            self.assertEqual(run.call_args_list[1].args[0], install_command)
            self.assertEqual(result["actions"][0]["approved_revision"], approved)
            actual = subprocess.run(
                ["git", "-C", str(context.home / "vendor/demo"), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            self.assertEqual(actual, approved)

    def test_official_installer_formats_approved_version_in_post_install_checks(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            data = json.loads(registry_path.read_text(encoding="utf-8"))
            data["tools"][0]["update_strategy"] = {"kind": "official-installer"}
            data["tools"][0]["verification"] = {
                "install_command": [
                    "npx", "--yes", "--package", "oh-my-openagent@{version_core}",
                    "omo", "install", "--platform=codex", "--no-tui",
                ],
                "version_command": ["verify-version", "{version}"],
                "smoke_command": ["verify-core", "{version_core}"],
            }
            registry_path.write_text(json.dumps(data), encoding="utf-8")
            registry = tb.load_registry(registry_path)
            context = self.context(root, registry_path)
            tb.reconcile(registry, context, apply=True)
            (origin / "README.md").write_text(
                "approved installer source\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(origin), "add", "README.md"], check=True)
            subprocess.run(
                ["git", "-C", str(origin), "commit", "-qm", "approved installer source"],
                check=True,
            )
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            original_run = subprocess.run
            commands = []

            def run_with_fake_verifiers(command, *args, **kwargs):
                commands.append(command)
                if command[:2] == ["npm", "view"]:
                    return subprocess.CompletedProcess(command, 0, "1.0.0\n")
                if command and command[0] == "npx":
                    return subprocess.CompletedProcess(command, 0, "installed\n")
                if command and command[0] == "verify-version":
                    return subprocess.CompletedProcess(command, 0, "v1.0.0\n")
                if command and command[0] == "verify-core":
                    return subprocess.CompletedProcess(command, 0, "1.0.0\n")
                return original_run(command, *args, **kwargs)

            with patch("toolbox_core.subprocess.run", side_effect=run_with_fake_verifiers):
                result = tb.update_tools(
                    registry,
                    self.version_lock(origin, approved, "v1.0.0"),
                    context,
                    ["demo"],
                )

            self.assertIn(["verify-version", "v1.0.0"], commands)
            self.assertIn(["verify-core", "1.0.0"], commands)
            self.assertEqual(result["actions"][0]["version_output"], "v1.0.0")
            self.assertEqual(result["actions"][0]["smoke_output"], "1.0.0")

    def test_update_cli_loads_lock_and_prints_safe_json_result(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            approved = subprocess.run(
                ["git", "-C", str(origin), "rev-parse", "HEAD"],
                check=True, text=True, stdout=subprocess.PIPE,
            ).stdout.strip()
            registry_path = self.make_registry(root, origin)
            registry_data = json.loads(registry_path.read_text(encoding="utf-8"))
            registry_data["tools"][0]["verification"]["version_command"] = [
                "python3", "-c",
                "import os; print(os.environ['MY_SECRET_TOKEN'])",
            ]
            registry_path.write_text(json.dumps(registry_data), encoding="utf-8")
            lock_path = root / "approved.lock.json"
            lock_path.write_text(
                json.dumps(self.version_lock(origin, approved)), encoding="utf-8"
            )
            context = self.context(root, registry_path)
            tb.reconcile(tb.load_registry(registry_path), context, apply=True)

            output = StringIO()
            with patch.dict(os.environ, {
                "TOOLBOX_HOME": str(context.home),
                "TOOLBOX_DATA_HOME": str(context.data_home),
                "TOOLBOX_BIN_DIR": str(context.bin_dir),
                "MY_SECRET_TOKEN": "never-print-this-token",
            }, clear=False), redirect_stdout(output):
                result = tb.main([
                    "--registry", str(registry_path), "update", "demo",
                    "--lock", str(lock_path),
                ])

            self.assertEqual(result, 0)
            payload = json.loads(output.getvalue())
            action = payload["actions"][0]
            self.assertEqual(set(action), {
                "tool", "before_revision", "approved_revision", "action",
                "version_output", "smoke_output",
            })
            self.assertEqual(action["version_output"], "[redacted]")
            self.assertNotIn("never-print-this-token", output.getvalue())

    def test_active_snapshot_promotes_managed_parent_and_omits_paths(self):
        registry = {
            "schema_version": 1,
            "tools": [
                {
                    "name": "parent",
                    "source": {"managed_by": None},
                    "disposition": "keep",
                },
                {
                    "name": "child",
                    "source": {"managed_by": "parent"},
                    "disposition": "keep",
                },
            ],
        }
        report = {
            "tools": [
                {
                    "name": "parent",
                    "source": "/Users/test/vendor/parent",
                    "status": "ok",
                },
                {
                    "name": "child",
                    "source": "/Users/test/vendor/parent",
                    "status": "ok",
                },
            ],
            "links": [
                {
                    "tool": "child",
                    "kind": "binary",
                    "path": "/Users/test/bin/child",
                    "target": "/cache/child",
                    "status": "ok",
                }
            ],
        }

        snapshot = tb.build_active_snapshot(
            registry,
            report,
            dt.datetime(2026, 7, 12, tzinfo=dt.timezone.utc),
        )

        self.assertEqual(snapshot["active_tools"], ["parent"])
        self.assertEqual(len(snapshot["registry_digest"]), 64)
        self.assertNotIn("/Users/test", json.dumps(snapshot))

    def test_snapshot_digest_changes_with_registry(self):
        first = {"schema_version": 1, "tools": [{"name": "a"}]}
        second = {"schema_version": 1, "tools": [{"name": "b"}]}

        self.assertNotEqual(tb.registry_digest(first), tb.registry_digest(second))

    def test_snapshot_active_cli_writes_snapshot_after_clean_audit(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            output = root / "active-tools.lock.json"
            report = {
                "ok": True,
                "tools": [],
                "links": [
                    {
                        "tool": "demo",
                        "kind": "runtime",
                        "status": "ok",
                    }
                ],
                "issues": [],
            }

            with patch("toolbox_core.audit", return_value=report):
                result = tb.main(
                    [
                        "--registry",
                        str(registry_path),
                        "snapshot-active",
                        "--output",
                        str(output),
                    ]
                )

            self.assertEqual(result, 0)
            snapshot = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["active_tools"], ["demo"])
            self.assertEqual(snapshot["schema_version"], 1)
            self.assertTrue(output.read_text(encoding="utf-8").endswith("\n"))

    def test_snapshot_active_cli_does_not_write_after_failed_audit(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            origin = self.make_origin(root)
            registry_path = self.make_registry(root, origin)
            output = root / "active-tools.lock.json"
            report = {
                "ok": False,
                "tools": [],
                "links": [],
                "issues": [
                    {"check": "source", "path": "/private/path", "detail": "dirty"}
                ],
            }

            with patch("toolbox_core.audit", return_value=report):
                result = tb.main(
                    [
                        "--registry",
                        str(registry_path),
                        "snapshot-active",
                        "--output",
                        str(output),
                    ]
                )

            self.assertEqual(result, 1)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
