#!/usr/bin/env python3
"""Executable Orca stub for tests.

Selected with ``ORCH_ORCA_BIN``. It records invocations, simulates
``worker-start`` and ``worker-show``, and persists the launch options of each
dispatch so a later ``worker-show`` reports the same values.

Environment:
- ``FAKE_ORCA_LOG``: append one JSON array per invocation.
- ``FAKE_ORCA_STATE``: JSON file used to remember dispatch launch options.
- ``FAKE_ORCA_DISPATCH_ID``: id returned by worker-start (default ``disp-1``).
- ``FAKE_ORCA_FAIL_START``: non-empty -> worker-start exits 2 with output.
- ``FAKE_ORCA_FAIL_SHOW``: non-empty -> worker-show exits 2 with output.
- ``FAKE_ORCA_EFFECTIVE_AGENT`` / ``FAKE_ORCA_EFFECTIVE_MODEL`` /
  ``FAKE_ORCA_EFFECTIVE_EFFORT``: override what worker-show reports.
- ``FAKE_ORCA_TRANSCRIPT``: JSON file with transcript messages for worker-read;
  unset -> worker-read exits 2.
"""

import json
import os
import sys


def option(argv, name, default=None):
    if name in argv:
        index = argv.index(name)
        if index + 1 < len(argv):
            return argv[index + 1]
    return default


def load_state(path):
    if not path:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path, state):
    if not path:
        return
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)
        handle.write("\n")


def main():
    argv = sys.argv[1:]

    log_path = os.environ.get("FAKE_ORCA_LOG")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")

    try:
        index = argv.index("orchestration")
        command = argv[index + 1]
    except (ValueError, IndexError):
        command = ""

    state_path = os.environ.get("FAKE_ORCA_STATE")
    state = load_state(state_path)

    if command == "worker-start":
        if os.environ.get("FAKE_ORCA_FAIL_START"):
            print("fake worker-start failed")
            print("fake worker-start stderr", file=sys.stderr)
            return 2
        dispatch_id = os.environ.get("FAKE_ORCA_DISPATCH_ID", "disp-1")
        effective = {
            "agent": os.environ.get("FAKE_ORCA_EFFECTIVE_AGENT")
            or option(argv, "--agent", "dsh"),
            "model": os.environ.get("FAKE_ORCA_EFFECTIVE_MODEL")
            if "FAKE_ORCA_EFFECTIVE_MODEL" in os.environ
            else option(argv, "--model"),
            "effort": os.environ.get("FAKE_ORCA_EFFECTIVE_EFFORT")
            if "FAKE_ORCA_EFFECTIVE_EFFORT" in os.environ
            else option(argv, "--effort"),
        }
        state[dispatch_id] = effective
        save_state(state_path, state)
        payload = {
            "dispatchId": dispatch_id,
            "taskId": os.environ.get("FAKE_ORCA_TASK_ID", "task-" + dispatch_id),
            "next": "wait-for-worker",
        }
        print(json.dumps(payload))
        return 0

    if command == "worker-read":
        path = os.environ.get("FAKE_ORCA_TRANSCRIPT")
        if not path:
            print("fake worker-read failed")
            return 2
        with open(path, "r", encoding="utf-8") as handle:
            messages = json.load(handle)
        payload = {
            "result": {
                "transcript": {
                    "messages": messages,
                    "nextCursor": None,
                    "limited": bool(os.environ.get("FAKE_ORCA_TRANSCRIPT_LIMITED")),
                }
            }
        }
        print(json.dumps(payload))
        return 0

    if command == "worker-show":
        if os.environ.get("FAKE_ORCA_FAIL_SHOW"):
            print("fake worker-show failed")
            print("fake worker-show stderr", file=sys.stderr)
            return 2
        dispatch_id = option(argv, "--dispatch", "")
        stored = state.get(dispatch_id, {})
        agent = os.environ.get(
            "FAKE_ORCA_EFFECTIVE_AGENT", stored.get("agent", "dsh")
        )
        model = (
            os.environ["FAKE_ORCA_EFFECTIVE_MODEL"]
            if "FAKE_ORCA_EFFECTIVE_MODEL" in os.environ
            else stored.get("model")
        )
        effort = (
            os.environ["FAKE_ORCA_EFFECTIVE_EFFORT"]
            if "FAKE_ORCA_EFFECTIVE_EFFORT" in os.environ
            else stored.get("effort")
        )
        payload = {
            "result": {
                "worker": {
                    "startOptions": {
                        "launch": {
                            "effective": {
                                "agent": agent,
                                "model": model,
                                "effort": effort,
                            }
                        }
                    }
                }
            }
        }
        print(json.dumps(payload))
        return 0

    print(json.dumps({}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
