#!/usr/bin/env python3
"""Tests for scripts/orch.py using temporary git repositories and fake Orca."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)
ORCH = os.path.join(SKILL_DIR, "scripts", "orch.py")
FAKE_ORCA = os.path.join(HERE, "fake_orca.py")
FAKE_MAGPIE = os.path.join(HERE, "fake_magpie.py")

BASE_CONFIG = {
    "version": 1,
    "provider_policy": {"deepseek": "allowed"},
    "roles": {
        "worker": {
            "agent": "dsh",
            "model": "magpie/group/deepseek",
            "effort": "high",
        },
        "reviewer": {"agent": "codex", "model": None, "effort": None},
    },
    "isolation": "in-place",
    "workspace_dir": ".orch",
    "checks": {"ok": "true", "bad": "false"},
    "check_timeout_sec": 30,
    "forbidden_paths": [".env", "*.env", ".local/**", "*.pem", "*.key"],
}


class OrchTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.git("init", "-q")
        self.git("config", "user.email", "orch@example.invalid")
        self.git("config", "user.name", "Orch Test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", os.path.join(self.tmp, "no-hooks"))
        self.log_path = os.path.join(self.tmp, "orca-calls.jsonl")
        self.state_path = os.path.join(self.tmp, "orca-state.json")
        self.env = os.environ.copy()
        for key in list(self.env):
            if key.startswith("FAKE_ORCA_"):
                del self.env[key]
        self.env["ORCH_ORCA_BIN"] = FAKE_ORCA
        self.env["FAKE_ORCA_LOG"] = self.log_path
        self.env["FAKE_ORCA_STATE"] = self.state_path
        self.write_config()

    # -- helpers ----------------------------------------------------------

    def git(self, *args):
        proc = subprocess.run(
            ["git", "-C", self.repo] + list(args),
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            self.fail("git %s failed: %s" % (args, proc.stderr))
        return proc.stdout

    def write(self, relpath, content):
        path = os.path.join(self.repo, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if isinstance(content, bytes) else "w"
        if mode == "wb":
            with open(path, mode) as handle:
                handle.write(content)
        else:
            with open(path, mode, encoding="utf-8") as handle:
                handle.write(content)
        return path

    def read(self, relpath):
        with open(os.path.join(self.repo, relpath), "r", encoding="utf-8") as handle:
            return handle.read()

    def write_config(self, config=None):
        data = dict(config or BASE_CONFIG)
        self.write(
            os.path.join(".agents", "orchestrator.json"),
            json.dumps(data, indent=2) + "\n",
        )
        return data

    def commit_all(self, message="base"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def run_orch(self, *args, env=None, cwd=None):
        environment = dict(self.env)
        if env:
            environment.update(env)
        return subprocess.run(
            [sys.executable, ORCH] + list(args),
            cwd=cwd or self.repo,
            env=environment,
            capture_output=True,
            text=True,
        )

    def calls(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def dispatch(self, *extra, env=None):
        proc = self.run_orch(
            "dispatch", "--role", "worker", "--spec-file", "spec.md", *extra, env=env
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        dispatch_id = None
        for line in proc.stdout.splitlines():
            if line.startswith("dispatch="):
                dispatch_id = line.split("=", 1)[1]
        self.assertIsNotNone(dispatch_id, proc.stdout)
        return proc, dispatch_id

    def dispatch_record(self, dispatch_id):
        path = os.path.join(self.repo, ".orch", dispatch_id, "dispatch.json")
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def changed(self, dispatch_id):
        proc = self.run_orch("changed", "--dispatch", dispatch_id)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return [line for line in proc.stdout.splitlines() if line]

    # -- config -----------------------------------------------------------

    def test_config_valid_and_effort_without_model_is_error(self):
        proc = self.run_orch("config")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["roles"]["worker"]["agent"], "dsh")
        self.assertEqual(parsed["roles"]["worker"]["model"], "magpie/group/deepseek")

        broken = json.loads(json.dumps(BASE_CONFIG))
        broken["roles"]["reviewer"] = {
            "agent": "codex",
            "model": None,
            "effort": "high",
        }
        self.write_config(broken)
        proc = self.run_orch("config")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("effort without model", proc.stderr)

    def test_config_can_be_selected_with_global_option_after_command(self):
        other = os.path.join(self.tmp, "other.json")
        with open(other, "w", encoding="utf-8") as handle:
            json.dump(BASE_CONFIG, handle)
        proc = self.run_orch("config", "--config", other)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    # -- dispatch ---------------------------------------------------------

    def test_dispatch_argv_has_model_and_effort(self):
        self.write("spec.md", "do the thing\n")
        proc, dispatch_id = self.dispatch()
        self.assertEqual(dispatch_id, "disp-1")
        self.assertIn("next=wait-for-worker", proc.stdout)
        # orch.repo_root() normalizes git's path to the native form (C:\ on Windows).
        repo_root = os.path.abspath(self.git("rev-parse", "--show-toplevel").strip())

        calls = self.calls()
        self.assertEqual(calls[0][:2], ["orchestration", "worker-start"])
        self.assertEqual(
            calls[0],
            [
                "orchestration",
                "worker-start",
                "--environment",
                "local",
                "--agent",
                "dsh",
                "--model",
                "magpie/group/deepseek",
                "--effort",
                "high",
                "--spec-file",
                "spec.md",
                "--worktree",
                "path:" + repo_root,
                "--json",
            ],
        )
        self.assertEqual(
            calls[1],
            [
                "orchestration",
                "worker-show",
                "--environment",
                "local",
                "--dispatch",
                "disp-1",
                "--json",
                "--full",
            ],
        )

        record = self.dispatch_record(dispatch_id)
        self.assertEqual(
            record["expected"],
            {"agent": "dsh", "model": "magpie/group/deepseek", "effort": "high"},
        )
        self.assertEqual(record["effective"], record["expected"])
        self.assertEqual(record["isolation"], "in-place")

        workspace = os.path.join(self.repo, ".orch")
        with open(os.path.join(workspace, ".gitignore"), encoding="utf-8") as handle:
            self.assertEqual(handle.read().strip(), "*")
        with open(os.path.join(workspace, "ledger.md"), encoding="utf-8") as handle:
            ledger = handle.read()
        self.assertIn("dispatch disp-1 role=worker", ledger)
        self.assertIn("check=OK", ledger)

    def test_dispatch_default_worktree_uses_repo_root_when_cwd_differs(self):
        self.write("spec.md", "do the thing\n")
        repo_root = self.git("rev-parse", "--show-toplevel").strip()
        config = os.path.join(self.repo, ".agents", "orchestrator.json")
        proc = self.run_orch(
            "--config",
            config,
            "--repo",
            self.repo,
            "dispatch",
            "--role",
            "worker",
            "--spec-file",
            "spec.md",
            cwd=self.tmp,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        call = self.calls()[0]
        selector = call[call.index("--worktree") + 1]
        self.assertTrue(selector.startswith("path:"), selector)
        # git reports C:/... on Windows while os.path gives C:\...: same dir.
        self.assertEqual(
            os.path.normcase(os.path.normpath(selector[len("path:"):])),
            os.path.normcase(os.path.normpath(repo_root)),
        )

    def test_json_array_model_is_normalized(self):
        self.write("spec.md", "do the thing\n")
        env = {"FAKE_ORCA_EFFECTIVE_MODEL": '["magpie","group/deepseek"]'}
        proc, dispatch_id = self.dispatch(env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        record = self.dispatch_record(dispatch_id)
        self.assertEqual(record["effective"]["model"], "magpie/group/deepseek")
        with open(
            os.path.join(self.repo, ".orch", "ledger.md"), encoding="utf-8"
        ) as handle:
            self.assertIn("check=OK", handle.read())

    def test_model_and_effort_mismatch_exits_3_without_stopping_worker(self):
        self.write("spec.md", "do the thing\n")
        proc = self.run_orch(
            "dispatch",
            "--role",
            "worker",
            "--spec-file",
            "spec.md",
            env={"FAKE_ORCA_EFFECTIVE_MODEL": "other/model"},
        )
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("MODEL_MISMATCH", proc.stdout)
        dispatch_id = "disp-1"
        record = self.dispatch_record(dispatch_id)
        self.assertEqual(record["effective"]["model"], "other/model")
        starts = [call for call in self.calls() if "worker-start" in call]
        self.assertEqual(len(starts), 1)

        proc = self.run_orch(
            "dispatch",
            "--role",
            "worker",
            "--spec-file",
            "spec.md",
            "--worktree",
            "current",
            env={
                "FAKE_ORCA_DISPATCH_ID": "disp-2",
                "FAKE_ORCA_EFFECTIVE_EFFORT": "low",
            },
        )
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("EFFORT_MISMATCH", proc.stdout)

    def test_dispatch_failure_prints_output_and_does_not_retry(self):
        self.write("spec.md", "do the thing\n")
        proc = self.run_orch(
            "dispatch",
            "--role",
            "worker",
            "--spec-file",
            "spec.md",
            env={"FAKE_ORCA_FAIL_START": "1"},
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("fake worker-start failed", proc.stdout)
        self.assertIn("fake worker-start stderr", proc.stderr)
        starts = [call for call in self.calls() if "worker-start" in call]
        self.assertEqual(len(starts), 1)
        self.assertFalse(
            os.path.exists(os.path.join(self.repo, ".orch", "disp-1", "dispatch.json"))
        )

    def test_worker_show_failure_keeps_baseline_and_records_unknown_receipt(self):
        self.write("dirty.txt", "base\n")
        self.commit_all()
        self.write("dirty.txt", "dirty-at-dispatch\n")
        self.write("spec.md", "do the thing\n")
        proc = self.run_orch(
            "dispatch",
            "--role",
            "worker",
            "--spec-file",
            "spec.md",
            env={"FAKE_ORCA_FAIL_SHOW": "1"},
        )
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertIn("RECEIPT_UNAVAILABLE", proc.stdout)

        dispatch_dir = os.path.join(self.repo, ".orch", "disp-1")
        with open(os.path.join(dispatch_dir, "dispatch.json"), encoding="utf-8") as handle:
            record = json.load(handle)
        self.assertIsNone(record["effective"])
        self.assertTrue(record["receiptError"])
        self.assertTrue(
            os.path.isfile(os.path.join(dispatch_dir, "baseline", "manifest.json"))
        )
        self.assertTrue(
            os.path.isfile(os.path.join(dispatch_dir, "baseline", "files", "dirty.txt"))
        )
        with open(
            os.path.join(self.repo, ".orch", "ledger.md"), encoding="utf-8"
        ) as handle:
            self.assertIn("check=UNKNOWN", handle.read())

        self.write("dirty.txt", "dirty-after-dispatch\n")
        proc = self.run_orch("changed", "--dispatch", "disp-1")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["dirty.txt"])
        proc = self.run_orch(
            "verify",
            "--dispatch",
            "disp-1",
            "--no-receipt",
            "--allowed",
            "dirty.txt",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_dry_run_prints_argv_and_creates_numbered_baseline(self):
        self.write("spec.md", "do the thing\n")
        self.write("dirty.txt", "base\n")
        self.commit_all()
        self.write("dirty.txt", "dirty\n")
        proc = self.run_orch(
            "dispatch", "--role", "worker", "--spec-file", "spec.md", "--dry-run"
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        argv = json.loads(proc.stdout)
        self.assertIn("worker-start", argv)
        self.assertEqual(self.calls(), [])
        workspace = os.path.join(self.repo, ".orch")
        entries = [
            name for name in os.listdir(workspace) if name.startswith("dry-run-")
        ]
        self.assertEqual(len(entries), 1)
        self.assertTrue(
            os.path.isfile(os.path.join(workspace, entries[0], "baseline", "manifest.json"))
        )

    # -- baseline / changed ----------------------------------------------

    def test_changed_reports_only_worker_changes_after_dirty_baseline(self):
        self.write(".gitignore", "ignored.txt\n")
        self.write("clean.txt", "clean\n")
        self.write("dirty.txt", "dirty\n")
        self.write("dirty2.txt", "dirty2\n")
        self.write("reverted.txt", "reverted\n")
        self.write("deleted.txt", "deleted\n")
        self.commit_all()

        self.write("dirty.txt", "dirty-v1\n")
        self.write("dirty2.txt", "dirty2-v1\n")
        self.write("reverted.txt", "reverted-v1\n")
        os.remove(os.path.join(self.repo, "deleted.txt"))
        self.write("ignored.txt", "ignored\n")

        proc, dispatch_id = self.dispatch()
        self.assertEqual(dispatch_id, "disp-1")

        baseline = os.path.join(self.repo, ".orch", dispatch_id, "baseline")
        with open(os.path.join(baseline, "manifest.json"), encoding="utf-8") as handle:
            manifest = json.load(handle)
        self.assertEqual(
            set(manifest),
            {"dirty.txt", "dirty2.txt", "reverted.txt", "deleted.txt"},
        )
        self.assertIsNone(manifest["deleted.txt"])
        self.assertNotIn("ignored.txt", manifest)
        self.assertFalse(os.path.exists(os.path.join(baseline, "files", "ignored.txt")))
        self.assertFalse(os.path.exists(os.path.join(baseline, "files", "clean.txt")))
        with open(
            os.path.join(baseline, "files", "dirty.txt"), encoding="utf-8"
        ) as handle:
            self.assertEqual(handle.read(), "dirty-v1\n")

        self.write("dirty2.txt", "dirty2-v2\n")
        self.write("clean.txt", "clean-worker\n")
        self.write("new.txt", "new\n")
        self.write("reverted.txt", "reverted\n")

        self.assertEqual(
            self.changed(dispatch_id),
            ["clean.txt", "dirty2.txt", "new.txt", "reverted.txt"],
        )

    def test_changed_supports_commit_ranges(self):
        self.write("one.txt", "one\n")
        base = self.commit_all()
        self.write("one.txt", "two\n")
        self.commit_all("second")
        proc = self.run_orch("changed", "--base", base, "--head", "HEAD")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), ["one.txt"])

    # -- verify -----------------------------------------------------------

    def test_verify_scope_forbidden_and_checks(self):
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        self.write("kept.txt", "two\n")
        self.write("new.txt", "new\n")

        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--allowed",
            "kept.txt",
            "new.txt",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("receipt", proc.stdout)
        self.assertIn("PASS", proc.stdout)
        self.assertIn("check:ok", proc.stdout)

        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--no-receipt",
            "--allowed",
            "other.txt",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("scope", proc.stdout)
        self.assertIn("FAIL", proc.stdout)

        self.write(".env", "X=1\n")
        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--no-receipt",
            "--allowed",
            "**",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("forbidden", proc.stdout)
        self.assertIn("FAIL", proc.stdout)
        self.assertNotIn("X=1", proc.stdout)

    def test_verify_forbidden_matches_nested_env_by_basename(self):
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        self.write("sub/dir/.env", "NESTED=do-not-print\n")
        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--no-receipt",
            "--allowed",
            "**",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("forbidden", proc.stdout)
        self.assertIn("sub/dir/.env", proc.stdout)
        self.assertIn("FAIL", proc.stdout)
        self.assertNotIn("do-not-print", proc.stdout)

    def test_verify_check_failure_exits_nonzero(self):
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--no-receipt",
            "--allowed",
            "**",
            "--check",
            "bad",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("check:bad", proc.stdout)
        self.assertIn("FAIL", proc.stdout)
        log_path = os.path.join(
            self.repo, ".orch", dispatch_id, "checks", "bad.log"
        )
        self.assertTrue(os.path.exists(log_path))

    def test_allowed_from_parses_only_the_allowed_files_section(self):
        self.write(
            "spec.md",
            "# Task\n\n"
            "## Allowed files\n\n"
            "- `allowed.py`\n"
            "- `sub/*.py`\n\n"
            "## Other rules\n\n"
            "- `notallowed.py`\n",
        )
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        self.write("allowed.py", "x = 1\n")

        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--no-receipt",
            "--allowed-from",
            "spec.md",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        self.write("outside.py", "y = 2\n")
        proc = self.run_orch(
            "verify",
            "--dispatch",
            dispatch_id,
            "--no-receipt",
            "--allowed-from",
            "spec.md",
            "--check",
            "ok",
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("outside.py", proc.stdout)

    # -- verify fails closed --------------------------------------------

    def _changed_dispatch(self):
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        self.write("allowed.py", "x = 1\n")
        return dispatch_id

    def _verify(self, dispatch_id, *extra):
        return self.run_orch(
            "verify", "--dispatch", dispatch_id, "--no-receipt", *extra
        )

    def test_allowed_from_without_backticks_fails_closed(self):
        self.write("spec.md", "## Allowed files\n\n- allowed.py\n- tests/test_x.py\n")
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--allowed-from", "spec.md", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"scope\s+\| FAIL\s+\| malformed")
        self.assertNotRegex(proc.stdout, r"scope\s+\| NOT_RUN")
        self.assertIn("result=FAIL", proc.stdout)

    def test_allowed_from_mixed_valid_and_malformed_fails_closed(self):
        self.write("spec.md", "## Allowed files\n\n- `allowed.py`\n- other.py\n")
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--allowed-from", "spec.md", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("line 4: - other.py", proc.stdout)

    def test_allowed_from_empty_section_or_blank_glob_fails_closed(self):
        dispatch_id = self._changed_dispatch()
        for body in ("## Allowed files\n\n## Next\n", "## Allowed files\n\n- ``\n"):
            self.write("spec.md", body)
            proc = self._verify(
                dispatch_id, "--allowed-from", "spec.md", "--check", "ok"
            )
            self.assertEqual(proc.returncode, 1, body + proc.stdout + proc.stderr)
            self.assertRegex(proc.stdout, r"scope\s+\| FAIL")

    def test_allowed_from_missing_heading_fails_closed(self):
        self.write("spec.md", "# Task\n\n- `allowed.py`\n")
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--allowed-from", "spec.md", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("no 'Allowed files' heading", proc.stdout)

    def test_allowed_from_valid_and_out_of_scope(self):
        self.write("spec.md", "## Allowed files\n\n- `allowed.py` and `sub/*.py`\n")
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--allowed-from", "spec.md", "--check", "ok")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("result=PARTIAL(receipt)", proc.stdout)
        self.write("sub/deeper/out.py", "y = 2\n")
        proc = self._verify(dispatch_id, "--allowed-from", "spec.md", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("sub/deeper/out.py", proc.stdout)

    def test_missing_allowlist_fails_unless_no_scope(self):
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"scope\s+\| FAIL\s+\| no --allowed")
        proc = self._verify(dispatch_id, "--no-scope", "--check", "ok")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("skipped by --no-scope", proc.stdout)
        self.assertIn("result=PARTIAL(receipt,scope)", proc.stdout)
        with open(os.path.join(self.repo, ".orch", "ledger.md"), encoding="utf-8") as h:
            self.assertIn("result=PARTIAL(receipt,scope)", h.read())

    def test_no_scope_does_not_mask_a_malformed_allowlist(self):
        self.write("spec.md", "## Allowed files\n\n- allowed.py\n")
        dispatch_id = self._changed_dispatch()
        proc = self._verify(
            dispatch_id, "--no-scope", "--allowed-from", "spec.md", "--check", "ok"
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_empty_allowed_glob_fails(self):
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--allowed", "", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("empty --allowed glob", proc.stdout)

    def test_no_configured_checks_fails_unless_no_checks(self):
        config = json.loads(json.dumps(BASE_CONFIG))
        config["checks"] = {}
        self.write_config(config)
        dispatch_id = self._changed_dispatch()
        proc = self._verify(dispatch_id, "--allowed", "allowed.py")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"check\s+\| FAIL\s+\| no checks configured")
        proc = self._verify(dispatch_id, "--allowed", "allowed.py", "--no-checks")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("result=PARTIAL(receipt,check)", proc.stdout)

    def test_read_only_scope_for_reviewers(self):
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        proc = self._verify(dispatch_id, "--read-only", "--check", "ok")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("read-only: no path changed", proc.stdout)
        self.write("kept.txt", "edited by reviewer\n")
        proc = self._verify(dispatch_id, "--read-only", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        proc = self._verify(dispatch_id, "--read-only", "--allowed", "kept.txt", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("conflicts", proc.stdout)

    def test_no_checks_conflicts_with_check(self):
        dispatch_id = self._changed_dispatch()
        proc = self._verify(
            dispatch_id, "--allowed", "allowed.py", "--no-checks", "--check", "ok"
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    # -- package ----------------------------------------------------------

    def test_package_contains_unified_diff_from_baseline(self):
        self.write("clean.txt", "base\n")
        self.write("dirty.txt", "dirty-base\n")
        self.commit_all()
        self.write("dirty.txt", "dirty-old\n")
        _, dispatch_id = self.dispatch()
        self.write("dirty.txt", "dirty-new\n")
        self.write("clean.txt", "changed\n")
        self.write("new.txt", "brand new\n")

        proc = self.run_orch("package", "--dispatch", dispatch_id)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out_path = proc.stdout.strip()
        self.assertTrue(os.path.isfile(out_path))
        with open(out_path, encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("## Changed files", content)
        self.assertIn("- clean.txt", content)
        self.assertIn("- dirty.txt", content)
        self.assertIn("- new.txt", content)
        self.assertIn("--- a/clean.txt", content)
        self.assertIn("+++ b/clean.txt", content)
        self.assertIn("-base", content)
        self.assertIn("+changed", content)
        self.assertIn("-dirty-old", content)
        self.assertIn("+dirty-new", content)
        self.assertNotIn("-dirty-base", content)
        self.assertIn("+brand new", content)

    def test_package_sensitive_paths_are_listed_without_content(self):
        self.write("kept.txt", "one\n")
        self.commit_all()
        _, dispatch_id = self.dispatch()
        self.write(".env", "TOKEN=do-not-print\n")
        proc = self.run_orch("package", "--dispatch", dispatch_id)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        with open(proc.stdout.strip(), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn(".env", content)
        self.assertNotIn("do-not-print", content)

    # -- CLI --------------------------------------------------------------

    def test_help_works_for_root_and_dispatch(self):
        proc = subprocess.run(
            [sys.executable, ORCH, "--help"],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("dispatch", proc.stdout)
        proc = subprocess.run(
            [sys.executable, ORCH, "dispatch", "--help"],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("--role", proc.stdout)
        self.assertIn("--model", proc.stdout)
        self.assertIn("--effort", proc.stdout)



def tool_call(tool, state="completed", call_id=None, **inputs):
    block = {"type": "tool-call", "name": tool, "input": inputs, "state": state}
    if call_id:
        block["callId"] = call_id
    return {"role": "assistant", "blocks": [block]}


def tool_result(call_id, is_error):
    return {"role": "assistant", "blocks": [
        {"type": "tool-result", "callId": call_id, "isError": is_error, "output": "x"}]}


def claude_log(home, repo, marker, entries):
    """Write one Claude Code session log; entries are (tool, input, is_error)."""
    enc = re.sub(r"[:\\\\/._]", "-", os.path.realpath(repo))
    log_dir = os.path.join(home, ".claude", "projects", enc)
    os.makedirs(log_dir, exist_ok=True)
    lines = [{"type": "user", "cwd": repo, "message": {"content": marker}}]
    for index, (tool, inputs, is_error) in enumerate(entries):
        lines.append({"type": "assistant", "cwd": repo, "message": {"model": "m", "content": [
            {"type": "tool_use", "id": "t%d" % index, "name": tool, "input": inputs}]}})
        lines.append({"type": "user", "cwd": repo, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t%d" % index, "is_error": is_error}]}})
    path = os.path.join(log_dir, "%s.jsonl" % (marker or "nomarker"))
    with open(path, "w", encoding="utf-8") as handle:
        for line in lines:
            handle.write(json.dumps(line) + "\n")


class SkillContractTestCase(unittest.TestCase):
    """Lead-selected skills: availability before dispatch, evidence at verify."""

    # Reuse the repo/fake-Orca helpers without re-running OrchTestCase tests.
    git = OrchTestCase.git
    write = OrchTestCase.write
    write_config = OrchTestCase.write_config
    commit_all = OrchTestCase.commit_all
    run_orch = OrchTestCase.run_orch
    calls = OrchTestCase.calls
    dispatch = OrchTestCase.dispatch
    dispatch_record = OrchTestCase.dispatch_record

    def setUp(self):
        OrchTestCase.setUp(self)
        self.env["ORCH_MAGPIE_BIN"] = FAKE_MAGPIE
        for key in ("FAKE_MAGPIE_FAIL", "FAKE_MAGPIE_LIBRARY", "FAKE_MAGPIE_PROJECT"):
            self.env.pop(key, None)
        self.write("kept.txt", "one\n")
        self.commit_all()

    def spec(self, contract, allowed="- `fix.py`\n"):
        self.write(
            "spec.md",
            "# Task 1: t\n\n## Skill contract\n" + contract + "\n## Allowed files\n" + allowed,
        )

    def transcript(self, messages):
        path = os.path.join(self.tmp, "transcript.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(messages, handle)
        self.env["FAKE_ORCA_TRANSCRIPT"] = path

    def verify_skills(self, dispatch_id):
        return self.run_orch(
            "verify", "--dispatch", dispatch_id, "--allowed-from", "spec.md",
            "--skills-from", "spec.md", "--check", "ok",
        )

    def started(self):
        return [c for c in self.calls() if "worker-start" in c]

    def test_trivial_task_none_level_loads_nothing(self):
        self.spec("- Required: none\n")
        self.env["FAKE_MAGPIE_FAIL"] = "1"  # NONE level must not need Magpie
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        proc = self.verify_skills(dispatch_id)  # no transcript is read either
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("NONE level", proc.stdout)
        self.assertFalse([c for c in self.calls() if "worker-read" in c])

    def test_debugging_task_skill_tool_call_is_runtime_evidence(self):
        self.spec(
            "- Required: `systematic-debugging`\n"
            "- On demand: `test-driven-development` when adding a regression test\n"
        )
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.transcript([tool_call("skill", name="systematic-debugging")])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| PASS\s+\| loaded: systematic-debugging")

    def test_feature_task_tdd_loaded_by_reading_skill_file(self):
        self.spec("- Required: `test-driven-development`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.transcript([
            tool_call("read", file_path="C:\\Users\\u\\.agents\\skills\\test-driven-development\\SKILL.md")
        ])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_review_remediation_self_report_is_not_evidence(self):
        self.spec("- Required: `receiving-code-review`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.transcript([
            {"role": "assistant", "blocks": [{"type": "text", "text": "I followed receiving-code-review."}]},
            tool_call("read", file_path="fix.py"),
        ])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("not loaded in the complete worker transcript: receiving-code-review", proc.stdout)

    def test_clipped_transcript_is_unknown_and_fails(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.transcript([tool_call("read", file_path="fix.py")])
        self.env["FAKE_ORCA_TRANSCRIPT_LIMITED"] = "1"
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| UNKNOWN")
        self.assertIn("result=FAIL", proc.stdout)

    def test_written_content_quoting_a_skill_path_is_not_evidence(self):
        self.spec("- Required: `test-driven-development`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.transcript([
            tool_call("write", file_path="report.md",
                      content="loaded .agents/skills/test-driven-development/SKILL.md")
        ])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| FAIL")

    def outside(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def use_agent(self, agent):
        config = json.loads(json.dumps(BASE_CONFIG))
        config["roles"]["worker"]["agent"] = agent
        self.write_config(config)
        self.commit_all("agent")

    def fake_home(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home, exist_ok=True)
        self.env["HOME"] = home
        self.env["USERPROFILE"] = home
        return home

    def clipped(self):
        self.transcript([tool_call("read", file_path="fix.py")])
        self.env["FAKE_ORCA_TRANSCRIPT_LIMITED"] = "1"

    SD_READ = {"file_path": "/h/.claude/skills/systematic-debugging/SKILL.md"}

    def test_clipped_transcript_falls_back_to_bound_harness_log(self):
        self.use_agent("claude")
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.clipped()
        claude_log(self.fake_home(), self.repo, "task-disp-1", [("Read", self.SD_READ, False)])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("systematic-debugging(claude log task-disp-1.jsonl)", proc.stdout)

    def test_unrelated_session_in_same_repo_is_not_evidence(self):
        self.use_agent("claude")
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.clipped()
        home = self.fake_home()
        claude_log(home, self.repo, "task-other", [("Read", self.SD_READ, False)])
        claude_log(home, self.repo, "task-disp-1", [("Read", {"file_path": "fix.py"}, False)])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| UNKNOWN")

    def test_failed_read_in_harness_log_is_not_evidence(self):
        self.use_agent("claude")
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.clipped()
        claude_log(self.fake_home(), self.repo, "task-disp-1", [("Read", self.SD_READ, True)])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| UNKNOWN")

    def test_other_harness_log_is_not_evidence_for_dsh(self):
        self.spec("- Required: `systematic-debugging`\n")  # worker agent: dsh
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.clipped()
        claude_log(self.fake_home(), self.repo, "task-disp-1", [("Read", self.SD_READ, False)])
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| UNKNOWN")
        self.assertIn("no readable session log for dsh", proc.stdout)

    def test_contract_is_bound_at_dispatch(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.assertEqual(
            self.dispatch_record(dispatch_id)["skillContract"],
            {"required": ["systematic-debugging"], "on_demand": []},
        )
        self.write("fix.py", "x = 1\n")
        self.transcript([tool_call("read", file_path="fix.py")])
        # No --skills-from: the bound contract is still enforced.
        proc = self.run_orch("verify", "--dispatch", dispatch_id, "--allowed", "fix.py", "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| FAIL.*bound at dispatch")
        # Editing the spec afterwards cannot weaken it.
        self.spec("- Required: none\n")
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("systematic-debugging", proc.stdout)

    def test_weaker_skills_from_cannot_replace_bound_contract(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        weak = self.outside("weak.md", "## Skill contract\n- Required: none\n")
        self.transcript([tool_call("skill", name="receiving-code-review")])
        proc = self.run_orch("verify", "--dispatch", dispatch_id, "--allowed", "fix.py",
                             "--skills-from", weak, "--check", "ok")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_fix_round_contract_adds_to_bound_contract(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        fix1 = self.outside("fix1.md", "## Skill contract\n- Required: `receiving-code-review`\n")
        self.transcript([tool_call("skill", name="receiving-code-review")])
        args = ("verify", "--dispatch", dispatch_id, "--allowed", "fix.py",
                "--skills-from", fix1, "--check", "ok")
        proc = self.run_orch(*args)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)  # bound one missing
        self.transcript([tool_call("skill", name="receiving-code-review"),
                         tool_call("skill", name="systematic-debugging")])
        proc = self.run_orch(*args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_no_contract_dispatched_has_no_mandatory_gate(self):
        self.write("spec.md", "# Task 1\n\n## Allowed files\n- `fix.py`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        proc = self.run_orch("verify", "--dispatch", dispatch_id, "--allowed", "fix.py", "--check", "ok")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| NONE")
        self.assertFalse([c for c in self.calls() if "worker-read" in c])

    def test_legacy_record_reads_contract_from_spec(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        path = os.path.join(self.repo, ".orch", dispatch_id, "dispatch.json")
        record = self.dispatch_record(dispatch_id)
        record.pop("skillContract")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        self.write("fix.py", "x = 1\n")
        self.transcript([tool_call("skill", name="systematic-debugging")])
        proc = self.run_orch("verify", "--dispatch", dispatch_id, "--allowed", "fix.py", "--check", "ok")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("legacy record", proc.stdout)

    def test_only_successful_loads_count(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        path = "C:/u/.agents/skills/systematic-debugging/SKILL.md"
        cases = [
            [tool_call("read", state="error", file_path=path)],
            [tool_call("read", call_id="c1", file_path=path), tool_result("c1", True)],
            [tool_call("write", file_path=path, content="x")],
            [tool_call("edit", file_path=path, old_string="a", new_string="b")],
            [tool_call("bash", command="ls -la %s" % path)],
            [tool_call("bash", command="echo %s" % path)],
            [tool_call("bash", command="grep -n Phase %s" % path)],
            [tool_call("skill", state="error", name="systematic-debugging")],
            [tool_call("skill", name="magpie-skills")],
        ]
        for messages in cases:
            self.transcript(messages)
            proc = self.verify_skills(dispatch_id)
            self.assertEqual(proc.returncode, 1, json.dumps(messages) + proc.stdout)
        for messages in (
            [tool_call("bash", command="cat %s" % path)],
            [tool_call("pwsh", command="Get-Content %s" % path.replace("/", "\\"))],
            [tool_call("read", call_id="c2", file_path=path), tool_result("c2", False)],
        ):
            self.transcript(messages)
            proc = self.verify_skills(dispatch_id)
            self.assertEqual(proc.returncode, 0, json.dumps(messages) + proc.stdout)

    def test_unknown_needs_explicit_exception_and_is_never_pass(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.clipped()
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        proc = self.run_orch("verify", "--dispatch", dispatch_id, "--allowed-from", "spec.md",
                             "--check", "ok", "--skill-exception", "DSH log unreadable")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"skills\s+\| EXCEPTION\s+\| UNKNOWN evidence accepted")
        self.assertNotRegex(proc.stdout, r"skills\s+\| PASS")
        self.assertIn("result=ACCEPTED_WITH_EXCEPTION(skills)", proc.stdout)
        with open(os.path.join(self.repo, ".orch", "ledger.md"), encoding="utf-8") as h:
            self.assertIn("skill exception %s: UNKNOWN evidence accepted by the Lead, not verified: DSH log unreadable" % dispatch_id, h.read())

    def test_exception_cannot_override_fail(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        self.transcript([tool_call("read", file_path="fix.py")])  # complete transcript
        proc = self.run_orch("verify", "--dispatch", dispatch_id, "--allowed-from", "spec.md",
                             "--check", "ok", "--skill-exception", "trust me")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("applies only to UNKNOWN", proc.stdout)

    def test_missing_transcript_fails_closed(self):
        self.spec("- Required: `systematic-debugging`\n")
        _, dispatch_id = self.dispatch()
        self.write("fix.py", "x = 1\n")
        proc = self.verify_skills(dispatch_id)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("no runtime evidence", proc.stdout)

    def test_unavailable_required_skill_blocks_dispatch(self):
        for name, status in (("tdd", "NOT_ASSIGNED"), ("no-such-skill", "NOT_IN_LIBRARY")):
            self.spec("- Required: `%s`\n" % name)
            proc = self.run_orch("dispatch", "--role", "worker", "--spec-file", "spec.md")
            self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn(status, proc.stderr)
            self.assertIn("Nothing was started", proc.stderr)
        self.assertEqual(self.started(), [])

    def test_unavailable_on_demand_skill_also_blocks_dispatch(self):
        self.spec("- Required: none\n- On demand: `code-review` if asked\n")
        proc = self.run_orch("dispatch", "--role", "worker", "--spec-file", "spec.md")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.started(), [])

    def test_magpie_unavailable_fails_closed_unless_overridden(self):
        self.spec("- Required: `systematic-debugging`\n")
        self.env["FAKE_MAGPIE_FAIL"] = "1"
        proc = self.run_orch("dispatch", "--role", "worker", "--spec-file", "spec.md")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.started(), [])
        proc, _ = self.dispatch("--no-skill-check")
        self.assertIn("not checked", proc.stderr)

    def test_malformed_contract_fails_closed(self):
        for contract in ("- Required: systematic-debugging\n", "- On demand: tdd\n"):
            self.spec(contract)
            proc = self.run_orch("dispatch", "--role", "worker", "--spec-file", "spec.md")
            self.assertNotEqual(proc.returncode, 0, contract + proc.stdout + proc.stderr)
            self.assertIn("Skill contract", proc.stderr)
        self.assertEqual(self.started(), [])

    def test_reviewer_and_worker_availability_differ(self):
        proc = self.run_orch("skills", "--role", "reviewer", "--require", "code-review")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        proc = self.run_orch("skills", "--role", "worker", "--require", "code-review")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("NOT_ASSIGNED", proc.stdout)

    def test_catalog_lists_only_the_agents_skills(self):
        proc = self.run_orch("skills", "--role", "worker")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        names = [line.split(" | ")[0] for line in proc.stdout.splitlines() if " | " in line]
        self.assertIn("systematic-debugging", names)
        self.assertNotIn("tdd", names)
        self.assertNotIn("teach", names)

    def test_project_skill_counts_for_its_agent(self):
        config = json.loads(json.dumps(BASE_CONFIG))
        config["roles"]["worker"]["agent"] = "opencode"
        self.write_config(config)
        path = os.path.join(self.tmp, "project.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("repo C:\\repo\n  tdd \u2192 opencode .agents/skills/tdd\n")
        self.env["FAKE_MAGPIE_PROJECT"] = path
        proc = self.run_orch("skills", "--role", "worker", "--require", "tdd")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("AVAILABLE_PROJECT", proc.stdout)

class PortabilityTestCase(unittest.TestCase):
    """Interpreter and Orca binary resolution must not assume one OS."""

    def setUp(self):
        sys.path.insert(0, os.path.dirname(ORCH))
        import orch  # noqa: E402

        self.orch = orch
        self.saved = {k: os.environ.get(k) for k in ("ORCH_ORCA_BIN", "ORCA_CLI_COMMAND")}

    def tearDown(self):
        sys.path.remove(os.path.dirname(ORCH))
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_python_placeholder_runs_with_current_interpreter(self):
        command = self.orch.expand_check_command('{python} -c "import sys; sys.exit(0)"')
        self.assertNotIn("{python}", command)
        self.assertEqual(subprocess.run(command, shell=True).returncode, 0)

    def test_orca_binary_precedence(self):
        os.environ.pop("ORCH_ORCA_BIN", None)
        os.environ["ORCA_CLI_COMMAND"] = "orca-from-session"
        self.assertEqual(self.orch.orca_bin(), "orca-from-session")
        os.environ["ORCH_ORCA_BIN"] = "override"
        self.assertEqual(self.orch.orca_bin(), "override")

    def test_python_shim_runs_through_interpreter(self):
        os.environ["ORCH_ORCA_BIN"] = os.path.join("x", "fake_orca.py")
        self.assertEqual(self.orch.orca_argv(["status"])[0], sys.executable)



class ScopeGlobTestCase(unittest.TestCase):
    """Scope allowlist globs are path-aware; * must not cross directories."""

    def test_allowed_glob_semantics(self):
        sys.path.insert(0, os.path.dirname(ORCH))
        self.addCleanup(sys.path.remove, os.path.dirname(ORCH))
        import orch  # noqa: E402

        cases = [
            ("sub/*.py", "sub/a.py", True),
            ("sub/*.py", "sub/deeper/a.py", False),
            ("allowed.py", "nested/allowed.py", False),
            ("**", "a/b/c.txt", True),
            ("src/**", "src/a/b.py", True),
            ("src/**", "srcx/a.py", False),
            ("**/*.py", "a.py", True),
            ("**/*.py", "x/y/a.py", True),
            ("tests/test_[ab].py", "tests/test_b.py", True),
            ("a?.py", "a/.py", False),
        ]
        for pattern, path, expected in cases:
            self.assertEqual(
                orch.matches_allowed(path, pattern), expected, (pattern, path)
            )

if __name__ == "__main__":
    unittest.main()
