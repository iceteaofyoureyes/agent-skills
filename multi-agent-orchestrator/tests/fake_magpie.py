#!/usr/bin/env python3
"""Magpie stub for tests, selected with ``ORCH_MAGPIE_BIN``.

- ``library`` prints ``FAKE_MAGPIE_LIBRARY`` (a file) or a built-in inventory.
- ``library project skills <dir>`` prints ``FAKE_MAGPIE_PROJECT`` or exits 1.
- ``FAKE_MAGPIE_FAIL`` non-empty: every call exits 1.
"""
import os
import sys

DEFAULT = """Instructions
  55 lines → codex, opencode, dsh, claude#default
Skills
  code-review → claude, claude#default, codex
  receiving-code-review → claude, claude#default, codex, dsh, opencode
  systematic-debugging → claude, claude#default, codex, dsh, opencode, pi
  tdd → claude, claude#default, codex
  test-driven-development → claude, claude#default, codex, dsh, opencode, pi
  verification-before-completion → claude, claude#default, codex, dsh, opencode, pi
  teach → no agent
  kept in /nonexistent/library · magpie library help
"""


def emit(text):
    sys.stdout.buffer.write(text.encode("utf-8"))


def main():
    argv = sys.argv[1:]
    if os.environ.get("FAKE_MAGPIE_FAIL"):
        return 1
    if argv[:3] == ["library", "project", "skills"]:
        path = os.environ.get("FAKE_MAGPIE_PROJECT")
        if not path:
            emit("not a library project\n")
            return 1
        with open(path, encoding="utf-8") as handle:
            emit(handle.read())
        return 0
    if argv == ["library"]:
        path = os.environ.get("FAKE_MAGPIE_LIBRARY")
        if path:
            with open(path, encoding="utf-8") as handle:
                emit(handle.read())
        else:
            emit(DEFAULT)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
