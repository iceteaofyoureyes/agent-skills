#!/usr/bin/env python3
"""Focused tests for scripts/reconcile-skills.py.

The native Magpie web API is replaced by a small fake executable and by an
in-memory client. No test starts the real Magpie CLI.
"""

import contextlib
import copy
import importlib.util
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock


HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(HERE)
SCRIPT = os.path.join(SKILL_DIR, "scripts", "reconcile-skills.py")

MODULE = None


def load_module():
    spec = importlib.util.spec_from_file_location("reconcile_skills", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setUpModule():
    global MODULE
    MODULE = load_module()


def base_library():
    return {
        "agents": [
            {"id": "alpha", "skills": "/home/alpha/skills"},
            {"id": "beta", "skills": "/home/beta/skills"},
            {"id": "future-agent", "skills": "/home/future/skills"},
            {"id": "pi", "skills": "/home/pi/skills"},
            {"id": "pi#default", "skills": "/home/pi-default/skills"},
            {"id": "excluded", "skills": "/home/excluded/skills"},
            {"id": "remote", "skills": "/home/remote/skills", "remote": True},
            {"id": "elsewhere", "skills": "/home/elsewhere/skills",
             "elsewhere": ["another-host"]},
            {"id": "gone", "skills": "/home/gone/skills", "gone": True},
            {"id": "unseen", "skills": "/home/unseen/skills", "unseen": True},
            {"id": "asleep", "skills": "/home/asleep/skills", "asleep": True},
            {"id": "hidden", "skills": "/home/hidden/skills"},
            {"id": "no-skills", "skills": False},
        ],
        "skills": [
            {"name": "code-review", "agents": ["claude#default"], "manual": False},
            {"name": "tdd", "agents": ["alpha"], "manual": True},
            {"name": "manual-skill", "agents": ["alpha"], "manual": True},
            {"name": "disabled-skill", "agents": ["alpha"], "offHere": True},
            {"name": "unassigned-skill", "agents": [], "manual": True},
        ],
        "servers": [],
    }


def base_state():
    return {"settings": {"agentsHidden": ["hidden"]}}


def base_policy_data():
    return {
        "version": "1.1",
        "primary_harnesses": ["obsolete-positive-list"],
        "portable_skills": [
            "code-review",
            "tdd",
            "manual-skill",
            "disabled-skill",
            "unassigned-skill",
        ],
        "excluded_agents": ["excluded", "pi"],
        "excluded_assignments": {"code-review": ["beta"]},
    }


class FakeClient:
    """In-memory stand-in for the native web client used by reconcile()."""

    def __init__(self, library, state=None):
        self._library = copy.deepcopy(library)
        self._original = copy.deepcopy(library)
        self._state = copy.deepcopy(state or {"settings": {}})
        self.posts = []
        self.post_errors = {}
        self.problems = []
        self.drop_new = False
        self.stale_final = False

    def library(self):
        if self.stale_final and self.posts:
            return copy.deepcopy(self._original)
        return copy.deepcopy(self._library)

    def state(self):
        return copy.deepcopy(self._state)

    def snapshot(self):
        return copy.deepcopy(self._library)

    def set_skill_agents(self, name, agents):
        self.posts.append((name, list(agents)))
        if name in self.post_errors:
            raise self.post_errors[name]
        if not self.drop_new:
            for skill in self._library["skills"]:
                if skill.get("name") == name:
                    skill["agents"] = list(agents)
                    break
        response = copy.deepcopy(self._library)
        response["result"] = (
            {"problems": copy.deepcopy(self.problems)} if self.problems else {}
        )
        return response


class ReconcileTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="reconcile-skills-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._policy_count = 0
        self.policy_path = self.write_policy(base_policy_data())

    def write_policy(self, data, name=None):
        self._policy_count += 1
        path = os.path.join(
            self.tmp, name or "policy-%d.json" % self._policy_count
        )
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        return path

    def load_policy(self, data=None):
        return MODULE.load_policy(self.write_policy(data or base_policy_data()))

    def fake_web(self, library=None, state=None, mode="", out_path=None):
        """Write a fake magpie executable and the files it serves."""
        script = os.path.join(self.tmp, "fake-magpie")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(FAKE_WEB)
        os.chmod(script, 0o755)
        library_path = os.path.join(self.tmp, "library.json")
        state_path = os.path.join(self.tmp, "state.json")
        pid_path = os.path.join(self.tmp, "magpie.pid")
        with open(library_path, "w", encoding="utf-8") as handle:
            json.dump(library or base_library(), handle)
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump(state or base_state(), handle)
        env = {
            "FAKE_MAGPIE_LIBRARY": library_path,
            "FAKE_MAGPIE_STATE": state_path,
            "FAKE_MAGPIE_PID": pid_path,
            "FAKE_MAGPIE_MODE": mode,
        }
        if out_path:
            env["FAKE_MAGPIE_OUT"] = out_path
        return script, env, library_path, state_path, pid_path

    def assert_process_gone(self, pid_path):
        deadline = time.monotonic() + 2
        while not os.path.exists(pid_path) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(pid_path), "fake magpie did not start")
        with open(pid_path, encoding="utf-8") as handle:
            pid = int(handle.read().strip())
        if os.name == "nt":
            return
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


