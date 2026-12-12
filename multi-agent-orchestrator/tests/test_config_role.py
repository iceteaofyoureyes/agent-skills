#!/usr/bin/env python3
"""Tests for the read-only ``config --role NAME`` query.

Disposable configs only: no live Orca, no repository state outside the
temporary directory, and no dependence on local model settings.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)
ORCH = os.path.join(SKILL_DIR, "scripts", "orch.py")
FAKE_ORCA = os.path.join(HERE, "fake_orca.py")

# A check command that must never appear in a single-role answer.
SENTINEL = "SENTINEL_CHECK_COMMAND"


def full_config():
    """A complete config with distinct triples and an unrelated check."""
    return {
        "version": 1,
        "provider_policy": {"deepseek": "allowed"},
        "roles": {
            "coordinator": {
                "agent": "coord-agent",
                "model": "vendor/coord-model",
                "effort": "high",
            },
            "worker": {
                "agent": "worker-agent",
                "model": "vendor/worker-model",
                "effort": "low",
            },
            "reviewer": {
                "agent": "review-agent",
                "model": "vendor/review-model",
                "effort": "medium",
            },
        },
        "isolation": "in-place",
        "workspace_dir": ".orch",
        "checks": {"sentinel": "echo %s" % SENTINEL},
        "check_timeout_sec": 30,
        "forbidden_paths": [".env", "*.pem"],
    }


class RoleQuery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orch-role-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.log_path = os.path.join(self.tmp, "orca-calls.jsonl")
        self.state_path = os.path.join(self.tmp, "orca-state.json")
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("FAKE_ORCA_")
        }
        self.env["ORCH_ORCA_BIN"] = FAKE_ORCA
        self.env["FAKE_ORCA_LOG"] = self.log_path
        self.env["FAKE_ORCA_STATE"] = self.state_path
        self.write_json(
            os.path.join(self.repo, ".agents", "orchestrator.json"), full_config()
        )

    # -- helpers ----------------------------------------------------------

    def write_json(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        return path

    def run_orch(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, ORCH] + list(args),
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
        )

    def orca_calls(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, "r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    # -- tests ------------------------------------------------------------

    def test_selected_only(self):
        proc = self.run_orch("config", "--role", "coordinator")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout),
            {
                "agent": "coord-agent",
                "model": "vendor/coord-model",
                "effort": "high",
            },
        )
        self.assertEqual(sorted(json.loads(proc.stdout)), ["agent", "effort", "model"])
        for stream in (proc.stdout, proc.stderr):
            self.assertNotIn(SENTINEL, stream)
            self.assertNotIn("worker-agent", stream)
            self.assertNotIn("review-agent", stream)
            self.assertNotIn("vendor/worker-model", stream)
            self.assertNotIn("vendor/review-model", stream)

    def test_nulls(self):
        config = full_config()
        config["roles"]["legacy"] = {"agent": "legacy-agent"}
        self.write_json(
            os.path.join(self.repo, ".agents", "orchestrator.json"), config
        )
        proc = self.run_orch("config", "--role", "legacy")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(
            json.loads(proc.stdout),
            {"agent": "legacy-agent", "model": None, "effort": None},
        )
        self.assertIn('"model": null', proc.stdout)
        self.assertIn('"effort": null', proc.stdout)

    def test_unknown(self):
        old = full_config()
        del old["roles"]["coordinator"]
        old["roles"]["   "] = {"agent": "example"}
        self.write_json(os.path.join(self.repo, ".agents", "orchestrator.json"), old)
        for name in ("coordinator", "ghost", "", "\t", "   "):
            proc = self.run_orch("config", "--role", name)
            self.assertEqual(proc.returncode, 2, "%r: %s" % (name, proc.stderr))
            self.assertEqual(proc.stdout, "", "%r: %s" % (name, proc.stdout))
            self.assertIn("CONFIG_ERROR", proc.stderr)
            self.assertIn("unknown role", proc.stderr)

    def test_legacy(self):
        proc = self.run_orch("config")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout), full_config())

    def test_config_position(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        selected = full_config()
        selected["roles"]["coordinator"] = {
            "agent": "position-agent",
            "model": "vendor/position-model",
            "effort": "xhigh",
        }
        path = self.write_json(os.path.join(self.tmp, "selected.json"), selected)
        expected = {
            "agent": "position-agent",
            "model": "vendor/position-model",
            "effort": "xhigh",
        }
        before = self.run_orch(
            "--config", path, "config", "--role", "coordinator", cwd=elsewhere
        )
        after = self.run_orch(
            "config", "--config", path, "--role", "coordinator", cwd=elsewhere
        )
        for proc in (before, after):
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout), expected)
        self.assertEqual(before.stdout, after.stdout)

    def test_no_launch(self):
        proc = self.run_orch("config", "--role", "coordinator")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.orca_calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".orch")))
        self.assertFalse(os.path.exists(self.state_path))
        self.assertEqual(sorted(os.listdir(self.repo)), [".agents"])


if __name__ == "__main__":
    unittest.main()
