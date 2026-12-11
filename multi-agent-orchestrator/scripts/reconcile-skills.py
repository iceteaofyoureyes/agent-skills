#!/usr/bin/env python3
"""Reconcile Magpie's portable professional skills onto detected agents.

The native CLI's human-readable inventory is not machine-readable, so this
command starts a short-lived local Magpie web process, reads the same
``/api/library`` and ``/api/state`` endpoints the Library page uses, and
(only with ``--apply``) posts additive assignment unions to
``/api/library/skills/agents``.

The policy names the portable baseline and explicit exclusions; it never
names a positive set of harnesses. Any local agent Magpie detects with a
skills capability is eligible, so a future compatible agent needs no policy
or documentation change. Existing assignments, including cross-host IDs, are
preserved. Skills that are locally disabled or fully unassigned are skipped,
never activated. No MCP, instructions, provider, permission or sync setting
is touched.

Usage:
    python3 reconcile-skills.py [--apply] [--policy PATH] [--magpie PATH]

Without ``--apply`` the command is a dry run and makes no assignment POSTs.
"""

import argparse
import dataclasses
import http.cookiejar
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


STARTUP_TIMEOUT = 20.0
REQUEST_TIMEOUT = 30.0
STOP_TIMEOUT = 5.0
SKILLS_AGENTS_PATH = "/api/library/skills/agents"


class ReconcileError(Exception):
    """A user-facing failure that must not leak secrets or raw native logs."""


@dataclasses.dataclass(frozen=True)
class Policy:
    portable_skills: tuple
    excluded_agents: frozenset
    excluded_assignments: dict


@dataclasses.dataclass(frozen=True)
class Change:
    name: str
    existing: tuple
    desired: tuple
    manual: bool

    @property
    def additions(self):
        return tuple(agent for agent in self.desired if agent not in self.existing)


@dataclasses.dataclass
class ReconcileResult:
    discovered_agents: tuple
    eligible_agents: tuple
    skipped_agents: tuple
    planned: tuple
    skipped_skills: tuple
    applied: int = 0
    added: int = 0


def default_policy_path():
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "references",
        "harness-assignments.json",
    )