class PolicyTests(ReconcileTestCase):
    def test_primary_harnesses_is_ignored(self):
        policy = self.load_policy()
        self.assertEqual(
            policy.portable_skills,
            ("code-review", "tdd", "manual-skill", "disabled-skill",
             "unassigned-skill"),
        )
        self.assertEqual(policy.excluded_agents, frozenset({"excluded", "pi"}))
        self.assertEqual(
            policy.excluded_assignments["code-review"], frozenset({"beta"})
        )

    def test_invalid_policies_fail_clearly(self):
        cases = {
            "missing portable_skills": {},
            "not a list": {"portable_skills": "code-review"},
            "empty": {"portable_skills": []},
            "duplicate": {"portable_skills": ["code-review", "code-review"]},
            "bad excluded_agents": {
                "portable_skills": ["code-review"],
                "excluded_agents": "pi",
            },
            "bad excluded_assignments": {
                "portable_skills": ["code-review"],
                "excluded_assignments": [],
            },
            "bad per-skill list": {
                "portable_skills": ["code-review"],
                "excluded_assignments": {"code-review": "beta"},
            },
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(MODULE.ReconcileError):
                    MODULE.load_policy(self.write_policy(data))

    def test_missing_policy_file_fails_clearly(self):
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.load_policy(os.path.join(self.tmp, "absent.json"))
        self.assertIn("not found", str(caught.exception))


class DiscoveryTests(ReconcileTestCase):
    def test_future_agent_is_discovered_without_policy_change(self):
        client = FakeClient(base_library(), base_state())
        result = MODULE.reconcile(client, self.load_policy(), apply=False)
        self.assertIn("future-agent", result.discovered_agents)
        self.assertIn("future-agent", result.eligible_agents)
        self.assertEqual(
            result.eligible_agents, ("alpha", "beta", "future-agent")
        )

    def test_unsupported_remote_hidden_and_excluded_agents_are_skipped(self):
        client = FakeClient(base_library(), base_state())
        result = MODULE.reconcile(client, self.load_policy(), apply=False)
        skipped = dict(result.skipped_agents)
        self.assertEqual(skipped["no-skills"], "no skills capability")
        self.assertEqual(skipped["remote"], "remote")
        self.assertEqual(skipped["elsewhere"], "elsewhere")
        self.assertEqual(skipped["gone"], "gone")
        self.assertEqual(skipped["unseen"], "unseen")
        self.assertEqual(skipped["asleep"], "asleep")
        self.assertEqual(skipped["hidden"], "hidden")
        self.assertEqual(skipped["excluded"], "excluded")
        self.assertEqual(skipped["pi"], "excluded")

    def test_family_exclusion_matches_profiles_but_not_prefixes(self):
        library = {
            "agents": [
                {"id": "alpha", "skills": "/a"},
                {"id": "pi", "skills": "/p"},
                {"id": "pi#default", "skills": "/p"},
                {"id": "pilot", "skills": "/p"},
            ],
            "skills": [{"name": "code-review", "agents": ["alpha"]}],
        }
        policy = MODULE.load_policy(
            self.write_policy(
                {
                    "portable_skills": ["code-review"],
                    "excluded_agents": ["pi"],
                }
            )
        )
        eligible, skipped = MODULE.eligible_agents(
            library, {"settings": {}}, policy
        )
        self.assertEqual(eligible, ("alpha", "pilot"))
        self.assertIn(("pi", "excluded"), skipped)
        self.assertIn(("pi#default", "excluded"), skipped)

    def test_per_skill_exclusions_only_affect_that_skill(self):
        policy = self.load_policy()
        changes, _ = MODULE.plan_changes(
            base_library(), policy, ("alpha", "beta", "future-agent")
        )
        by_name = {change.name: change for change in changes}
        self.assertNotIn("beta", by_name["code-review"].additions)
        self.assertIn("beta", by_name["tdd"].additions)


class PlanningTests(ReconcileTestCase):
    def test_dry_run_plans_but_never_posts(self):
        client = FakeClient(base_library(), base_state())
        result = MODULE.reconcile(client, self.load_policy(), apply=False)
        self.assertEqual(client.posts, [])
        self.assertEqual(result.applied, 0)
        self.assertEqual(result.added, 0)
        self.assertEqual(
            [change.name for change in result.planned],
            ["code-review", "tdd", "manual-skill"],
        )

    def test_offhere_and_fully_unassigned_skills_are_skipped(self):
        changes, skipped = MODULE.plan_changes(
            base_library(), self.load_policy(), ("alpha", "beta", "future-agent")
        )
        self.assertNotIn("disabled-skill", [change.name for change in changes])
        self.assertNotIn("unassigned-skill", [change.name for change in changes])
        self.assertIn(("disabled-skill", "offHere"), skipped)
        self.assertIn(("unassigned-skill", "unassigned"), skipped)

    def test_manual_skill_keeps_existing_assignment_and_metadata(self):
        changes, _ = MODULE.plan_changes(
            base_library(), self.load_policy(), ("alpha", "beta", "future-agent")
        )
        by_name = {change.name: change for change in changes}
        self.assertTrue(by_name["tdd"].manual)
        self.assertIn("alpha", by_name["tdd"].existing)
        self.assertEqual(
            by_name["tdd"].desired,
            ("alpha", "beta", "future-agent"),
        )

    def test_missing_baseline_skill_fails_before_any_write(self):
        data = base_policy_data()
        data["portable_skills"].append("absent-skill")
        client = FakeClient(base_library(), base_state())
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.reconcile(
                client, MODULE.load_policy(self.write_policy(data)), apply=True
            )
        self.assertIn("absent-skill", str(caught.exception))
        self.assertEqual(client.posts, [])


class ApplyTests(ReconcileTestCase):
    def test_apply_is_additive_and_preserves_existing_assignments(self):
        client = FakeClient(base_library(), base_state())
        result = MODULE.reconcile(client, self.load_policy(), apply=True)
        self.assertEqual(
            [name for name, _ in client.posts],
            ["code-review", "tdd", "manual-skill"],
        )
        self.assertEqual(result.applied, 3)
        self.assertEqual(result.added, 6)

        skills = {
            skill["name"]: skill for skill in client.snapshot()["skills"]
        }
        self.assertEqual(
            skills["code-review"]["agents"],
            ["claude#default", "alpha", "future-agent"],
        )
        self.assertIn("beta", skills["tdd"]["agents"])
        self.assertTrue(skills["tdd"]["manual"])
        self.assertTrue(skills["manual-skill"]["manual"])
        self.assertEqual(skills["disabled-skill"]["agents"], ["alpha"])
        self.assertEqual(skills["unassigned-skill"]["agents"], [])

    def test_second_apply_makes_zero_assignment_posts(self):
        client = FakeClient(base_library(), base_state())
        policy = self.load_policy()
        MODULE.reconcile(client, policy, apply=True)
        posts_after_first = list(client.posts)
        result = MODULE.reconcile(client, policy, apply=True)
        self.assertEqual(client.posts, posts_after_first)
        self.assertEqual(result.planned, ())
        self.assertEqual(result.applied, 0)
        self.assertEqual(result.added, 0)

    def test_mutation_failure_is_not_success(self):
        client = FakeClient(base_library(), base_state())
        client.post_errors["code-review"] = RuntimeError("simulated write failure")
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.reconcile(client, self.load_policy(), apply=True)
        self.assertIn("code-review", str(caught.exception))
        self.assertIn("RuntimeError", str(caught.exception))
        self.assertNotIn("simulated write failure", str(caught.exception))

    def test_reported_problems_are_not_success(self):
        client = FakeClient(base_library(), base_state())
        client.problems = [
            {"what": "skill:code-review", "agent": "alpha", "why": "simulated"}
        ]
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.reconcile(client, self.load_policy(), apply=True)
        self.assertIn("problem", str(caught.exception))

    def test_unsuccessful_write_in_response_is_detected(self):
        client = FakeClient(base_library(), base_state())
        client.drop_new = True
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.reconcile(client, self.load_policy(), apply=True)
        self.assertIn("did not persist", str(caught.exception))

    def test_unsuccessful_write_in_final_reread_is_detected(self):
        client = FakeClient(base_library(), base_state())
        client.stale_final = True
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.reconcile(client, self.load_policy(), apply=True)
        self.assertIn("did not persist", str(caught.exception))


class SchemaTests(ReconcileTestCase):
    def test_incompatible_library_schemas_fail_clearly(self):
        cases = {
            "missing skills": {"agents": [], "skills": {}},
            "missing agents": {"agents": {}, "skills": []},
            "agent without id": {"agents": [{"skills": "/a"}], "skills": []},
            "skill without name": {"agents": [], "skills": [{"agents": []}]},
            "skill agents not a list": {
                "agents": [],
                "skills": [{"name": "code-review", "agents": "alpha"}],
            },
        }
        policy = self.load_policy()
        for label, library in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(MODULE.ReconcileError):
                    MODULE.reconcile(FakeClient(library), policy, apply=False)

    def test_incompatible_state_schema_fails_clearly(self):
        with self.assertRaises(MODULE.ReconcileError) as caught:
            MODULE.reconcile(
                FakeClient(
                    base_library(), {"settings": {"agentsHidden": "hidden"}}
                ),
                self.load_policy(),
                apply=False,
            )
        self.assertIn("agentsHidden", str(caught.exception))


class WebProcessTests(ReconcileTestCase):
    def test_owned_process_is_cleaned_up_and_key_is_not_emitted(self):
        script, env, _, _, pid_path = self.fake_web()
        stdout, stderr = io.StringIO(), io.StringIO()
        fixed_key = "FIXED_KEY_1234567890"
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(
                MODULE.secrets, "token_urlsafe", return_value=fixed_key
            ):
                with contextlib.redirect_stdout(stdout), \
                        contextlib.redirect_stderr(stderr):
                    with MODULE.MagpieWeb(script, startup_timeout=10) as web:
                        log_path = web._log_path
                        self.assertTrue(os.path.exists(log_path))
                        self.assertIn("alpha", [
                            agent["id"] for agent in web.library()["agents"]
                        ])
                        self.assertEqual(
                            web.state()["settings"]["agentsHidden"], ["hidden"]
                        )
                        response = web.set_skill_agents(
                            "code-review", ["alpha", "beta"]
                        )
                        self.assertIn(
                            "beta",
                            next(
                                skill["agents"]
                                for skill in response["skills"]
                                if skill["name"] == "code-review"
                            ),
                        )
        output = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(fixed_key, output)
        self.assertFalse(os.path.exists(log_path))
        self.assertIsNone(web.process)
        self.assert_process_gone(pid_path)

    def test_startup_timeout_cleans_up_the_process(self):
        script, env, _, _, pid_path = self.fake_web(mode="sleep")
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(MODULE, "STARTUP_TIMEOUT", 0.5):
                started = time.monotonic()
                with self.assertRaises(MODULE.ReconcileError) as caught:
                    with MODULE.MagpieWeb(script):
                        pass
                self.assertLess(time.monotonic() - started, 5)
        self.assertIn("did not become ready", str(caught.exception))
        self.assert_process_gone(pid_path)

    def test_cli_exit_before_ready_is_reported_without_logs(self):
        script, env, _, _, _ = self.fake_web(mode="exit3")
        fixed_key = "FIXED_KEY_1234567890"
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(
                MODULE.secrets, "token_urlsafe", return_value=fixed_key
            ):
                with contextlib.redirect_stderr(stderr):
                    with self.assertRaises(MODULE.ReconcileError) as caught:
                        with MODULE.MagpieWeb(script):
                            pass
        message = str(caught.exception)
        self.assertIn("exit code 3", message)
        self.assertNotIn(fixed_key, message)
        self.assertNotIn(fixed_key, stderr.getvalue())

    def test_unavailable_cli_fails_before_starting(self):
        with self.assertRaises(MODULE.ReconcileError) as caught:
            with MODULE.MagpieWeb(os.path.join(self.tmp, "absent-magpie")):
                pass
        self.assertIn("not found", str(caught.exception))


class CommandTests(ReconcileTestCase):
    def test_cli_defaults_to_dry_run_and_makes_no_writes(self):
        out_path = os.path.join(self.tmp, "updated-library.json")
        script, env, _, _, _ = self.fake_web(out_path=out_path)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env):
            with contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                code = MODULE.main(
                    ["--policy", self.policy_path, "--magpie", script]
                )
        self.assertEqual(code, 0)
        self.assertIn("Dry run", stdout.getvalue())
        self.assertFalse(os.path.exists(out_path))
        self.assertEqual(stderr.getvalue(), "")

    def test_cli_apply_then_repeat_uses_no_writes(self):
        out_path = os.path.join(self.tmp, "updated-library.json")
        script, env, _, _, _ = self.fake_web(out_path=out_path)
        fixed_key = "FIXED_KEY_1234567890"
        stdout_one, stderr_one = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(
                MODULE.secrets, "token_urlsafe", return_value=fixed_key
            ):
                with contextlib.redirect_stdout(stdout_one), \
                        contextlib.redirect_stderr(stderr_one):
                    first = MODULE.main(
                        [
                            "--policy",
                            self.policy_path,
                            "--magpie",
                            script,
                            "--apply",
                        ]
                    )
        self.assertEqual(first, 0)
        self.assertIn("Applied", stdout_one.getvalue())
        self.assertNotIn(fixed_key, stdout_one.getvalue() + stderr_one.getvalue())
        with open(out_path, encoding="utf-8") as handle:
            updated = json.load(handle)
        code_review = next(
            skill for skill in updated["skills"]
            if skill["name"] == "code-review"
        )
        self.assertIn("alpha", code_review["agents"])

        env["FAKE_MAGPIE_LIBRARY"] = out_path
        env["FAKE_MAGPIE_OUT"] = out_path
        stdout_two, stderr_two = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(
                MODULE.secrets, "token_urlsafe", return_value=fixed_key
            ):
                with contextlib.redirect_stdout(stdout_two), \
                        contextlib.redirect_stderr(stderr_two):
                    second = MODULE.main(
                        [
                            "--policy",
                            self.policy_path,
                            "--magpie",
                            script,
                            "--apply",
                        ]
                    )
        self.assertEqual(second, 0)
        self.assertIn("No changes", stdout_two.getvalue())
        self.assertNotIn(fixed_key, stdout_two.getvalue() + stderr_two.getvalue())


