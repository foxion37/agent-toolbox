"""Safe, registry-driven management for external tool checkouts and links."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


ROOT = Path(__file__).resolve().parent
DEFAULT_REGISTRY = ROOT / "registry.json"
DEFAULT_VERSION_LOCK = ROOT / "versions.lock.json"
REVISION_PATTERN = re.compile(r"^[0-9a-fA-F]{40}$")


class ToolboxError(RuntimeError):
    """A user-facing, expected toolbox failure."""


def validate_tool_policy(tool: Mapping[str, Any]) -> None:
    if tool["source"].get("managed_by"):
        return
    for field in ("version_policy", "update_strategy", "verification"):
        if not isinstance(tool.get(field), dict):
            raise ToolboxError(f"{tool['name']}: missing {field}")
    if tool["version_policy"].get("kind") not in {
        "github-release",
        "github-tag",
        "git-head",
    }:
        raise ToolboxError(f"{tool['name']}: unsupported version_policy")
    if tool["update_strategy"].get("kind") not in {
        "source-linked",
        "official-installer",
    }:
        raise ToolboxError(f"{tool['name']}: unsupported update_strategy")
    for key in ("install_command", "version_command", "smoke_command"):
        command = tool["verification"].get(key)
        if command is not None and (
            not isinstance(command, list)
            or not all(isinstance(part, str) for part in command)
        ):
            raise ToolboxError(f"{tool['name']}: {key} must be an argv array")


@dataclass(frozen=True)
class Context:
    home: Path
    data_home: Path
    bin_dir: Path
    registry_path: Path

    @classmethod
    def from_env(cls, registry_path: Path | None = None) -> "Context":
        home = Path(os.environ.get("TOOLBOX_HOME", str(Path.home()))).expanduser()
        data_home = Path(
            os.environ.get("TOOLBOX_DATA_HOME", str(home / ".local/share/toolbox"))
        ).expanduser()
        bin_dir = Path(
            os.environ.get("TOOLBOX_BIN_DIR", str(home / ".local/bin"))
        ).expanduser()
        configured = os.environ.get("TOOLBOX_REGISTRY")
        return cls(
            home=home.absolute(),
            data_home=data_home.absolute(),
            bin_dir=bin_dir.absolute(),
            registry_path=Path(configured).expanduser().absolute()
            if configured
            else (registry_path or DEFAULT_REGISTRY).absolute(),
        )

    def variables(self, source: Path | None = None) -> dict[str, str]:
        values = {
            "home": str(self.home),
            "data_home": str(self.data_home),
            "bin_dir": str(self.bin_dir),
        }
        if source is not None:
            values["source"] = str(source)
        return values


def load_registry(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolboxError(f"cannot read registry {path}: {exc}") from exc
    if data.get("schema_version") != 1 or not isinstance(data.get("tools"), list):
        raise ToolboxError("registry must use schema_version 1 and contain tools")
    names: set[str] = set()
    required = {
        "name", "source", "runtime_links", "binaries", "manager", "adapter",
        "disposition", "selected_skills",
    }
    for tool in data["tools"]:
        missing = required - set(tool)
        if missing:
            raise ToolboxError(
                f"registry tool is missing fields: {', '.join(sorted(missing))}"
            )
        if tool["name"] in names:
            raise ToolboxError(f"duplicate tool name: {tool['name']}")
        names.add(tool["name"])
        source = tool["source"]
        if source.get("type") != "git" or not source.get("url"):
            raise ToolboxError(f"{tool['name']}: source must be a git URL")
        validate_tool_policy(tool)
    return data


def load_version_lock(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ToolboxError("cannot read version lock: file is unavailable") from exc
    except json.JSONDecodeError as exc:
        raise ToolboxError("cannot read version lock: invalid JSON") from exc
    if data.get("schema_version") != 2 or not isinstance(data.get("sources"), dict):
        raise ToolboxError("version lock must use schema_version 2 and contain sources")
    required = {"url", "version", "revision", "source_kind"}
    for name, approved in data["sources"].items():
        if not isinstance(name, str) or not isinstance(approved, dict):
            raise ToolboxError("version lock source names and entries must be objects")
        if set(approved) != required or not all(
            isinstance(approved[field], str) and approved[field]
            for field in required
        ):
            raise ToolboxError(f"version lock source {name} must contain string fields")
        if not REVISION_PATTERN.fullmatch(approved["revision"]):
            raise ToolboxError(
                f"version lock source {name} revision must be a 40-character SHA"
            )
        if approved["source_kind"] not in {
            "github-release", "github-tag", "git-head"
        }:
            raise ToolboxError(f"version lock source {name} has unsupported source_kind")
    return data


def expand(template: str, context: Context, source: Path | None = None) -> Path:
    try:
        rendered = template.format_map(context.variables(source))
    except KeyError as exc:
        raise ToolboxError(f"unknown path variable {exc} in {template}") from exc
    return Path(rendered).expanduser().absolute()


def source_path(tool: Mapping[str, Any], context: Context) -> Path:
    checkout = tool["source"].get(
        "checkout", "{data_home}/sources/" + str(tool["name"])
    )
    return expand(checkout, context)


def _normalize_path(path: Path) -> Path:
    return Path(os.path.normpath(str(path)))


def link_specs(
    registry: Mapping[str, Any], context: Context
) -> Iterable[tuple[str, str, Path, Path]]:
    for tool in registry["tools"]:
        if not _active(tool):
            continue
        source = source_path(tool, context)
        skill_root = expand(tool.get("skill_root", "{source}/skills"), context, source)
        ssot_root = expand(
            registry.get("skill_ssot_root", "{home}/developer/skills/vendor-packages"),
            context,
            source,
        ) / str(tool["name"])
        for skill in tool.get("selected_skills", []):
            if isinstance(skill, str):
                name, relative = skill, skill
            else:
                name, relative = str(skill["name"]), str(skill["path"])
            target = skill_root / relative
            canonical = ssot_root / name
            yield str(tool["name"]), "ssot", canonical, target
            for root_template in tool.get("runtime_roots", []):
                root = expand(root_template, context, source)
                yield str(tool["name"]), "runtime", root / name, canonical
        for kind, field in (("runtime", "runtime_links"), ("binary", "binaries")):
            for item in tool[field]:
                yield (
                    str(tool["name"]), kind,
                    expand(item["path"], context, source),
                    _normalize_path(expand(item["target"], context, source)),
                )


def _noncanonical_runtime_links(
    registry: Mapping[str, Any], context: Context
) -> Iterable[tuple[str, Path, Path]]:
    for tool in registry["tools"]:
        if not _active(tool):
            continue
        source = source_path(tool, context)
        ssot_root = expand(
            registry.get("skill_ssot_root", "{home}/developer/skills/vendor-packages"),
            context,
            source,
        ) / str(tool["name"])
        canonical_targets = {
            _normalize_path(
                ssot_root / (skill if isinstance(skill, str) else str(skill["name"]))
            )
            for skill in tool["selected_skills"]
        }
        for item in tool["runtime_links"]:
            path = expand(item["path"], context, source)
            target = expand(item["target"], context, source)
            if _normalize_path(target) not in canonical_targets:
                yield str(tool["name"]), path, target


def lexists(path: Path) -> bool:
    return os.path.lexists(path)


def link_state(path: Path, target: Path) -> str:
    if not lexists(path):
        return "missing"
    if not path.is_symlink():
        return "occupied"
    raw = Path(os.readlink(path))
    actual = raw if raw.is_absolute() else path.parent / raw
    if not path.exists():
        return "broken"
    if actual.absolute() != target.absolute():
        return "mismatch"
    return "ok"


def git(
    *args: str, cwd: Path | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    command = ["git", *args]
    try:
        return subprocess.run(
            command, cwd=cwd, check=check, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise ToolboxError("git is not installed or not on PATH") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout).strip()
        raise ToolboxError(f"{' '.join(command)} failed: {detail}") from exc


def audit(registry: Mapping[str, Any], context: Context) -> dict[str, Any]:
    tools: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    seen_paths: dict[Path, str] = {}
    for tool in registry["tools"]:
        path = source_path(tool, context)
        if not path.exists():
            status = "missing"
        elif not (path / ".git").exists():
            status = "not-git"
        else:
            result = git("status", "--porcelain", cwd=path, check=False)
            if result.returncode != 0:
                status = "git-error"
            else:
                status = "dirty" if result.stdout.strip() else "ok"
        tools.append({"name": tool["name"], "source": str(path), "status": status})
        if status != "ok" and tool["disposition"] not in {"disabled", "legacy-disabled"}:
            issues.append({"check": "source", "path": str(path), "detail": status})

    for tool_name, kind, path, target in link_specs(registry, context):
        state = link_state(path, target)
        links.append({
            "tool": tool_name, "kind": kind, "path": str(path),
            "target": str(target), "status": state,
        })
        if state != "ok":
            issues.append({"check": "link", "path": str(path), "detail": state})
        if path in seen_paths:
            issues.append({
                "check": "duplicate-link", "path": str(path),
                "detail": f"also declared by {seen_paths[path]}",
            })
        else:
            seen_paths[path] = tool_name
    for tool_name, path, target in _noncanonical_runtime_links(registry, context):
        issues.append({
            "check": "runtime-link-ssot",
            "path": str(path),
            "detail": f"{tool_name} target is not a declared SSOT skill: {target}",
        })
    for pattern in ("omo*", "ulw*"):
        for path in context.bin_dir.glob(pattern):
            if path.is_symlink() and {"plugins", "cache"}.issubset(path.resolve().parts):
                issues.append({
                    "check": "cache-executable-link", "path": str(path),
                    "detail": str(path.resolve()),
                })
    return {"ok": not issues, "tools": tools, "links": links, "issues": issues}


def _tool_map(registry: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(tool["name"]): tool for tool in registry["tools"]}


def _active(tool: Mapping[str, Any]) -> bool:
    return tool["disposition"] not in {"disabled", "legacy-disabled", "remove"}


def registry_digest(registry: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        registry,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def active_tool_names(
    registry: Mapping[str, Any], report: Mapping[str, Any]
) -> list[str]:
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


def _clone_or_update(tool: Mapping[str, Any], context: Context) -> str:
    destination = source_path(tool, context)
    url = str(tool["source"]["url"])
    if destination.exists():
        if not (destination / ".git").exists():
            raise ToolboxError(f"refusing to replace non-git path: {destination}")
        status = git("status", "--porcelain", cwd=destination).stdout.strip()
        if status:
            raise ToolboxError(f"refusing to update dirty checkout: {destination}")
        current = git("remote", "get-url", "origin", cwd=destination).stdout.strip()
        if current != url:
            raise ToolboxError(
                f"origin mismatch for {tool['name']}: {current} != {url}"
            )
        before = git("rev-parse", "HEAD", cwd=destination).stdout.strip()
        git("pull", "--ff-only", cwd=destination)
        after = git("rev-parse", "HEAD", cwd=destination).stdout.strip()
        return "updated" if before != after else "unchanged"

    destination.parent.mkdir(parents=True, exist_ok=True)
    staging_root = destination.parent / ".toolbox-staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    staged = staging_root / f"{tool['name']}-{uuid.uuid4().hex}"
    try:
        git("clone", "--depth", "1", url, str(staged))
        os.replace(staged, destination)
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    return "cloned"


def _replace_link(path: Path, target: Path, context: Context) -> str:
    if not target.exists():
        raise ToolboxError(f"link target does not exist: {target}")
    path.parent.mkdir(parents=True, exist_ok=True)
    state = link_state(path, target)
    if state == "ok":
        return "unchanged"
    temp = path.parent / f".{path.name}.toolbox-{uuid.uuid4().hex}"
    backup: Path | None = None
    try:
        temp.symlink_to(target, target_is_directory=target.is_dir())
        if lexists(path) and not path.is_symlink():
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            backup = context.data_home / "backups" / stamp / path.relative_to(path.anchor)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(backup))
        os.replace(temp, path)
    except Exception:
        if lexists(temp):
            temp.unlink()
        if backup is not None and not lexists(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(backup), str(path))
        raise
    return "linked"


def _validate_unique_link_paths(
    registry: Mapping[str, Any], context: Context
) -> None:
    seen: dict[Path, str] = {}
    for tool_name, _kind, path, _target in link_specs(registry, context):
        previous = seen.get(path)
        if previous is not None:
            raise ToolboxError(
                f"duplicate link path {path}: declared by {previous} and {tool_name}"
            )
        seen[path] = tool_name


def _validate_runtime_link_targets(
    registry: Mapping[str, Any], context: Context
) -> None:
    violations = list(_noncanonical_runtime_links(registry, context))
    if not violations:
        return
    tool_name, path, target = violations[0]
    raise ToolboxError(
        f"{tool_name}: runtime skill link must target a declared SSOT skill: "
        f"{path} -> {target}"
    )


def reconcile(
    registry: Mapping[str, Any], context: Context, *, apply: bool
) -> dict[str, Any]:
    actions: list[dict[str, str]] = []
    _validate_unique_link_paths(registry, context)
    _validate_runtime_link_targets(registry, context)
    for tool in registry["tools"]:
        if not _active(tool) or tool["source"].get("managed_by"):
            continue
        destination = source_path(tool, context)
        if apply:
            result = _clone_or_update(tool, context)
        else:
            result = "update" if destination.exists() else "clone"
        actions.append({"tool": str(tool["name"]), "action": result})
    for tool_name, kind, path, target in link_specs(registry, context):
        state = link_state(path, target)
        if apply:
            result = _replace_link(path, target, context)
        else:
            result = "unchanged" if state == "ok" else "link"
        actions.append({
            "tool": tool_name, "action": result, "kind": kind,
            "path": str(path), "target": str(target),
        })
    return {"applied": apply, "actions": actions}


def _safe_output(value: object) -> str:
    text = str(value)
    for key, secret in os.environ.items():
        if (
            any(marker in key.upper() for marker in ("TOKEN", "SECRET", "PASSWORD"))
            and len(secret) >= 4
        ):
            text = text.replace(secret, "[redacted]")
    text = re.sub(
        r"(?i)(bearer\s+|gh[pousr]_|github_pat_)[A-Za-z0-9_.-]+",
        "[redacted-token]",
        text,
    )
    return text


def _run_argv(argv: Sequence[str], variables: Mapping[str, str]) -> str:
    try:
        command = [part.format_map(variables) for part in argv]
    except KeyError as exc:
        raise ToolboxError(f"unknown command variable: {exc}") from exc
    try:
        completed = subprocess.run(
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except FileNotFoundError as exc:
        raise ToolboxError(f"verification failed: command not found: {command[0]}") from exc
    output = _safe_output(completed.stdout.strip())
    if completed.returncode != 0:
        raise ToolboxError(f"verification failed: {command[0]}: {output}")
    return output


def _stage_revision(
    tool: Mapping[str, Any], revision: str, context: Context
) -> Path:
    destination = source_path(tool, context)
    staging_root = destination.parent / ".toolbox-staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    staged = staging_root / f"{tool['name']}-{uuid.uuid4().hex}"
    try:
        git("clone", "--no-checkout", str(tool["source"]["url"]), str(staged))
        git("fetch", "origin", revision, cwd=staged)
        git("checkout", "--detach", revision, cwd=staged)
        actual = git("rev-parse", "HEAD", cwd=staged).stdout.strip()
        if actual.lower() != revision.lower():
            raise ToolboxError(f"staged revision mismatch for {tool['name']}")
        return staged
    except Exception as exc:
        if staged.exists():
            shutil.rmtree(staged)
        if isinstance(exc, ToolboxError):
            raise ToolboxError(
                f"could not stage approved revision for {tool['name']}"
            ) from exc
        raise


def _check_update_checkout(
    tool: Mapping[str, Any], approved: Mapping[str, str], context: Context
) -> tuple[Path, str]:
    destination = source_path(tool, context)
    registry_url = str(tool["source"]["url"])
    if approved["url"] != registry_url:
        raise ToolboxError(f"lock URL mismatch for {tool['name']}")
    if not destination.exists() or not (destination / ".git").exists():
        raise ToolboxError(f"missing git checkout for {tool['name']}")
    status = git("status", "--porcelain", cwd=destination).stdout.strip()
    if status:
        raise ToolboxError(f"refusing to update dirty checkout for {tool['name']}")
    current_url = git("remote", "get-url", "origin", cwd=destination).stdout.strip()
    if current_url != registry_url:
        raise ToolboxError(f"origin URL mismatch for {tool['name']}")
    before = git("rev-parse", "HEAD", cwd=destination).stdout.strip()
    return destination, before


def _verification_outputs(
    registry: Mapping[str, Any],
    tool: Mapping[str, Any],
    context: Context,
    command_variables: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    report = audit(registry, context)
    if not report["ok"]:
        raise ToolboxError(f"post-update audit failed for {tool['name']}")
    variables = {
        **context.variables(source_path(tool, context)),
        **(command_variables or {}),
    }
    verification = tool["verification"]
    version_output = ""
    smoke_output = ""
    if verification.get("version_command"):
        version_output = _run_argv(verification["version_command"], variables)
    if verification.get("smoke_command"):
        smoke_output = _run_argv(verification["smoke_command"], variables)
    return version_output, smoke_output


def _swap_staged_checkout(
    registry: Mapping[str, Any],
    tool: Mapping[str, Any],
    destination: Path,
    staged: Path,
    context: Context,
    command_variables: Mapping[str, str] | None = None,
) -> tuple[str, str]:
    backup = staged.parent / f"{tool['name']}-backup-{uuid.uuid4().hex}"
    failed = staged.parent / f"{tool['name']}-failed-{uuid.uuid4().hex}"
    os.replace(destination, backup)
    try:
        os.replace(staged, destination)
        outputs = _verification_outputs(
            registry, tool, context, command_variables
        )
    except Exception:
        if destination.exists():
            os.replace(destination, failed)
        os.replace(backup, destination)
        if failed.exists():
            shutil.rmtree(failed)
        raise
    else:
        shutil.rmtree(backup)
        return outputs


def _apply_approved_revision(
    registry: Mapping[str, Any],
    tool: Mapping[str, Any],
    approved: Mapping[str, str],
    context: Context,
) -> dict[str, str]:
    destination, before = _check_update_checkout(tool, approved, context)
    revision = approved["revision"].lower()
    base = {
        "tool": str(tool["name"]),
        "before_revision": before,
        "approved_revision": revision,
    }
    approved_variables = {
        "version": approved["version"],
        "version_core": approved["version"].removeprefix("v"),
    }
    if before.lower() == revision:
        version_output, smoke_output = _verification_outputs(
            registry, tool, context, approved_variables
        )
        return {
            **base,
            "action": "unchanged",
            "version_output": version_output,
            "smoke_output": smoke_output,
        }

    staged = _stage_revision(tool, revision, context)
    try:
        if tool["update_strategy"]["kind"] == "official-installer":
            variables = {
                **context.variables(staged),
                **approved_variables,
            }
            available = _run_argv(
                [
                    "npm", "view",
                    f"oh-my-openagent@{approved_variables['version_core']}",
                    "version",
                ],
                variables,
            )
            if available != approved_variables["version_core"]:
                raise ToolboxError(
                    f"official installer preflight version mismatch for {tool['name']}"
                )
            install_command = tool["verification"].get("install_command")
            if (
                not install_command
                or "oh-my-openagent@{version_core}" not in install_command
            ):
                raise ToolboxError(
                    f"official installer is not exactly pinned for {tool['name']}"
                )
            _run_argv(install_command, variables)
        version_output, smoke_output = _swap_staged_checkout(
            registry, tool, destination, staged, context, approved_variables
        )
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    return {
        **base,
        "action": "updated",
        "version_output": version_output,
        "smoke_output": smoke_output,
    }


def update_tools(
    registry: Mapping[str, Any],
    lock: Mapping[str, Any],
    context: Context,
    names: Sequence[str] | None,
) -> dict[str, Any]:
    tools = _tool_map(registry)
    selected = list(tools) if names is None else list(names)
    unknown = sorted(set(selected) - set(tools))
    if unknown:
        raise ToolboxError(f"unknown tool(s): {', '.join(unknown)}")
    approved_sources = lock.get("sources")
    if lock.get("schema_version") != 2 or not isinstance(approved_sources, Mapping):
        raise ToolboxError("version lock must use schema_version 2 and contain sources")
    actions: list[dict[str, str]] = []
    for name in selected:
        tool = tools[name]
        if not _active(tool) or tool["source"].get("managed_by"):
            actions.append({
                "tool": name,
                "before_revision": "",
                "approved_revision": "",
                "action": "skipped",
                "version_output": "",
                "smoke_output": "",
            })
            continue
        approved = approved_sources.get(name)
        if not isinstance(approved, Mapping):
            raise ToolboxError(f"version lock has no approved source for {name}")
        actions.append(_apply_approved_revision(registry, tool, approved, context))
    return {"actions": actions}


def doctor(registry: Mapping[str, Any], context: Context) -> dict[str, Any]:
    report = audit(registry, context)
    checks: list[dict[str, Any]] = []
    for check in registry.get("doctor_checks", []):
        command = [str(part) for part in check["command"]]
        try:
            completed = subprocess.run(
                command, text=True, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, check=False,
            )
            checks.append({
                "name": str(check["name"]), "command": command,
                "status": "ok" if completed.returncode == 0 else "failed",
                "output": completed.stdout.strip(),
            })
        except FileNotFoundError:
            checks.append({
                "name": str(check["name"]), "command": command,
                "status": "failed", "output": "command not found",
            })
    ok = report["ok"] and all(item["status"] == "ok" for item in checks)
    return {"ok": ok, "audit": report, "checks": checks}


def _print(payload: Mapping[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if "ok" in payload:
        print("PASS" if payload["ok"] else "FAIL")
    for issue in payload.get("issues", []):
        print(f"{issue['check']}: {issue['path']} ({issue['detail']})")
    for action in payload.get("actions", []):
        print(f"{action['tool']}: {action['action']} {action.get('path', '')}".rstrip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="toolbox")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    sub = parser.add_subparsers(dest="command", required=True)
    audit_parser = sub.add_parser("audit")
    audit_parser.add_argument("--json", action="store_true")
    reconcile_parser = sub.add_parser("reconcile")
    reconcile_parser.add_argument("--profile", choices=["native-first"], required=True)
    reconcile_parser.add_argument("--apply", action="store_true")
    update_parser = sub.add_parser("update")
    update_parser.add_argument("--lock", type=Path, default=DEFAULT_VERSION_LOCK)
    update_group = update_parser.add_mutually_exclusive_group(required=True)
    update_group.add_argument("tool", nargs="?")
    update_group.add_argument("--all", action="store_true")
    snapshot_parser = sub.add_parser("snapshot-active")
    snapshot_parser.add_argument("--output", type=Path, required=True)
    sub.add_parser("doctor")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    context = Context.from_env(args.registry)
    try:
        registry = load_registry(context.registry_path)
        if args.command == "audit":
            payload = audit(registry, context)
            _print(payload, args.json)
            return 0 if payload["ok"] else 1
        if args.command == "reconcile":
            payload = reconcile(registry, context, apply=args.apply)
            _print(payload, False)
            return 0
        if args.command == "update":
            lock = load_version_lock(args.lock)
            payload = update_tools(
                registry, lock, context, None if args.all else [args.tool]
            )
            _print(payload, True)
            return 0
        if args.command == "snapshot-active":
            report = audit(registry, context)
            if not report["ok"]:
                return 1
            payload = build_active_snapshot(
                registry,
                report,
                dt.datetime.now(dt.timezone.utc),
            )
            args.output.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return 0
        payload = doctor(registry, context)
        _print(payload, True)
        return 0 if payload["ok"] else 1
    except ToolboxError as exc:
        print(f"toolbox: {exc}", file=sys.stderr)
        return 2
