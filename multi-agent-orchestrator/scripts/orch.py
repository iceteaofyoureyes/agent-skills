#!/usr/bin/env python3
"""Mechanical dispatch and verification helper for Orca orchestration.

The Lead calls this script; it never calls a model. All Orca invocations add
``--environment local --json`` and the binary is ``ORCH_ORCA_BIN``, else
``ORCA_CLI_COMMAND``, else ``orca``. Configuration comes from
``.agents/orchestrator.json``; ``{python}`` in a check command becomes the
interpreter running this script. Run it with ``python3`` (Linux, macOS,
Docker) or ``py -3`` (Windows).

Quick reference (one example per subcommand, run from the project root;
``--config PATH`` and ``--repo DIR`` are global and go before the subcommand)::

    python3 scripts/orch.py config
    python3 scripts/orch.py dispatch --role worker --spec-file .orch/task1.md
    python3 scripts/orch.py changed --dispatch <dispatch-id>
    python3 scripts/orch.py package --dispatch <dispatch-id> --out review.diff
    python3 scripts/orch.py skills --role worker --require systematic-debugging
    python3 scripts/orch.py verify --dispatch <dispatch-id> --allowed-from <spec.md> --skills-from <spec.md> --check unit

``changed`` and ``package`` also accept a commit range via ``--base`` and
``--head`` instead of ``--dispatch``. ``skills`` reads Magpie (``ORCH_MAGPIE_BIN``
or ``magpie``) for what the role's agent has; ``verify --skills-from`` reads the
worker transcript through ``orca orchestration worker-read``.
"""

import argparse
import datetime
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


DEFAULT_CONFIG = os.path.join(".agents", "orchestrator.json")
DEFAULT_WORKSPACE = ".orch"
DEFAULT_TIMEOUT = 1800
ENV_FILE_RE = re.compile(r"(^|/)\.env($|\.)|\.env$")

EXIT_CONFIG = 2
EXIT_MISMATCH = 3


class ConfigError(Exception):
    """Invalid or missing configuration."""


class OrchError(Exception):
    """Runtime failure (git, Orca, filesystem)."""


# ---------------------------------------------------------------------------
# Small utilities


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(
        timespec="seconds"
    )


def eprint(*args):
    print(*args, file=sys.stderr)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def safe_relpath(path):
    """Return a normalized repo-relative path, or raise for unsafe input."""
    if not path or "\0" in path:
        raise OrchError("unsafe empty path in git output")
    if os.path.isabs(path):
        raise OrchError("unsafe absolute path in git output: %s" % path)
    parts = path.split("/")
    if any(part == ".." for part in parts):
        raise OrchError("unsafe parent traversal in git output: %s" % path)
    return path


def safe_component(value, label):
    if (
        not isinstance(value, str)
        or not value
        or value in (".", "..")
        or "/" in value
        or "\\" in value
        or "\0" in value
        or any(ord(char) < 32 for char in value)
    ):
        raise OrchError("unsafe %s: %r" % (label, value))
    return value


def safe_filename(name):
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._")
    return cleaned or "check"


def is_env_like(path):
    return bool(ENV_FILE_RE.search(path.replace("\\", "/")))


def matches_forbidden(path, pattern):
    normalized = path.replace("\\", "/")
    if fnmatch.fnmatchcase(normalized, pattern):
        return True
    if "**" not in pattern:
        return fnmatch.fnmatchcase(os.path.basename(normalized), pattern)
    return False


def allowed_glob_regex(pattern):
    # Path-aware glob for the scope allowlist: "*" and "?" stay inside one
    # path segment, "**" spans directories ("dir/**" = everything under dir).
    # Forbidden paths keep the broader fnmatch matching above, which errs on
    # the side of flagging.
    out = []
    i = 0
    pattern = pattern.replace("\\", "/")
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(re.escape("["))
                i += 1
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end + 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches_allowed(path, pattern):
    return bool(allowed_glob_regex(pattern).match(path.replace("\\", "/")))


def is_sensitive(path, forbidden_patterns):
    normalized = path.replace("\\", "/")
    if is_env_like(normalized):
        return True
    return any(matches_forbidden(normalized, pattern) for pattern in forbidden_patterns)


def append_ledger(workspace, line):
    os.makedirs(workspace, exist_ok=True)
    with open(os.path.join(workspace, "ledger.md"), "a", encoding="utf-8") as handle:
        handle.write(line.rstrip("\n") + "\n")


def find_next_fields(value, found):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "next":
                found.append(item)
            else:
                find_next_fields(item, found)
    elif isinstance(value, list):
        for item in value:
            find_next_fields(item, found)
    return found


def find_key(value, wanted):
    """Find the first value for a key at any depth."""
    if isinstance(value, dict):
        if wanted in value:
            return value[wanted]
        for item in value.values():
            result = find_key(item, wanted)
            if result is not None:
                return result
    elif isinstance(value, list):
        for item in value:
            result = find_key(item, wanted)
            if result is not None:
                return result
    return None


def normalize_model(value):
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        parts = [str(part) for part in value if part is not None]
        return "/".join(parts) if parts else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return value
            if isinstance(parsed, list):
                parts = [str(part) for part in parsed if part is not None]
                return "/".join(parts) if parts else None
        return value
    return str(value)


# ---------------------------------------------------------------------------
# Configuration


def _require_mapping(value, label):
    if not isinstance(value, dict):
        raise ConfigError("%s must be an object" % label)
    return value


def _optional_string(value, label):
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ConfigError("%s must be a non-empty string or null" % label)
    return value