def _clean_string(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ReconcileError(
            "invalid policy: %s must contain non-empty strings" % label
        )
    return value.strip()


def _string_list(value, label):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ReconcileError("invalid policy: %s must be a list" % label)
    return [_clean_string(item, label) for item in value]


def load_policy(path):
    """Load and validate the portable-skill policy. Positive harness lists are ignored."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise ReconcileError("policy file not found: %s" % path) from None
    except json.JSONDecodeError as exc:
        raise ReconcileError(
            "invalid policy JSON at %s: line %d column %d"
            % (path, exc.lineno, exc.colno)
        ) from None
    except OSError as exc:
        raise ReconcileError(
            "cannot read policy %s: %s" % (path, exc.strerror or exc)
        ) from None
    if not isinstance(data, dict):
        raise ReconcileError("invalid policy: top level must be an object")

    raw_skills = data.get("portable_skills")
    if not isinstance(raw_skills, list) or not raw_skills:
        raise ReconcileError(
            "invalid policy: portable_skills must be a non-empty list"
        )
    portable = [_clean_string(item, "portable_skills") for item in raw_skills]
    if len(set(portable)) != len(portable):
        raise ReconcileError("invalid policy: portable_skills contains duplicates")

    excluded_agents = frozenset(
        _string_list(data.get("excluded_agents"), "excluded_agents")
    )

    raw_assignments = data.get("excluded_assignments")
    if raw_assignments is None:
        raw_assignments = {}
    if not isinstance(raw_assignments, dict):
        raise ReconcileError(
            "invalid policy: excluded_assignments must be an object"
        )
    excluded_assignments = {}
    for skill, agents in raw_assignments.items():
        skill = _clean_string(skill, "excluded_assignments keys")
        excluded_assignments[skill] = frozenset(
            _string_list(
                agents, "excluded_assignments.%s" % skill
            )
        )

    return Policy(
        portable_skills=tuple(portable),
        excluded_agents=excluded_agents,
        excluded_assignments=excluded_assignments,
    )


def resolve_magpie(value=None):
    """Resolve an explicit path or a name on PATH to an executable."""
    candidate = value or "magpie"
    if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return candidate
    found = shutil.which(candidate)
    if found:
        return found
    if value:
        raise ReconcileError(
            "Magpie CLI not found or not executable: %s" % value
        )
    raise ReconcileError(
        "Magpie CLI not found on PATH; pass --magpie <path>"
    )


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


class MagpieWeb:
    """Own one temporary ``magpie web`` child process and its private log."""

    def __init__(self, magpie_path, startup_timeout=None):
        self.magpie_path = magpie_path
        self.startup_timeout = (
            STARTUP_TIMEOUT if startup_timeout is None else startup_timeout
        )
        self.process = None
        self.key = None
        self.base = None
        self._opener = None
        self._log_handle = None
        self._log_path = None

    def __enter__(self):
        if not (
            self.magpie_path
            and os.path.isfile(self.magpie_path)
            and os.access(self.magpie_path, os.X_OK)
        ):
            raise ReconcileError(
                "Magpie CLI not found or not executable: %s"
                % (self.magpie_path or "(none)")
            )

        port = _free_port()
        self.key = secrets.token_urlsafe(32)
        self.base = "http://127.0.0.1:%d" % port
        env = os.environ.copy()
        env["MAGPIE_WEB_KEY"] = self.key

        fd, log_path = tempfile.mkstemp(
            prefix="reconcile-skills-", suffix=".log"
        )
        self._log_path = log_path
        os.chmod(log_path, 0o600)
        self._log_handle = os.fdopen(fd, "wb")
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

        kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": self._log_handle,
            "stderr": subprocess.STDOUT,
            "env": env,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        try:
            self.process = subprocess.Popen(
                [
                    self.magpie_path,
                    "web",
                    "--no-open",
                    "--addr",
                    "127.0.0.1:%d" % port,
                ],
                **kwargs
            )
        except OSError as exc:
            self._stop()
            raise ReconcileError(
                "cannot start Magpie web: %s" % (exc.strerror or exc)
            ) from None

        try:
            self._wait_ready()
        except BaseException:
            self._stop()
            raise
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._stop()
        return False

    def _wait_ready(self):
        deadline = time.monotonic() + float(self.startup_timeout)
        url = self.base + "/?k=" + urllib.parse.quote(self.key, safe="")
        while True:
            code = self.process.poll()
            if code is not None:
                raise ReconcileError(
                    "Magpie web exited before it was ready (exit code %s)"
                    % code
                )
            try:
                with self._opener.open(url, timeout=1.0) as response:
                    response.read(2048)
                return
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    raise ReconcileError(
                        "Magpie web rejected the temporary web key"
                    ) from None
            except (urllib.error.URLError, OSError, TimeoutError):
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        raise ReconcileError(
            "Magpie web did not become ready within %gs"
            % self.startup_timeout
        )

    def _request(self, path, method="GET", payload=None):
        if not self._opener or not self.base:
            raise ReconcileError("Magpie web is not running")
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        try:
            with self._opener.open(
                request, timeout=REQUEST_TIMEOUT
            ) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise ReconcileError(
                "Magpie API %s %s failed with HTTP %s"
                % (method, path, exc.code)
            ) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ReconcileError(
                "Magpie API %s %s failed: %s"
                % (method, path, type(exc).__name__)
            ) from None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ReconcileError(
                "Magpie API %s %s returned invalid JSON" % (method, path)
            ) from None

    def _get_object(self, path):
        value = self._request(path)
        if not isinstance(value, dict):
            raise ReconcileError(
                "Magpie API %s did not return an object" % path
            )
        return value

    def library(self):
        return self._get_object("/api/library")

    def state(self):
        return self._get_object("/api/state")

    def set_skill_agents(self, name, agents):
        if not isinstance(name, str) or not name:
            raise ReconcileError("skill name must be a non-empty string")
        if not isinstance(agents, list) or any(
            not isinstance(agent, str) or not agent for agent in agents
        ):
            raise ReconcileError(
                "agents for %s must be a list of non-empty strings" % name
            )
        return self._request(
            SKILLS_AGENTS_PATH,
            method="POST",
            payload={"name": name, "agents": list(agents)},
        )

    def _stop(self):
        process = self.process
        self.process = None
        if process is not None:
            try:
                if process.poll() is None:
                    if os.name == "nt":
                        process.terminate()
                    else:
                        try:
                            os.killpg(
                                os.getpgid(process.pid), signal.SIGTERM
                            )
                        except ProcessLookupError:
                            pass
                    try:
                        process.wait(timeout=STOP_TIMEOUT)
                    except subprocess.TimeoutExpired:
                        if os.name == "nt":
                            process.kill()
                        else:
                            try:
                                os.killpg(
                                    os.getpgid(process.pid), signal.SIGKILL
                                )
                            except ProcessLookupError:
                                pass
                        try:
                            process.wait(timeout=STOP_TIMEOUT)
                        except subprocess.TimeoutExpired:
                            pass
                else:
                    try:
                        process.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                self.process = None

        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None
        if self._log_path:
            try:
                os.unlink(self._log_path)
            except OSError:
                pass
            self._log_path = None
        self.key = None
        self.base = None
        self._opener = None


def _validate_library(library):
    if not isinstance(library, dict):
        raise ReconcileError(
            "incompatible Magpie /api/library schema: top level is not an object"
        )
    agents = library.get("agents")
    skills = library.get("skills")
    if not isinstance(agents, list) or not isinstance(skills, list):
        raise ReconcileError(
            "incompatible Magpie /api/library schema: agents and skills must be lists"
        )

    seen_agents = set()
    for index, agent in enumerate(agents):
        if not isinstance(agent, dict):
            raise ReconcileError(
                "incompatible Magpie /api/library schema: agent %d is not an object"
                % index
            )
        agent_id = agent.get("id")
        if not isinstance(agent_id, str) or not agent_id:
            raise ReconcileError(
                "incompatible Magpie /api/library schema: agent %d has no id"
                % index
            )
        if agent_id in seen_agents:
            raise ReconcileError(
                "incompatible Magpie /api/library schema: duplicate agent id %s"
                % agent_id
            )
        seen_agents.add(agent_id)

    seen_skills = set()
    for index, skill in enumerate(skills):
        if not isinstance(skill, dict):
            raise ReconcileError(
                "incompatible Magpie /api/library schema: skill %d is not an object"
                % index
            )
        name = skill.get("name")
        if not isinstance(name, str) or not name:
            raise ReconcileError(
                "incompatible Magpie /api/library schema: skill %d has no name"
                % index
            )
        if name in seen_skills:
            raise ReconcileError(
                "incompatible Magpie /api/library schema: duplicate skill name %s"
                % name
            )
        seen_skills.add(name)
        assigned = skill.get("agents", [])
        if assigned is None:
            assigned = []
        if not isinstance(assigned, list) or any(
            not isinstance(agent, str) or not agent for agent in assigned
        ):
            raise ReconcileError(
                "incompatible Magpie /api/library schema: agents for skill %s is not a list of strings"
                % name
            )


def _validate_state(state):
    if not isinstance(state, dict):
        raise ReconcileError(
            "incompatible Magpie /api/state schema: top level is not an object"
        )
    settings = state.get("settings", {})
    if settings is None:
        settings = {}
    if not isinstance(settings, dict):
        raise ReconcileError(
            "incompatible Magpie /api/state schema: settings is not an object"
        )
    hidden = settings.get("agentsHidden", [])
    if hidden is None:
        hidden = []
    if not isinstance(hidden, list) or any(
        not isinstance(agent, str) or not agent for agent in hidden
    ):
        raise ReconcileError(
            "incompatible Magpie /api/state schema: settings.agentsHidden is not a list of strings"
        )


def _matches(exclusion, agent_id):
    """An exact id, or a family id applying to its ``#`` profiles."""
    if agent_id == exclusion:
        return True
    return "#" not in exclusion and agent_id.startswith(exclusion + "#")


def _excluded(agent_id, exclusions):
    return any(_matches(exclusion, agent_id) for exclusion in exclusions)


def eligible_agents(library, state, policy):
    """Return local skills-capable agents and the reason each other agent is skipped."""
    hidden = set(
        (state.get("settings") or {}).get("agentsHidden") or []
    )
    eligible = []
    skipped = []
    seen = set()
    for agent in library["agents"]:
        agent_id = agent["id"]
        if agent_id in seen:
            continue
        seen.add(agent_id)
        reason = None
        if not agent.get("skills"):
            reason = "no skills capability"
        elif agent.get("gone"):
            reason = "gone"
        elif agent.get("unseen"):
            reason = "unseen"
        elif agent.get("remote"):
            reason = "remote"
        elif agent.get("elsewhere"):
            reason = "elsewhere"
        elif agent.get("asleep"):
            reason = "asleep"
        elif agent_id in hidden:
            reason = "hidden"
        elif _excluded(agent_id, policy.excluded_agents):
            reason = "excluded"
        if reason:
            skipped.append((agent_id, reason))
        else:
            eligible.append(agent_id)
    return tuple(eligible), tuple(skipped)


def _skills_by_name(library):
    return {skill["name"]: skill for skill in library["skills"]}


def plan_changes(library, policy, eligible):
    """Compute additive assignment unions without writing anything."""
    skills = _skills_by_name(library)
    missing = [
        name for name in policy.portable_skills if name not in skills
    ]
    if missing:
        raise ReconcileError(
            "missing baseline skill(s) in Magpie Library: %s"
            % ", ".join(missing)
        )

    changes = []
    skipped = []
    for name in policy.portable_skills:
        skill = skills[name]
        if skill.get("offHere"):
            skipped.append((name, "offHere"))
            continue
        if skill.get("gone"):
            skipped.append((name, "gone"))
            continue
        existing = tuple(skill.get("agents") or [])
        if not existing:
            skipped.append((name, "unassigned"))
            continue
        exclusions = set(policy.excluded_agents)
        exclusions.update(policy.excluded_assignments.get(name, ()))
        additions = tuple(
            agent
            for agent in eligible
            if agent not in existing
            and not _excluded(agent, exclusions)
        )
        if not additions:
            continue
        changes.append(
            Change(
                name=name,
                existing=existing,
                desired=existing + additions,
                manual=bool(skill.get("manual")),
            )
        )
    return tuple(changes), tuple(skipped)


def _library_from_response(response):
    if (
        isinstance(response.get("agents"), list)
        and isinstance(response.get("skills"), list)
    ):
        return response
    nested = response.get("library")
    if (
        isinstance(nested, dict)
        and isinstance(nested.get("agents"), list)
        and isinstance(nested.get("skills"), list)
    ):
        return nested
    return None


def _problems_from_response(response):
    result = response.get("result")
    if isinstance(result, dict) and "problems" in result:
        problems = result.get("problems")
    elif "problems" in response:
        problems = response.get("problems")
    else:
        return []
    if problems is None:
        return []
    if not isinstance(problems, list):
        raise ReconcileError(
            "Magpie returned invalid result.problems"
        )
    return problems


def _format_problems(problems):
    pieces = []
    for item in problems[:5]:
        if isinstance(item, dict):
            text = " ".join(
                str(item[key])
                for key in ("agent",)
                if item.get(key)
            )
            if not text:
                text = "details withheld"
        else:
            text = "details withheld"
        pieces.append(text)
    if len(problems) > 5:
        pieces.append("and %d more" % (len(problems) - 5))
    return "; ".join(pieces)


def _check_change(library, change):
    skill = next(
        (
            item
            for item in library["skills"]
            if item["name"] == change.name
        ),
        None,
    )
    if skill is None:
        raise ReconcileError(
            "%s is no longer present in the Magpie Library" % change.name
        )
    assigned = skill.get("agents") or []
    removed = [
        agent for agent in change.existing if agent not in assigned
    ]
    if removed:
        raise ReconcileError(
            "%s: Magpie removed existing assignment(s): %s"
            % (change.name, ", ".join(removed))
        )
    missing = [
        agent for agent in change.additions if agent not in assigned
    ]
    if missing:
        raise ReconcileError(
            "%s: Magpie did not persist new assignment(s): %s"
            % (change.name, ", ".join(missing))
        )
    if bool(skill.get("manual")) != change.manual:
        raise ReconcileError(
            "%s: Magpie changed the explicit-only metadata" % change.name
        )


def reconcile(client, policy, apply=False):
    """Read the native Library, plan, and optionally write additive assignments."""
    library = client.library()
    state = client.state()
    _validate_library(library)
    _validate_state(state)

    discovered = tuple(agent["id"] for agent in library["agents"])
    eligible, skipped_agents = eligible_agents(library, state, policy)
    changes, skipped_skills = plan_changes(library, policy, eligible)

    result = ReconcileResult(
        discovered_agents=discovered,
        eligible_agents=eligible,
        skipped_agents=skipped_agents,
        planned=changes,
        skipped_skills=skipped_skills,
    )
    if not apply or not changes:
        return result

    for change in changes:
        try:
            response = client.set_skill_agents(
                change.name, list(change.desired)
            )
        except ReconcileError:
            raise
        except Exception as exc:
            raise ReconcileError(
                "failed to update %s: %s" % (change.name, type(exc).__name__)
            ) from None
        if not isinstance(response, dict):
            raise ReconcileError(
                "Magpie returned an invalid response for %s" % change.name
            )

        problems = _problems_from_response(response)
        refreshed = _library_from_response(response)
        if refreshed is None:
            refreshed = client.library()
        _validate_library(refreshed)
        if problems:
            raise ReconcileError(
                "Magpie reported assignment problem(s) for %s: %s"
                % (change.name, _format_problems(problems))
            )
        _check_change(refreshed, change)

    # Acceptance: read the native Library again rather than trusting the POST
    # response or assuming an unsuccessful write succeeded.
    final = client.library()
    _validate_library(final)
    for change in changes:
        _check_change(final, change)

    result.applied = len(changes)
    result.added = sum(len(change.additions) for change in changes)
    return result


def print_report(result, policy, policy_path, apply):
    print("Policy: %s" % policy_path)
    print(
        "Discovered agents (%d): %s"
        % (
            len(result.discovered_agents),
            ", ".join(result.discovered_agents) or "(none)",
        )
    )
    print(
        "Eligible agents (%d): %s"
        % (
            len(result.eligible_agents),
            ", ".join(result.eligible_agents) or "(none)",
        )
    )
    if result.skipped_agents:
        print("Skipped agents:")
        for agent_id, reason in result.skipped_agents:
            print("  %s: %s" % (agent_id, reason))
    print("Baseline skills: %d" % len(policy.portable_skills))
    unchanged = (
        len(policy.portable_skills)
        - len(result.planned)
        - len(result.skipped_skills)
    )
    print("Unchanged baseline skills: %d" % unchanged)
    if result.planned:
        print(
            "Planned skill changes: %d (%d assignment(s))"
            % (
                len(result.planned),
                sum(len(change.additions) for change in result.planned),
            )
        )
        for change in result.planned:
            marker = " (manual)" if change.manual else ""
            print(
                "  %s%s: +%s"
                % (change.name, marker, ", ".join(change.additions))
            )
    else:
        print("Planned skill changes: 0")
    if result.skipped_skills:
        print("Skipped baseline skills:")
        for name, reason in result.skipped_skills:
            print("  %s: %s" % (name, reason))
    if not result.planned:
        print("No changes needed; no assignment POSTs made.")
    elif apply:
        print(
            "Applied: %d skill(s), %d assignment(s) added."
            % (result.applied, result.added)
        )
    else:
        print(
            "Dry run: %d skill(s) would change; no assignment POSTs made."
            % len(result.planned)
        )
    print(
        "Assignments are explicit per agent; no automatic inheritance is assumed."
    )


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Reconcile Magpie's portable professional skills onto every "
            "local skills-capable agent. Dry run by default."
        )
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write additive assignment unions to the native Library",
    )
    parser.add_argument(
        "--policy",
        default=default_policy_path(),
        metavar="PATH",
        help="portable-skill policy JSON (default: references/harness-assignments.json)",
    )
    parser.add_argument(
        "--magpie",
        default=None,
        metavar="PATH",
        help="Magpie CLI path or name (default: found on PATH)",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        policy = load_policy(args.policy)
        magpie = resolve_magpie(args.magpie)
        with MagpieWeb(magpie) as client:
            result = reconcile(client, policy, apply=args.apply)
        print_report(result, policy, args.policy, args.apply)
        return 0
    except ReconcileError as exc:
        print("reconcile-skills: error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("reconcile-skills: interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(
            "reconcile-skills: error: %s" % type(exc).__name__,
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