FAKE_WEB = r'''#!/usr/bin/env python3
"""Fake magpie web server for reconcile-skills tests. Never the real CLI."""
import http.server
import json
import os
import sys
import time
import urllib.parse


def main():
    args = sys.argv[1:]
    addr = None
    i = 0
    while i < len(args):
        if args[i] == "--addr" and i + 1 < len(args):
            addr = args[i + 1]
            i += 2
        else:
            i += 1
    if not addr:
        return 2
    key = os.environ.get("MAGPIE_WEB_KEY")
    if not key:
        return 2
    pid_path = os.environ.get("FAKE_MAGPIE_PID")
    if pid_path:
        with open(pid_path, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    mode = os.environ.get("FAKE_MAGPIE_MODE", "")
    print("http://%s/?k=%s" % (addr, key), flush=True)
    if mode == "exit3":
        return 3
    if mode == "sleep":
        time.sleep(60)
        return 0

    with open(os.environ["FAKE_MAGPIE_LIBRARY"], encoding="utf-8") as handle:
        library = json.load(handle)
    with open(os.environ["FAKE_MAGPIE_STATE"], encoding="utf-8") as handle:
        state = json.load(handle)
    original = json.loads(json.dumps(library))
    posted = [False]
    host, port = addr.rsplit(":", 1)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_json(self, value, code=200, headers=None):
            body = json.dumps(value).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def authed(self):
            return ("magpie_auth=" + key) in self.headers.get("Cookie", "")

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                query = urllib.parse.parse_qs(parsed.query)
                if query.get("k", [""])[0] != key:
                    self.send_json({"error": "bad key"}, 403)
                    return
                body = b"<html>ok</html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header(
                    "Set-Cookie", "magpie_auth=%s; Path=/; HttpOnly" % key
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if not self.authed():
                self.send_json({"error": "unauthorized"}, 403)
                return
            if parsed.path == "/api/library":
                if mode == "stale" and posted[0]:
                    self.send_json(original)
                else:
                    self.send_json(library)
                return
            if parsed.path == "/api/state":
                self.send_json(state)
                return
            self.send_json({"error": "not found"}, 404)

        def do_POST(self):
            if not self.authed():
                self.send_json({"error": "unauthorized"}, 403)
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/library/skills/agents":
                self.send_json({"error": "not found"}, 404)
                return
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            name = payload.get("name")
            agents = payload.get("agents")
            if not isinstance(name, str) or not isinstance(agents, list):
                self.send_json({"error": "bad request"}, 400)
                return
            posted[0] = True
            if mode != "drop":
                for skill in library.get("skills", []):
                    if skill.get("name") == name:
                        skill["agents"] = list(agents)
                        break
            out_path = os.environ.get("FAKE_MAGPIE_OUT")
            if out_path and mode != "drop":
                with open(out_path, "w", encoding="utf-8") as handle:
                    json.dump(library, handle)
            response = json.loads(json.dumps(library))
            response["result"] = {}
            if mode == "problems":
                response["result"]["problems"] = [
                    {"what": "skill:" + name, "agent": "alpha",
                     "why": "simulated distribution problem"}
                ]
            self.send_json(response)

    http.server.ThreadingHTTPServer((host, int(port)), Handler).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
'''


if __name__ == "__main__":
    unittest.main()