def load_config(path=None, start=None):
    if path:
        config_path = os.path.abspath(path)
        if not os.path.isfile(config_path):
            raise ConfigError("config not found: %s" % config_path)
    else:
        current = os.path.abspath(start or os.getcwd())
        config_path = None
        while True:
            candidate = os.path.join(current, DEFAULT_CONFIG)
            if os.path.isfile(candidate):
                config_path = candidate
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        if config_path is None:
            raise ConfigError(
                "no %s found in this directory or any parent" % DEFAULT_CONFIG
            )
    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except OSError as exc:
        raise ConfigError("cannot read config %s: %s" % (config_path, exc))
    except ValueError as exc:
        raise ConfigError("invalid JSON in %s: %s" % (config_path, exc))

    data = _require_mapping(raw, "config")
    version = data.get("version", 1)
    if version != 1:
        raise ConfigError("unsupported config version: %r" % (version,))

    provider_policy = _require_mapping(
        data.get("provider_policy", {}), "provider_policy"
    )
    for provider, policy in provider_policy.items():
        if not isinstance(provider, str) or not isinstance(policy, str):
            raise ConfigError("provider_policy entries must be strings")

    raw_roles = _require_mapping(data.get("roles"), "roles")
    if not raw_roles:
        raise ConfigError("roles must not be empty")
    roles = {}
    for name, role in raw_roles.items():
        if not isinstance(name, str) or not name:
            raise ConfigError("role names must be non-empty strings")
        role = _require_mapping(role, "roles.%s" % name)
        agent = role.get("agent")
        if not isinstance(agent, str) or not agent:
            raise ConfigError("roles.%s.agent must be a non-empty string" % name)
        model = _optional_string(role.get("model"), "roles.%s.model" % name)
        effort = _optional_string(role.get("effort"), "roles.%s.effort" % name)
        if effort and not model:
            raise ConfigError(
                "roles.%s: effort without model is invalid "
                "(Orca rejects --effort without --model)" % name
            )
        roles[name] = {"agent": agent, "model": model, "effort": effort}

    isolation = data.get("isolation", "in-place")
    if isolation not in ("in-place", "worktree"):
        raise ConfigError("isolation must be 'in-place' or 'worktree'")

    workspace_dir = data.get("workspace_dir", DEFAULT_WORKSPACE)
    if not isinstance(workspace_dir, str) or not workspace_dir:
        raise ConfigError("workspace_dir must be a non-empty string")
    normalized_ws = os.path.normpath(workspace_dir)
    if (
        os.path.isabs(workspace_dir)
        or normalized_ws in (".", "..")
        or normalized_ws.startswith(".." + os.sep)
    ):
        raise ConfigError("workspace_dir must be a relative path inside the repo")

    checks = _require_mapping(data.get("checks", {}), "checks")
    for name, command in checks.items():
        if not isinstance(name, str) or not name:
            raise ConfigError("check names must be non-empty strings")
        if not isinstance(command, str) or not command:
            raise ConfigError("checks.%s must be a non-empty string" % name)

    timeout = data.get("check_timeout_sec", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ConfigError("check_timeout_sec must be a positive number")

    forbidden = data.get("forbidden_paths", [])
    if not isinstance(forbidden, list) or not all(
        isinstance(item, str) and item for item in forbidden
    ):
        raise ConfigError("forbidden_paths must be a list of non-empty strings")

    return {
        "version": 1,
        "provider_policy": provider_policy,
        "roles": roles,
        "isolation": isolation,
        "workspace_dir": workspace_dir,
        "checks": checks,
        "check_timeout_sec": timeout,
        "forbidden_paths": forbidden,
        "_config_path": config_path,
    }


# ---------------------------------------------------------------------------
# Git and workspace helpers


def run_git(repo, args, timeout=None):
    try:
        return subprocess.run(
            ["git", "-C", repo] + list(args),
            capture_output=True,
            timeout=timeout,
        )
    except OSError as exc:
        raise OrchError("cannot run git: %s" % exc)


def git_text(repo, args):
    proc = run_git(repo, args)
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip()
        raise OrchError("git %s failed: %s" % (" ".join(args), message))
    return proc.stdout.decode("utf-8", "replace")


def repo_root(repo):
    root = os.path.abspath(repo or os.getcwd())
    if not os.path.isdir(root):
        raise OrchError("repo directory does not exist: %s" % root)
    proc = run_git(root, ["rev-parse", "--show-toplevel"])
    if proc.returncode == 0:
        found = proc.stdout.decode("utf-8", "replace").strip()
        if found:
            return os.path.abspath(found)
    return root


def ensure_workspace(root, workspace_dir):
    workspace = os.path.join(root, workspace_dir)
    os.makedirs(workspace, exist_ok=True)
    gitignore = os.path.join(workspace, ".gitignore")
    if not os.path.exists(gitignore):
        with open(gitignore, "w", encoding="utf-8") as handle:
            handle.write("*\n")
    else:
        with open(gitignore, "r", encoding="utf-8") as handle:
            lines = [line.strip() for line in handle]
        if "*" not in lines:
            with open(gitignore, "a", encoding="utf-8") as handle:
                handle.write("*\n")
    return workspace


def git_head(repo):
    proc = run_git(repo, ["rev-parse", "--verify", "HEAD"])
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", "replace").strip() or None


def git_diff_names(repo, base, head):
    proc = run_git(repo, ["diff", "--name-only", "-z", "%s..%s" % (base, head)])
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip()
        raise OrchError("git diff %s..%s failed: %s" % (base, head, message))
    paths = []
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        path = raw.decode("utf-8", "surrogateescape")
        if path:
            paths.append(path)
    return sorted(set(paths))


def parse_porcelain(data):
    """Return all paths mentioned by ``git status --porcelain=v1 -z``."""
    records = data.split(b"\0")
    paths = []
    index = 0
    while index < len(records):
        record = records[index]
        index += 1
        if not record:
            continue
        if len(record) < 4:
            continue
        status = record[:2].decode("utf-8", "replace")
        path = record[3:].decode("utf-8", "surrogateescape")
        if status[0] in ("R", "C") or status[1] in ("R", "C"):
            if index < len(records) and records[index]:
                original = records[index].decode("utf-8", "surrogateescape")
                index += 1
                paths.append(original)
        paths.append(path)
    return paths


def dirty_paths(repo):
    proc = run_git(
        repo, ["status", "--porcelain=v1", "-z", "--untracked-files=all"]
    )
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip()
        raise OrchError("git status failed: %s" % message)
    seen = set()
    result = []
    for path in parse_porcelain(proc.stdout):
        path = safe_relpath(path)
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def tree_paths(repo, ref):
    if not ref:
        return set()
    proc = run_git(repo, ["ls-tree", "-r", "--name-only", "-z", ref])
    if proc.returncode != 0:
        return set()
    return {
        raw.decode("utf-8", "surrogateescape")
        for raw in proc.stdout.split(b"\0")
        if raw
    }


def blob_at(repo, ref, path):
    if not ref:
        return None
    proc = run_git(repo, ["show", "%s:%s" % (ref, path)])
    if proc.returncode != 0:
        return None
    return proc.stdout


# ---------------------------------------------------------------------------
# Baseline snapshots


def snapshot_baseline(repo, workspace):
    """Copy every dirty path into a temporary baseline directory."""
    temp_dir = tempfile.mkdtemp(prefix=".baseline-", dir=workspace)
    manifest = {}
    for path in sorted(set(dirty_paths(repo))):
        safe_relpath(path)
        source = os.path.join(repo, *path.split("/"))
        if os.path.isfile(source) or os.path.islink(source):
            try:
                manifest[path] = sha256_file(source)
            except OSError as exc:
                raise OrchError("cannot read %s for baseline: %s" % (path, exc))
            destination = os.path.join(temp_dir, "files", *path.split("/"))
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            shutil.copyfile(source, destination)
        else:
            manifest[path] = None
    with open(os.path.join(temp_dir, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, sort_keys=True)
        handle.write("\n")
    meta = {"head": git_head(repo), "created": now_iso()}
    with open(os.path.join(temp_dir, "meta.json"), "w", encoding="utf-8") as handle:
        json.dump(meta, handle, indent=2, sort_keys=True)
        handle.write("\n")
    return temp_dir


def place_baseline(temp_dir, final_dir):
    if os.path.exists(final_dir):
        raise OrchError("baseline destination already exists: %s" % final_dir)
    os.makedirs(os.path.dirname(final_dir), exist_ok=True)
    shutil.move(temp_dir, final_dir)


def load_manifest(baseline_dir):
    path = os.path.join(baseline_dir, "manifest.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise OrchError("cannot read baseline manifest: %s" % exc)
    if not isinstance(data, dict):
        raise OrchError("invalid baseline manifest: %s" % path)
    return data


def load_baseline_meta(baseline_dir):
    path = os.path.join(baseline_dir, "meta.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_dispatch(workspace, dispatch_id):
    safe_component(dispatch_id, "dispatch id")
    path = os.path.join(workspace, dispatch_id, "dispatch.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise OrchError("cannot read dispatch record %s: %s" % (path, exc))
    if not isinstance(data, dict):
        raise OrchError("invalid dispatch record: %s" % path)
    return data


def baseline_state(repo, baseline_dir, manifest, head_ref, path, head_paths):
    if path in manifest:
        return manifest[path]
    if path in head_paths:
        blob = blob_at(repo, head_ref, path)
        return sha256_bytes(blob) if blob is not None else None
    return None


def current_state(repo, path):
    full = os.path.join(repo, *safe_relpath(path).split("/"))
    if os.path.isfile(full) or os.path.islink(full):
        try:
            return sha256_file(full)
        except OSError as exc:
            raise OrchError("cannot read %s: %s" % (path, exc))
    return None


def changed_in_place(repo, workspace, dispatch_id):
    dispatch_dir = os.path.join(workspace, dispatch_id)
    baseline_dir = os.path.join(dispatch_dir, "baseline")
    manifest = load_manifest(baseline_dir)
    meta = load_baseline_meta(baseline_dir)
    head_ref = meta.get("head") or git_head(repo)
    head_paths = tree_paths(repo, head_ref)

    candidates = set(manifest)
    for path in dirty_paths(repo):
        candidates.add(safe_relpath(path))

    changed = []
    for path in sorted(candidates):
        before = baseline_state(
            repo, baseline_dir, manifest, head_ref, path, head_paths
        )
        after = current_state(repo, path)
        if before != after:
            changed.append(path)
    return changed


def changed_paths(repo, workspace, dispatch_id=None, base=None, head=None):
    if base or head:
        if not base:
            raise OrchError("--head requires --base")
        return git_diff_names(repo, base, head or "HEAD")
    if not dispatch_id:
        raise OrchError("provide --dispatch or --base/--head")
    dispatch = load_dispatch(workspace, dispatch_id)
    if dispatch.get("isolation") == "worktree":
        base = base or dispatch.get("base") or "HEAD"
        head = head or "HEAD"
        return git_diff_names(repo, base, head)
    return changed_in_place(repo, workspace, dispatch_id)


# ---------------------------------------------------------------------------
# Orca calls


def orca_bin():
    # ORCH_ORCA_BIN (tests/overrides) > ORCA_CLI_COMMAND (exported by Orca for the
    # session's own binary) > "orca". On Linux outside Orca terminals a bare
    # "orca" can be the GNOME screen reader, so prefer what Orca exported.
    return (
        os.environ.get("ORCH_ORCA_BIN")
        or os.environ.get("ORCA_CLI_COMMAND")
        or "orca"
    )


def orca_argv(args):
    binary = orca_bin()
    # A Python shim (e.g. tests/fake_orca.py) is not directly executable on
    # Windows; run it with the current interpreter on every platform.
    if binary.lower().endswith(".py"):
        return [sys.executable, binary] + list(args)
    return [binary] + list(args)


def run_orca(args):
    argv = orca_argv(args)
    try:
        return subprocess.run(argv, capture_output=True)
    except OSError as exc:
        raise OrchError("cannot run %s: %s" % (argv[0], exc))


def parse_json_output(proc, label):
    text = proc.stdout.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        eprint("%s returned non-JSON output:" % label)
        if text:
            sys.stdout.write(text)
            if not text.endswith("\n"):
                sys.stdout.write("\n")
        stderr = proc.stderr.decode("utf-8", "replace")
        if stderr:
            sys.stderr.write(stderr)
            if not stderr.endswith("\n"):
                sys.stderr.write("\n")
        raise OrchError("%s returned non-JSON output" % label)


def worker_show(dispatch_id):
    proc = run_orca(
        [
            "orchestration",
            "worker-show",
            "--environment",
            "local",
            "--dispatch",
            dispatch_id,
            "--json",
            "--full",
        ]
    )
    if proc.returncode != 0:
        print_orca_failure(proc)
        raise OrchError("worker-show failed for dispatch %s" % dispatch_id)
    return parse_json_output(proc, "worker-show")


def effective_from_show(show):
    node = show
    for key in ("result", "worker", "startOptions", "launch", "effective"):
        if not isinstance(node, dict) or key not in node:
            return {"agent": None, "model": None, "effort": None}
        node = node[key]
    if not isinstance(node, dict):
        return {"agent": None, "model": None, "effort": None}
    return {
        "agent": node.get("agent"),
        "model": normalize_model(node.get("model")),
        "effort": node.get("effort"),
    }


def compare_effective(expected, effective):
    problems = []
    if effective.get("agent") != expected.get("agent"):
        problems.append(
            (
                "AGENT_MISMATCH",
                "expected=%s effective=%s"
                % (expected.get("agent"), effective.get("agent")),
            )
        )
    if expected.get("model") is not None and effective.get("model") != expected.get(
        "model"
    ):
        problems.append(
            (
                "MODEL_MISMATCH",
                "expected=%s effective=%s"
                % (expected.get("model"), effective.get("model")),
            )
        )
    if expected.get("effort") is not None and effective.get("effort") != expected.get(
        "effort"
    ):
        problems.append(
            (
                "EFFORT_MISMATCH",
                "expected=%s effective=%s"
                % (expected.get("effort"), effective.get("effort")),
            )
        )
    return problems


def print_orca_failure(proc):
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    if stdout:
        sys.stdout.write(stdout)
        if not stdout.endswith("\n"):
            sys.stdout.write("\n")
    if stderr:
        sys.stderr.write(stderr)
        if not stderr.endswith("\n"):
            sys.stderr.write("\n")


# ---------------------------------------------------------------------------
# Skills: contract in the spec, availability from Magpie, evidence from Orca

SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9:_.-]*$")
SKILL_LEVELS = (("required", "REQUIRED"), ("on demand", "ON_DEMAND"), ("on-demand", "ON_DEMAND"))


def parse_skill_contract(path):
    """Return {"required": [...], "on_demand": [...]} or None without a section.

    Section: a heading containing "Skill contract". Bullets starting with
    "Required:" / "On demand:" name skills in backticks; "Required: none" is
    the explicit NONE level. Other bullets (dependencies, execution notes,
    escalation) are for the agent and are not parsed. Fails closed on a
    Required/On-demand bullet that names nothing and is not "none".
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError as exc:
        raise OrchError("cannot read spec file %s: %s" % (path, exc))
    level = None
    contract = None
    problems = []
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            depth = len(stripped) - len(stripped.lstrip("#"))
            if level is None:
                if "skill contract" in stripped.lower():
                    level = depth
                    contract = {"required": [], "on_demand": [], "_required_seen": False}
                continue
            if depth <= level:
                break
            continue
        if contract is None or not stripped.startswith(("-", "*", "+")):
            continue
        body = stripped[1:].strip()
        lowered = body.lower()
        for prefix, kind in SKILL_LEVELS:
            if lowered.startswith(prefix):
                break
        else:
            continue
        names = [m.strip() for m in re.findall(r"`([^`]*)`", body)]
        rest = body[len(prefix):].lstrip(" :").lower()
        key = "required" if kind == "REQUIRED" else "on_demand"
        if kind == "REQUIRED":
            contract["_required_seen"] = True
        if not names:
            if rest.startswith("none"):
                continue
            problems.append("line %d: %s" % (number, stripped))
            continue
        bad = [n for n in names if not SKILL_NAME_RE.match(n)]
        if bad:
            problems.append("line %d: invalid skill name(s) %s" % (number, ", ".join(bad)))
            continue
        for name in names:
            if name not in contract[key]:
                contract[key].append(name)
    if contract is None:
        return None
    if problems:
        raise OrchError(
            "malformed Skill contract in %s (name skills in `backticks` or write "
            "'none'): %s" % (path, "; ".join(problems))
        )
    if not contract.pop("_required_seen"):
        raise OrchError(
            "Skill contract in %s has no 'Required:' line (use 'Required: none' "
            "for the NONE level)" % path
        )
    return contract


def magpie_argv(args):
    binary = os.environ.get("ORCH_MAGPIE_BIN") or "magpie"
    if binary.lower().endswith(".py"):
        return [sys.executable, binary] + list(args)
    return [binary] + list(args)


def run_magpie(args):
    argv = magpie_argv(args)
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OrchError("cannot run magpie (%s): %s" % (argv[0], exc))
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def agent_matches(agent, token):
    token = token.strip()
    return token == agent or token.startswith(agent + "#")


def magpie_inventory(root):
    """Skills Magpie gives each agent: {name: set(agents)} plus library dir.

    Global assignments come from `magpie library`; project skills from
    `magpie library project skills <root>` when the project is registered.
    Metadata only: no SKILL.md body is read here.
    """
    code, text = run_magpie(["library"])
    if code != 0:
        raise OrchError("`magpie library` failed (exit %d)" % code)
    skills = {}
    library_dir = None
    section = None
    for line in text.splitlines():
        if line and not line.startswith(" "):
            section = line.strip().lower()
            continue
        stripped = line.strip()
        if stripped.startswith("kept in "):
            library_dir = stripped[len("kept in "):].split(" \u00b7 ")[0].strip()
            continue
        if section != "skills" or " \u2192 " not in stripped:
            continue
        name, agents = stripped.split(" \u2192 ", 1)
        name = name.strip()
        if not SKILL_NAME_RE.match(name):
            continue
        targets = set()
        if agents.strip() != "no agent":
            targets = {a.strip() for a in agents.split(",") if a.strip()}
        skills[name] = {"agents": targets, "source": "library"}
    if section is None or not skills:
        raise OrchError("`magpie library` printed no Skills section")
    code, text = run_magpie(["library", "project", "skills", root])
    if code == 0:
        for line in text.splitlines():
            stripped = line.strip()
            if " \u2192 " not in stripped:
                continue
            name, rest = stripped.split(" \u2192 ", 1)
            match = re.match(r"^(.+?)\s+(\S*[\\/]\S*)$", rest.strip())
            agents = match.group(1) if match else rest
            entry = skills.setdefault(name.strip(), {"agents": set(), "source": "library"})
            entry.setdefault("project_agents", set()).update(
                a.strip() for a in agents.split(",") if a.strip()
            )
    return skills, library_dir


def skill_status(skills, agent, name):
    entry = skills.get(name)
    if entry is None:
        return "NOT_IN_LIBRARY"
    if any(agent_matches(agent, t) for t in entry["agents"]):
        return "AVAILABLE"
    if any(agent_matches(agent, t) for t in entry.get("project_agents", ())):
        return "AVAILABLE_PROJECT"
    return "NOT_ASSIGNED"


def skill_description(library_dir, name, width=90):
    # Frontmatter description only; never the skill body.
    if not library_dir:
        return ""
    path = os.path.join(library_dir, "skills", name, "SKILL.md")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return ""
    match = re.search(r"^description:\s*(?:>-?\s*\n)?\s*\"?(.+?)\"?\s*$", head, re.M)
    text = match.group(1).strip() if match else ""
    return text if len(text) <= width else text[: width - 3] + "..."


def check_contract_availability(contract, skills, agent):
    rows = []
    missing = []
    for key, level in (("required", "REQUIRED"), ("on_demand", "ON_DEMAND")):
        for name in contract[key]:
            status = skill_status(skills, agent, name)
            rows.append((name, level, status))
            if not status.startswith("AVAILABLE"):
                missing.append("%s (%s, %s)" % (name, level, status))
    return rows, missing


def worker_transcript(dispatch_id, max_pages=20):
    messages = []
    cursor = None
    limited = False
    for _ in range(max_pages):
        args = [
            "orchestration", "worker-read", "--environment", "local",
            "--dispatch", dispatch_id, "--json", "--limit", "500",
        ]
        if cursor:
            args += ["--cursor", cursor]
        proc = run_orca(args)
        if proc.returncode != 0:
            raise OrchError("worker-read failed for dispatch %s" % dispatch_id)
        payload = parse_json_output(proc, "worker-read")
        result = payload.get("result", payload) if isinstance(payload, dict) else {}
        transcript = result.get("transcript") or {}
        messages.extend(transcript.get("messages") or [])
        cursor = transcript.get("nextCursor")
        limited = bool(transcript.get("limited"))
        if not cursor:
            break
    else:
        limited = True
    return messages, limited


# What counts as loading a skill: a successful `skill` tool call naming it,
# a successful read-tool call on <name>/SKILL.md, or a successful shell call
# that prints that file. A path inside written content, a failed call, a
# write/edit, `ls`, `grep` or `echo` of the path never counts.
SKILL_TOOLS = ("skill",)
READ_TOOLS = ("read", "read_file", "readfile", "view", "view_file", "open_file", "file_read")
SHELL_TOOLS = (
    "shell", "bash", "sh", "zsh", "pwsh", "powershell", "cmd", "exec_command",
    "local_shell", "run_shell_command", "terminal", "shell_command",
)
READ_VERBS = re.compile(
    r"(?:^|[\s;&|(`'\"])(?:cat|type|get-content|gc|sed|head|less|more|bat|nl)(?:\s|$)"
)


def _norm(value):
    if not isinstance(value, str):
        value = json.dumps(value)
    return value.replace("\\\\", "/").replace("\\", "/").lower()


def skill_load_hits(tool, inputs, names):
    """Names this one tool call would load, if the call succeeded."""
    tool = str(tool or "").lower()
    tool = tool.split("__")[-1]
    if isinstance(inputs, str):
        try:
            inputs = json.loads(inputs)
        except ValueError:
            inputs = {"command": inputs}
    if not isinstance(inputs, dict):
        return set()
    hits = set()
    for name in names:
        short = name.lower().split(":")[-1]
        target = "/%s/skill.md" % short
        if tool in SKILL_TOOLS:
            values = [_norm(inputs.get(k)).strip('"') for k in ("name", "id", "skill") if k in inputs]
            if any(v in (name.lower(), short) or v.endswith(":" + short) for v in values):
                hits.add(name)
        elif tool in READ_TOOLS:
            values = [_norm(inputs.get(k)) for k in ("file_path", "filepath", "filePath", "path") if k in inputs]
            if any(v.rstrip('"').endswith(target) for v in values):
                hits.add(name)
        elif tool in SHELL_TOOLS:
            for key in ("command", "cmd", "args", "argv"):
                if key not in inputs:
                    continue
                command = _norm(inputs[key])
                if target in command and READ_VERBS.search(command):
                    hits.add(name)
    return hits


def skill_loads(messages, names):
    """Runtime evidence in Orca's transcript for this dispatch. A call counts
    only when Orca marks it completed or its result is not an error."""
    results = {}
    for message in messages:
        for block in message.get("blocks") or []:
            if isinstance(block, dict) and block.get("type") == "tool-result":
                results[block.get("callId")] = not block.get("isError")
    found = {}
    for message in messages:
        for block in message.get("blocks") or []:
            if not isinstance(block, dict) or block.get("type") != "tool-call":
                continue
            hits = skill_load_hits(block.get("name"), block.get("input"), names)
            if not hits:
                continue
            ok = results.get(block.get("callId"))
            if ok is None:
                ok = str(block.get("state") or "").lower() == "completed"
            elif str(block.get("state") or "").lower() in ("error", "failed"):
                ok = False
            if not ok:
                continue
            for name in hits:
                found.setdefault(name, "%s call" % (block.get("name") or "tool"))
    return found


# Harnesses whose own session logs verify-models.py can read.
LOG_HARNESSES = ("opencode", "codex", "claude")


def harness_log_loads(root, since, names, agent, marker):
    """Evidence from the dispatched harness's own log, bound to the one session
    whose prompt carries this dispatch's Orca task id. Returns (found, why)."""
    if agent not in LOG_HARNESSES:
        return {}, "no readable session log for %s" % agent
    if not marker:
        return {}, "dispatch has no Orca task id to bind a session log"
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "verify-models.py")
    try:
        proc = subprocess.run(
            [sys.executable, script, "--dir", root, "--since", str(since),
             "--skills", ",".join(names), "--tool", agent, "--marker", marker, "--json"],
            capture_output=True, timeout=300,
        )
        sessions = json.loads(proc.stdout.decode("utf-8", "replace") or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {}, "harness log unreadable: %s" % exc
    if not sessions:
        return {}, "no %s session log carries task %s" % (agent, marker)
    if len(sessions) > 1:
        return {}, "%d %s session logs carry task %s; ambiguous" % (len(sessions), agent, marker)
    found = {}
    for name, count in (sessions[0].get("skills") or {}).items():
        if count:
            found[name] = "%s log %s" % (agent, sessions[0].get("session"))
    return found, ""


def recorded_contract(dispatch):
    """The Skill contract bound at dispatch time, or a legacy fallback."""
    if "skillContract" in dispatch:
        return dispatch["skillContract"], "bound at dispatch"
    spec = dispatch.get("spec")
    if spec and os.path.isfile(spec):
        return parse_skill_contract(spec), "legacy record: read from spec at verify time"
    return None, "no spec recorded"


def cmd_skills(args, config):
    root = repo_root(args.repo)
    agent = resolve_role(config, args.role, None, None)["agent"]
    skills, library_dir = magpie_inventory(root)
    contract = None
    if args.spec_file:
        contract = parse_skill_contract(args.spec_file)
        if contract is None:
            raise OrchError("no 'Skill contract' section in %s" % args.spec_file)
    names = {"required": [], "on_demand": []}
    if contract:
        names = contract
    for group in args.require or []:
        names["required"].extend(n for n in group if n not in names["required"])
    for group in args.on_demand or []:
        names["on_demand"].extend(n for n in group if n not in names["on_demand"])
    if not names["required"] and not names["on_demand"]:
        # Catalog for this agent: one line per skill, metadata only.
        available = sorted(
            n for n in skills if skill_status(skills, agent, n).startswith("AVAILABLE")
        )
        for name in available:
            print("%s | %s" % (name, skill_description(library_dir, name)))
        print("agent=%s available=%d (Magpie assignment; runtime discovery is "
              "verified per harness)" % (agent, len(available)))
        return 0
    rows, missing = check_contract_availability(names, skills, agent)
    print_table(
        [(n, "%s %s" % (lvl, st), skill_description(library_dir, n)) for n, lvl, st in rows]
    )
    if missing:
        print("result=UNAVAILABLE agent=%s: %s" % (agent, "; ".join(missing)))
        return 1
    print("result=OK agent=%s" % agent)
    return 0


# ---------------------------------------------------------------------------
# Commands


def resolve_role(config, name, model_override, effort_override):
    roles = config["roles"]
    if name not in roles:
        raise ConfigError("unknown role: %s (configured: %s)" % (name, ", ".join(roles)))
    role = roles[name]
    model = model_override if model_override is not None else role["model"]
    effort = effort_override if effort_override is not None else role["effort"]
    if effort and not model:
        raise ConfigError(
            "role %s: effort without model is invalid "
            "(Orca rejects --effort without --model)" % name
        )
    return {"agent": role["agent"], "model": model, "effort": effort}


def cmd_config(args, config):
    name = getattr(args, "role", None)
    if name is not None:
        if not name.strip():
            raise ConfigError("unknown role: blank name")
        selected = resolve_role(config, name, None, None)
        print(json.dumps(selected, indent=2, sort_keys=True))
        return 0
    public = {key: value for key, value in config.items() if not key.startswith("_")}
    print(json.dumps(public, indent=2, sort_keys=True))
    return 0


def write_dispatch_json(dispatch_dir, record):
    path = os.path.join(dispatch_dir, "dispatch.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.write("\n")


def append_dispatch_ledger(workspace, dispatch_id, role, expected, check):
    append_ledger(
        workspace,
        "- %s dispatch %s role=%s agent=%s model=%s effort=%s check=%s"
        % (
            now_iso(),
            dispatch_id,
            role,
            expected["agent"],
            expected["model"] if expected["model"] is not None else "-",
            expected["effort"] if expected["effort"] is not None else "-",
            check,
        ),
    )


def cmd_dispatch(args, config):
    root = repo_root(args.repo)
    expected = resolve_role(config, args.role, args.model, args.effort)
    contract = None
    # A missing spec file is left to Orca's own worker-start validation.
    if args.spec_file and os.path.isfile(args.spec_file):
        contract = parse_skill_contract(args.spec_file)
    if contract and (contract["required"] or contract["on_demand"]):
        if args.no_skill_check:
            eprint("warning: skill availability not checked (--no-skill-check)")
        else:
            skills, _ = magpie_inventory(root)
            _, missing = check_contract_availability(contract, skills, expected["agent"])
            if missing:
                raise OrchError(
                    "Skill contract names skills %s lacks: %s. Pick skills the "
                    "agent has (orch.py skills --role %s) or ask the Human to "
                    "assign them in Magpie. Nothing was started."
                    % (expected["agent"], "; ".join(missing), args.role)
                )
    workspace = ensure_workspace(root, config["workspace_dir"])
    isolation = config["isolation"]
    worktree = args.worktree if args.worktree is not None else "path:%s" % root
    started = int(time.time())

    baseline_temp = None
    base_sha = git_head(root)
    if isolation == "in-place":
        baseline_temp = snapshot_baseline(root, workspace)

    argv = [orca_bin(), "orchestration", "worker-start"]
    argv += ["--environment", "local", "--agent", expected["agent"]]
    if expected["model"] is not None:
        argv += ["--model", expected["model"]]
    if expected["effort"] is not None:
        argv += ["--effort", expected["effort"]]
    if args.spec_file:
        argv += ["--spec-file", args.spec_file]
    else:
        argv += ["--task", args.task]
    argv += ["--worktree", worktree]
    if args.keep_open:
        argv.append("--keep-open")
    argv.append("--json")

    if args.dry_run:
        if baseline_temp:
            destination = os.path.join(workspace, "dry-run-%d" % started, "baseline")
            place_baseline(baseline_temp, destination)
        print(json.dumps(argv))
        return 0

    proc = run_orca(argv[1:])
    if proc.returncode != 0:
        print_orca_failure(proc)
        if baseline_temp and os.path.isdir(baseline_temp):
            shutil.rmtree(baseline_temp, ignore_errors=True)
        return 1
    try:
        output = parse_json_output(proc, "worker-start")
    except OrchError:
        if baseline_temp and os.path.isdir(baseline_temp):
            shutil.rmtree(baseline_temp, ignore_errors=True)
        return 1

    dispatch_id = find_key(output, "dispatchId")
    if not isinstance(dispatch_id, str) or not dispatch_id:
        eprint("worker-start output did not contain dispatchId")
        print(json.dumps(output, indent=2, sort_keys=True))
        if baseline_temp and os.path.isdir(baseline_temp):
            shutil.rmtree(baseline_temp, ignore_errors=True)
        return 1
    safe_component(dispatch_id, "dispatch id")

    print("dispatch=%s" % dispatch_id)
    next_fields = find_next_fields(output, [])
    if next_fields:
        for item in next_fields:
            if isinstance(item, str):
                print("next=%s" % item)
            else:
                print("next=%s" % json.dumps(item, sort_keys=True))

    try:
        show = worker_show(dispatch_id)
    except OrchError as exc:
        receipt_error = str(exc)
        dispatch_dir = os.path.join(workspace, dispatch_id)
        os.makedirs(dispatch_dir, exist_ok=True)
        if baseline_temp:
            place_baseline(baseline_temp, os.path.join(dispatch_dir, "baseline"))
        record = {
            "dispatchId": dispatch_id,
            "role": args.role,
            "expected": expected,
            "effective": None,
            "skillContract": contract,
            "orcaTaskId": find_key(output, "taskId"),
            "receiptError": receipt_error,
            "spec": args.spec_file,
            "task": args.task,
            "repo": root,
            "started": started,
            "isolation": isolation,
            "base": base_sha,
        }
        write_dispatch_json(dispatch_dir, record)
        append_dispatch_ledger(workspace, dispatch_id, args.role, expected, "UNKNOWN")
        print("RECEIPT_UNAVAILABLE %s" % receipt_error)
        return EXIT_MISMATCH

    effective = effective_from_show(show)
    task_id = find_key(output, "taskId") or find_key(show, "taskId")

    dispatch_dir = os.path.join(workspace, dispatch_id)
    os.makedirs(dispatch_dir, exist_ok=True)
    if baseline_temp:
        place_baseline(baseline_temp, os.path.join(dispatch_dir, "baseline"))

    record = {
        "dispatchId": dispatch_id,
        "role": args.role,
        "expected": expected,
        "effective": effective,
        "spec": args.spec_file,
        "task": args.task,
        "orcaTaskId": task_id if isinstance(task_id, str) else None,
        "repo": root,
        "started": started,
        "isolation": isolation,
        "base": base_sha,
        # Bound here so verify cannot drop or weaken it later.
        "skillContract": contract,
        "skillContractSha256": sha256_file(args.spec_file)
        if contract is not None else None,
    }
    write_dispatch_json(dispatch_dir, record)

    problems = compare_effective(expected, effective)
    check = "OK" if not problems else "MISMATCH"
    append_dispatch_ledger(workspace, dispatch_id, args.role, expected, check)
    if problems:
        for label, detail in problems:
            print("%s %s" % (label, detail))
        return EXIT_MISMATCH
    return 0


def dispatch_workspace(args, config):
    root = repo_root(args.repo)
    workspace = ensure_workspace(root, config["workspace_dir"])
    return root, workspace


def cmd_changed(args, config):
    root, workspace = dispatch_workspace(args, config)
    if not args.dispatch and not (args.base and args.head):
        raise OrchError("provide --dispatch or --base with --head")
    paths = changed_paths(
        root, workspace, dispatch_id=args.dispatch, base=args.base, head=args.head
    )
    for path in paths:
        print(path)
    return 0


def baseline_content(repo, workspace, dispatch_id, path):
    baseline_dir = os.path.join(workspace, dispatch_id, "baseline")
    manifest = load_manifest(baseline_dir)
    if path in manifest:
        if manifest[path] is None:
            return None
        stored = os.path.join(baseline_dir, "files", *path.split("/"))
        try:
            return read_bytes(stored)
        except OSError as exc:
            raise OrchError("cannot read baseline content for %s: %s" % (path, exc))
    meta = load_baseline_meta(baseline_dir)
    ref = meta.get("head") or git_head(repo)
    if ref and path in tree_paths(repo, ref):
        return blob_at(repo, ref, path)
    return None


def current_content(repo, path):
    full = os.path.join(repo, *safe_relpath(path).split("/"))
    if os.path.isfile(full) or os.path.islink(full):
        return read_bytes(full)
    return None


def text_diff(path, before, after):
    old_name = "a/%s" % path if before is not None else "/dev/null"
    new_name = "b/%s" % path if after is not None else "/dev/null"
    old_text = (before or b"").decode("utf-8", "replace").splitlines()
    new_text = (after or b"").decode("utf-8", "replace").splitlines()
    diff = difflib.unified_diff(
        old_text, new_text, fromfile=old_name, tofile=new_name, lineterm="", n=3
    )
    return "\n".join(diff) + "\n"


def redact_sensitive_diff(text, forbidden_patterns):
    output = []
    skip = False
    for line in text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.*) b/(.*)\s*$", line)
            path = match.group(2) if match else ""
            if is_sensitive(path, forbidden_patterns):
                output.append(line)
                output.append("# content omitted for sensitive path: %s\n" % path)
                skip = True
            else:
                output.append(line)
                skip = False
        elif skip:
            continue
        else:
            output.append(line)
    return "".join(output)


def cmd_package(args, config):
    root, workspace = dispatch_workspace(args, config)
    if not args.dispatch and not (args.base and args.head):
        raise OrchError("provide --dispatch or --base with --head")

    dispatch = None
    if args.dispatch:
        dispatch = load_dispatch(workspace, args.dispatch)
    range_mode = bool(args.base or args.head)
    if not range_mode and dispatch and dispatch.get("isolation") == "worktree":
        range_mode = True

    if range_mode:
        base = args.base or (dispatch or {}).get("base")
        head = args.head or "HEAD"
        if not base:
            raise OrchError("--base is required for a commit-range package")
        changed = git_diff_names(root, base, head)
        lines = [
            "# Review package\n",
            "repo: %s\n" % root,
            "range: %s..%s\n" % (base, head),
            "generated: %s\n" % now_iso(),
            "\n## Changed files\n",
        ]
        lines += ["- %s\n" % path for path in changed]
        lines.append("\n## Commits\n")
        lines.append(git_text(root, ["log", "--oneline", "%s..%s" % (base, head)]))
        lines.append("\n## Diff stat\n")
        lines.append(git_text(root, ["diff", "--stat", "%s..%s" % (base, head)]))
        lines.append("\n## Diff\n")
        diff_text = git_text(root, ["diff", "-U10", "%s..%s" % (base, head)])
        lines.append(redact_sensitive_diff(diff_text, config["forbidden_paths"]))
        content = "".join(lines)
        if args.out:
            out_path = os.path.abspath(args.out)
        else:
            label = "%s-%s" % (safe_filename(str(base)), safe_filename(str(head)))
            out_path = os.path.join(workspace, "review-%s.diff" % label)
    else:
        dispatch_id = args.dispatch
        changed = changed_in_place(root, workspace, dispatch_id)
        lines = [
            "# Review package\n",
            "dispatch: %s\n" % dispatch_id,
            "repo: %s\n" % root,
            "generated: %s\n" % now_iso(),
            "\n## Changed files\n",
        ]
        lines += ["- %s\n" % path for path in changed]
        lines.append("\n## Diff\n")
        for path in changed:
            if is_sensitive(path, config["forbidden_paths"]):
                lines.append("\n### %s\ncontent omitted for sensitive path\n" % path)
                continue
            before = baseline_content(root, workspace, dispatch_id, path)
            after = current_content(root, path)
            if before == after:
                continue
            binary = (before is not None and b"\0" in before) or (
                after is not None and b"\0" in after
            )
            if binary:
                lines.append("\n### %s\nBinary file; content omitted.\n" % path)
                continue
            lines.append("\n### %s\n" % path)
            lines.append(text_diff(path, before, after))
        content = "".join(lines)
        if args.out:
            out_path = os.path.abspath(args.out)
        else:
            out_path = os.path.join(workspace, dispatch_id, "review.diff")

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write(content)
        if not content.endswith("\n"):
            handle.write("\n")
    print(out_path)
    return 0


def parse_allowed_from(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError as exc:
        raise OrchError("cannot read spec file %s: %s" % (path, exc))
    heading_level = None
    allowed = []
    malformed = []
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            if heading_level is None:
                if "allowed files" in stripped.lower():
                    heading_level = level
                continue
            if level <= heading_level:
                break
            continue
        if heading_level is None:
            continue
        if stripped.startswith(("-", "*", "+")):
            globs = [m.strip() for m in re.findall(r"`([^`]*)`", stripped)]
            if not globs or not all(globs):
                malformed.append("line %d: %s" % (number, stripped))
                continue
            allowed.extend(globs)
    if heading_level is None:
        raise OrchError("no 'Allowed files' heading found in %s" % path)
    # Fail closed: a bullet without a backticked glob would otherwise drop out
    # of the allowlist silently, and an empty allowlist would skip the gate.
    if malformed:
        raise OrchError(
            "malformed 'Allowed files' entries in %s (each bullet needs one or "
            "more `backticked` paths/globs): %s" % (path, "; ".join(malformed))
        )
    if not allowed:
        raise OrchError("'Allowed files' section in %s lists no paths" % path)
    return allowed


def expand_check_command(command):
    # "{python}" is replaced by the interpreter running orch.py, so one config
    # works with python3 (Linux/Docker) and py -3 (Windows).
    python = sys.executable
    if " " in python:
        python = '"%s"' % python
    return command.replace("{python}", python)


def run_check(name, command, repo, log_path, timeout):
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    command = expand_check_command(command)
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        output = proc.stdout or b""
        code = proc.returncode
        passed = code == 0
        detail = "exit=%d log=%s" % (
            code,
            os.path.basename(os.path.dirname(log_path))
            + "/"
            + os.path.basename(log_path),
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or b""
        passed = False
        detail = "timeout after %ss log=%s" % (
            timeout,
            os.path.basename(os.path.dirname(log_path))
            + "/"
            + os.path.basename(log_path),
        )
    except OSError as exc:
        output = str(exc).encode("utf-8", "replace")
        passed = False
        detail = "could not run: %s" % exc
    try:
        with open(log_path, "wb") as handle:
            handle.write(output)
    except OSError as exc:
        raise OrchError("cannot write check log %s: %s" % (log_path, exc))
    return passed, detail


def print_table(rows):
    widths = [len("GATE"), len("RESULT"), len("DETAIL")]
    for gate, result, detail in rows:
        widths[0] = max(widths[0], len(gate))
        widths[1] = max(widths[1], len(result))
        widths[2] = max(widths[2], len(detail))
    print(
        "%-*s | %-*s | %s"
        % (widths[0], "GATE", widths[1], "RESULT", "DETAIL")
    )
    for gate, result, detail in rows:
        print(
            "%-*s | %-*s | %s"
            % (widths[0], gate, widths[1], result, detail)
        )


def cmd_verify(args, config):
    root, workspace = dispatch_workspace(args, config)
    dispatch_id = args.dispatch
    dispatch = load_dispatch(workspace, dispatch_id)
    dispatch_dir = os.path.join(workspace, dispatch_id)
    rows = []

    if args.no_receipt:
        rows.append(("receipt", "NOT_RUN", "skipped by --no-receipt"))
    else:
        expected = dispatch.get("expected") or {}
        try:
            show = worker_show(dispatch_id)
            effective = effective_from_show(show)
            problems = compare_effective(expected, effective)
        except OrchError as exc:
            rows.append(("receipt", "FAIL", str(exc)))
        else:
            if problems:
                detail = "; ".join("%s %s" % pair for pair in problems)
                rows.append(("receipt", "FAIL", detail))
            else:
                rows.append(
                    (
                        "receipt",
                        "PASS",
                        "agent=%s model=%s effort=%s"
                        % (
                            effective.get("agent"),
                            effective.get("model"),
                            effective.get("effort"),
                        ),
                    )
                )

    changed = changed_paths(root, workspace, dispatch_id=dispatch_id)

    allowed = []
    scope_error = None
    for group in args.allowed or []:
        for pattern in group:
            if not pattern.strip():
                scope_error = "empty --allowed glob"
            allowed.append(pattern)
    for spec in args.allowed_from or []:
        try:
            allowed.extend(parse_allowed_from(spec))
        except OrchError as exc:
            scope_error = str(exc)
    if args.read_only and (allowed or scope_error):
        rows.append(("scope", "FAIL", "--read-only conflicts with --allowed/--allowed-from"))
    elif args.read_only:
        if changed:
            rows.append(
                (
                    "scope",
                    "FAIL",
                    "read-only dispatch changed %d path(s): %s"
                    % (len(changed), ", ".join(changed)),
                )
            )
        else:
            rows.append(("scope", "PASS", "read-only: no path changed"))
    elif scope_error:
        rows.append(("scope", "FAIL", scope_error))
    elif not allowed and args.no_scope:
        rows.append(("scope", "NOT_RUN", "skipped by --no-scope"))
    elif not allowed:
        rows.append(
            (
                "scope",
                "FAIL",
                "no --allowed or --allowed-from (scope is mandatory; "
                "--no-scope skips it explicitly)",
            )
        )
    else:
        unmatched = [
            path
            for path in changed
            if not any(matches_allowed(path, pattern) for pattern in allowed)
        ]
        if unmatched:
            rows.append(
                (
                    "scope",
                    "FAIL",
                    "%d changed path(s) outside allowed globs: %s"
                    % (len(unmatched), ", ".join(unmatched)),
                )
            )
        else:
            rows.append(
                (
                    "scope",
                    "PASS",
                    "%d changed path(s) match allowed globs" % len(changed),
                )
            )

    skills_row = None
    try:
        bound, bound_how = recorded_contract(dispatch)
    except OrchError as exc:
        bound, bound_how = None, None
        skills_row = ("skills", "FAIL", "recorded spec: %s" % exc)
    contract = None
    if bound is not None:
        contract = {"required": list(bound["required"]), "on_demand": list(bound["on_demand"])}
    for spec in args.skills_from or []:
        # --skills-from can only add to the bound contract (a fix round's
        # extra skills); it can never replace or weaken it.
        try:
            extra = parse_skill_contract(spec)
            if extra is None:
                raise OrchError("no 'Skill contract' section in %s" % spec)
        except OrchError as exc:
            skills_row = ("skills", "FAIL", str(exc))
            break
        contract = contract or {"required": [], "on_demand": []}
        for key in ("required", "on_demand"):
            contract[key] += [n for n in extra[key] if n not in contract[key]]
    if skills_row is None and contract is None:
        skills_row = ("skills", "NONE", "no Skill contract was dispatched (%s)" % bound_how)
    elif skills_row is None:
        source = bound_how if bound is not None else "--skills-from only"
        if bound is not None and args.skills_from:
            source += " + --skills-from"
        wanted = contract["required"] + [n for n in contract["on_demand"] if n not in contract["required"]]
        if not contract["required"]:
            skills_row = ("skills", "PASS", "NONE level: no skills required (%s)" % source)
        else:
            try:
                messages, limited = worker_transcript(dispatch_id)
            except OrchError as exc:
                messages, limited = [], True
                transcript_error = str(exc)
            else:
                transcript_error = ""
            loads = skill_loads(messages, wanted)
            log_note = ""
            if limited and any(n not in loads for n in contract["required"]):
                agent = (dispatch.get("effective") or {}).get("agent") or dispatch["expected"]["agent"]
                marker = dispatch.get("orcaTaskId")
                if not marker:
                    # Legacy record: ask Orca for this dispatch's own task id.
                    try:
                        marker = find_key(worker_show(dispatch_id), "taskId")
                    except OrchError:
                        marker = None
                found, log_note = harness_log_loads(
                    root, int(dispatch.get("started") or 0), wanted, agent,
                    marker if isinstance(marker, str) else None,
                )
                for name, how in found.items():
                    loads.setdefault(name, how)
            absent = [n for n in contract["required"] if n not in loads]
            used = ", ".join("%s(%s)" % (n, loads[n]) for n in wanted if n in loads) or "none"
            if absent and limited:
                # Evidence genuinely unavailable (clipped or unreadable): not
                # proof of non-compliance, not proof of compliance. UNKNOWN
                # fails acceptance unless the Lead records --skill-exception.
                why = transcript_error or "Orca transcript window clipped"
                skills_row = (
                    "skills",
                    "UNKNOWN",
                    "required %s: no runtime evidence (%s; %s); loaded: %s; "
                    "contract %s. The worker's account stays REPORTED"
                    % (", ".join(absent), why, log_note or "harness log checked", used, source),
                )
            elif absent:
                skills_row = (
                    "skills",
                    "FAIL",
                    "required skill(s) not loaded in the complete worker transcript: "
                    "%s; loaded: %s; contract %s" % (", ".join(absent), used, source),
                )
            else:
                skills_row = ("skills", "PASS", "loaded: %s; contract %s" % (used, source))
    if args.skill_exception is not None:
        reason = args.skill_exception.strip()
        if not reason:
            rows.append(("skills-exception", "FAIL", "--skill-exception needs a reason"))
        elif skills_row[1] == "UNKNOWN":
            skills_row = (
                "skills",
                "EXCEPTION",
                "UNKNOWN evidence accepted by the Lead, not verified: %s | %s"
                % (reason, skills_row[2]),
            )
        else:
            rows.append(
                ("skills-exception", "FAIL",
                 "--skill-exception applies only to UNKNOWN evidence (skills is %s)" % skills_row[1])
            )
    rows.append(skills_row)

    forbidden_matches = []
    for path in changed:
        for pattern in config["forbidden_paths"]:
            if matches_forbidden(path, pattern):
                forbidden_matches.append("%s (%s)" % (path, pattern))
                break
    if forbidden_matches:
        rows.append(
            (
                "forbidden",
                "FAIL",
                "forbidden path changed: %s" % ", ".join(forbidden_matches),
            )
        )
    else:
        rows.append(("forbidden", "PASS", "no forbidden path changed"))

    requested = []
    for group in args.check or []:
        requested.extend(group)
    if requested:
        unknown = [name for name in requested if name not in config["checks"]]
        for name in unknown:
            rows.append(
                ("check:%s" % name, "FAIL", "no such configured check")
            )
        check_names = [name for name in requested if name in config["checks"]]
    else:
        check_names = list(config["checks"].keys())

    if args.no_checks:
        if requested:
            rows.append(("check", "FAIL", "--no-checks conflicts with --check"))
        else:
            rows.append(("check", "NOT_RUN", "skipped by --no-checks"))
    elif not check_names and not requested:
        rows.append(
            (
                "check",
                "FAIL",
                "no checks configured (add checks to the config, or pass "
                "--no-checks to skip explicitly)",
            )
        )
    else:
        timeout = config["check_timeout_sec"]
        for name in check_names:
            log_path = os.path.join(
                dispatch_dir, "checks", safe_filename(name) + ".log"
            )
            passed, detail = run_check(
                name, config["checks"][name], root, log_path, timeout
            )
            rows.append(
                ("check:%s" % name, "PASS" if passed else "FAIL", detail)
            )

    print_table(rows)
    failed = [row for row in rows if row[1] in ("FAIL", "UNKNOWN")]
    skipped = [row for row in rows if row[1] == "NOT_RUN"]
    # NOT_RUN only comes from an explicit --no-* flag; it exits 0 for
    # diagnostic use but is never recorded as a full OK.
    excepted = [row for row in rows if row[1] == "EXCEPTION"]
    if failed:
        result = "FAIL"
    elif excepted:
        # Explicit Lead exception: exit 0, but never reported as OK or PASS.
        result = "ACCEPTED_WITH_EXCEPTION(%s)" % ",".join(row[0] for row in excepted)
        if skipped:
            result += "+PARTIAL(%s)" % ",".join(row[0] for row in skipped)
    elif skipped:
        result = "PARTIAL(%s)" % ",".join(row[0] for row in skipped)
    else:
        result = "OK"
    print("result=%s" % result)
    append_ledger(
        workspace,
        "- %s verify %s gates=%d fail=%d result=%s"
        % (now_iso(), dispatch_id, len(rows), len(failed), result),
    )
    for row in excepted:
        append_ledger(workspace, "- %s skill exception %s: %s" % (now_iso(), dispatch_id, row[2]))
    return 0 if not failed else 1


# ---------------------------------------------------------------------------
# Argument handling


def split_global_options(argv):
    """Accept --config/--repo before or after the subcommand."""
    config = None
    repo = None
    rest = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item in ("--config", "--repo"):
            if index + 1 >= len(argv):
                rest.append(item)
                index += 1
                continue
            value = argv[index + 1]
            if item == "--config":
                config = value
            else:
                repo = value
            index += 2
            continue
        if item.startswith("--config="):
            config = item.split("=", 1)[1]
            index += 1
            continue
        if item.startswith("--repo="):
            repo = item.split("=", 1)[1]
            index += 1
            continue
        rest.append(item)
        index += 1
    return rest, config, repo


def build_parser():
    parser = argparse.ArgumentParser(
        prog="orch.py",
        description="Dispatch Orca workers and verify their results from a project config.",
    )
    parser.add_argument("--config", help="path to .agents/orchestrator.json")
    parser.add_argument("--repo", default=None, help="repository directory (default: cwd)")

    sub = parser.add_subparsers(dest="command", required=True)

    config_cmd = sub.add_parser("config", help="validate config and print resolved roles")
    config_cmd.add_argument(
        "--role", help="print only this configured role (agent, model, effort)"
    )

    dispatch = sub.add_parser("dispatch", help="start a worker and record its receipt")
    dispatch.add_argument("--role", required=True, help="configured role name, e.g. worker")
    source = dispatch.add_mutually_exclusive_group(required=True)
    source.add_argument("--spec-file", help="spec file passed to worker-start")
    source.add_argument("--task", help="existing Orca task id passed to worker-start")
    dispatch.add_argument("--model", help="override the role model")
    dispatch.add_argument("--effort", help="override the role effort")
    dispatch.add_argument(
        "--worktree",
        default=None,
        help="Orca worktree selector (default: path:<repo root>)",
    )
    dispatch.add_argument("--keep-open", action="store_true", help="pass --keep-open")
    dispatch.add_argument(
        "--dry-run", action="store_true", help="print argv and create baseline only"
    )
    dispatch.add_argument(
        "--no-skill-check",
        action="store_true",
        help="diagnostic only: skip the Skill contract availability check",
    )

    changed = sub.add_parser("changed", help="list paths changed since the baseline")
    changed.add_argument("--dispatch", help="dispatch id")
    changed.add_argument("--base", help="commit range base")
    changed.add_argument("--head", help="commit range head")

    package = sub.add_parser("package", help="write a review package")
    package.add_argument("--dispatch", help="dispatch id")
    package.add_argument("--out", help="output file")
    package.add_argument("--base", help="commit range base")
    package.add_argument("--head", help="commit range head")

    skills = sub.add_parser(
        "skills", help="skills Magpie gives a role's agent; check a Skill contract"
    )
    skills.add_argument("--role", required=True, help="configured role name")
    skills.add_argument("--spec-file", help="read the Skill contract from this spec")
    skills.add_argument("--require", action="append", nargs="+", metavar="SKILL")
    skills.add_argument("--on-demand", action="append", nargs="+", metavar="SKILL")

    verify = sub.add_parser("verify", help="run receipt, scope, forbidden and checks")
    verify.add_argument("--dispatch", required=True, help="dispatch id")
    verify.add_argument(
        "--allowed", action="append", nargs="+", metavar="GLOB", help="allowed path glob"
    )
    verify.add_argument(
        "--allowed-from",
        action="append",
        metavar="SPEC.md",
        help="read allowed globs from an Allowed files markdown section",
    )
    verify.add_argument(
        "--check", action="append", nargs="+", metavar="NAME", help="configured check name"
    )
    verify.add_argument(
        "--no-receipt", action="store_true", help="skip the worker-show receipt gate"
    )
    verify.add_argument(
        "--read-only",
        action="store_true",
        help="scope for reviewers: PASS only if the dispatch changed no path",
    )
    verify.add_argument(
        "--skills-from",
        action="append",
        metavar="SPEC.md",
        help="add a fix round's Skill contract to the one bound at dispatch",
    )
    verify.add_argument(
        "--skill-exception",
        metavar="REASON",
        help="Lead accepts UNKNOWN skill evidence explicitly (logged; never a PASS)",
    )
    verify.add_argument(
        "--no-scope",
        action="store_true",
        help="diagnostic only: skip the scope gate when no allowlist is given",
    )
    verify.add_argument(
        "--no-checks",
        action="store_true",
        help="diagnostic only: skip configured checks",
    )
    return parser


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    rest, global_config, global_repo = split_global_options(raw)
    parser = build_parser()
    args = parser.parse_args(rest)
    if global_config is not None:
        args.config = global_config
    if global_repo is not None:
        args.repo = global_repo
    if args.repo is None:
        args.repo = os.getcwd()

    try:
        config = load_config(args.config, start=os.path.abspath(args.repo))
    except ConfigError as exc:
        eprint("CONFIG_ERROR: %s" % exc)
        return EXIT_CONFIG

    handlers = {
        "config": cmd_config,
        "dispatch": cmd_dispatch,
        "changed": cmd_changed,
        "package": cmd_package,
        "verify": cmd_verify,
        "skills": cmd_skills,
    }
    try:
        return handlers[args.command](args, config)
    except ConfigError as exc:
        eprint("CONFIG_ERROR: %s" % exc)
        return EXIT_CONFIG
    except OrchError as exc:
        eprint("ERROR: %s" % exc)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
