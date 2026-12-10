#!/usr/bin/env python3
"""Report which models actually ran in a directory (read-only).

Sources, model fields only (never prints prompts, outputs or credentials):
- OpenCode: ~/.local/share/opencode/opencode.db (session_v2 + assistant messages)
- Codex:    ~/.codex/sessions/**/rollout-*.jsonl (session_meta.cwd, turn_context.model)
- Claude:   ~/.claude/projects/<encoded-dir>/*.jsonl (assistant message.model)

With --skills a,b each session also reports how often it loaded those skills:
only successful skill/read/print-file calls (orch.skill_load_hits), confirmed by
the log's own result record; failed calls, writes and path mentions do not
count. --tool and --marker bind the evidence to one harness and to the session
whose log contains the marker (orch.py passes the dispatch's Orca task id).
DeepSeek Harness logs are not readable here.

Usage: verify-models.py --dir <worktree> [--since <epoch>] [--skills a,b]
                        [--tool opencode|codex|claude] [--marker TEXT] [--json]
"""
import argparse
import collections
import glob
import json
import os
import re
import sqlite3
import sys

HOME = os.path.expanduser("~")
SKILLS = []
MARKER = None
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from orch import skill_load_hits  # noqa: E402  (one shared definition of a load)


def skill_hits(tool, inputs):
    return skill_load_hits(tool, inputs, SKILLS) if SKILLS else set()


def exit_ok(output):
    """Codex function_call_output: success only on an explicit zero exit."""
    if isinstance(output, str):
        try:
            data = json.loads(output)
        except ValueError:
            m = re.search(r"(?:exit code|exit_code)[:= ]+(-?\d+)", output, re.I)
            return bool(m) and m.group(1) == "0"
    else:
        data = output
    if isinstance(data, dict):
        meta = data.get("metadata") or {}
        code = meta.get("exit_code", data.get("exit_code"))
        return code == 0
    return False


def under(path, root):
    path, root = os.path.realpath(path or ""), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def opencode(root, since):
    db = os.path.join(HOME, ".local/share/opencode/opencode.db")
    out = []
    if not os.path.exists(db):
        return out
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        "select id, directory, time_created from session_v2 where time_created >= ?",
        (int(since * 1000),),
    ).fetchall()
    for sid, directory, created in rows:
        if not under(directory, root):
            continue
        if MARKER and not con.execute(
            "select 1 from session_message where session_id=? and data like ? limit 1",
            (sid, "%" + MARKER + "%"),
        ).fetchone():
            continue
        models = collections.Counter()
        skills = collections.Counter()
        if SKILLS:
            for (data,) in con.execute(
                "select data from session_part where session_id=? and type='tool'", (sid,)
            ):
                try:
                    part = json.loads(data)
                except ValueError:
                    continue
                state = part.get("state") or {}
                if state.get("status") != "completed":
                    continue
                for hit in skill_hits(part.get("name"), state.get("input")):
                    skills[hit] += 1
        for (data,) in con.execute(
            "select data from session_message where session_id=? and type='assistant'", (sid,)
        ):
            try:
                m = json.loads(data).get("model") or {}
            except ValueError:
                continue
            v = m.get("variant")
            models[f"{m.get('providerID')}/{m.get('id')}" + (f" effort={v}" if v else "")] += 1
        out.append({"tool": "opencode", "session": sid, "dir": directory,
                    "started": created // 1000, "models": dict(models),
                    "skills": dict(skills)})
    return out


def codex(root, since):
    out = []
    for f in glob.glob(os.path.join(HOME, ".codex/sessions/*/*/*/rollout-*.jsonl")):
        if os.path.getmtime(f) < since:
            continue
        cwd, models, skills = None, collections.Counter(), collections.Counter()
        pending, marked = {}, not MARKER
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not marked and MARKER in line:
                    marked = True
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                p = o.get("payload") or {}
                if SKILLS and o.get("type") == "response_item" and isinstance(p, dict):
                    kind = p.get("type")
                    if kind in ("function_call", "custom_tool_call"):
                        hits = skill_hits(p.get("name"), p.get("arguments") or p.get("input"))
                        if hits:
                            pending[p.get("call_id")] = hits
                    elif kind == "local_shell_call":
                        hits = skill_hits("shell", (p.get("action") or {}))
                        if hits:
                            pending[p.get("call_id")] = hits
                    elif kind in ("function_call_output", "custom_tool_call_output"):
                        hits = pending.pop(p.get("call_id"), None)
                        if hits and exit_ok(p.get("output")):
                            for hit in hits:
                                skills[hit] += 1
                if o.get("type") == "session_meta":
                    cwd = p.get("cwd")
                elif o.get("type") == "turn_context":
                    cwd = cwd or p.get("cwd")
                    models[f"{p.get('model')} effort={p.get('effort')} "
                           f"approval={p.get('approval_policy')} "
                           f"sandbox={(p.get('sandbox_policy') or {}).get('type')}"] += 1
        if cwd and under(cwd, root) and marked:
            out.append({"tool": "codex", "session": os.path.basename(f), "dir": cwd,
                        "started": int(os.path.getmtime(f)), "models": dict(models),
                        "skills": dict(skills)})
    return out


def claude(root, since):
    out = []
    # Claude Code names project dirs by replacing path separators, drive colon,
    # dots and underscores with "-" (C:\\Users\\a -> C--Users-a, /home/a -> -home-a).
    enc = re.sub(r"[:\\\\/._]", "-", os.path.realpath(root))
    for d in glob.glob(os.path.join(HOME, ".claude/projects/*")):
        if not os.path.basename(d).startswith(enc):
            continue
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            if os.path.getmtime(f) < since:
                continue
            cwd, models, skills = None, collections.Counter(), collections.Counter()
            pending, marked = {}, not MARKER
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not marked and MARKER in line:
                        marked = True
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    cwd = cwd or o.get("cwd")
                    if o.get("type") == "assistant":
                        m = (o.get("message") or {}).get("model")
                        if m:
                            models[m] += 1
                        if SKILLS:
                            for block in (o.get("message") or {}).get("content") or []:
                                if isinstance(block, dict) and block.get("type") == "tool_use":
                                    hits = skill_hits(block.get("name"), block.get("input"))
                                    if hits:
                                        pending[block.get("id")] = hits
                    elif SKILLS and o.get("type") == "user":
                        content = (o.get("message") or {}).get("content")
                        for block in content if isinstance(content, list) else []:
                            if isinstance(block, dict) and block.get("type") == "tool_result":
                                hits = pending.pop(block.get("tool_use_id"), None)
                                if hits and not block.get("is_error"):
                                    for hit in hits:
                                        skills[hit] += 1
            if cwd and under(cwd, root) and models and marked:
                out.append({"tool": "claude", "session": os.path.basename(f), "dir": cwd,
                            "started": int(os.path.getmtime(f)), "models": dict(models),
                            "skills": dict(skills)})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--since", type=float, default=0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--skills", default="", help="comma-separated skill names to count")
    ap.add_argument("--tool", choices=("opencode", "codex", "claude"),
                    help="only this harness's logs")
    ap.add_argument("--marker", help="only sessions whose log contains this text "
                    "(e.g. the dispatch's Orca task id)")
    a = ap.parse_args()
    global MARKER
    SKILLS[:] = [s.strip() for s in a.skills.split(",") if s.strip()]
    MARKER = a.marker
    readers = {"opencode": opencode, "codex": codex, "claude": claude}
    tools = [a.tool] if a.tool else list(readers)
    res = [r for t in tools for r in readers[t](a.dir, a.since)]
    if a.json:
        json.dump(res, sys.stdout, indent=1)
        print()
        return
    if not res:
        print(f"NO_SESSIONS dir={a.dir} since={int(a.since)}")
        sys.exit(2)
    for r in sorted(res, key=lambda r: r["started"]):
        ms = ", ".join(f"{k} x{v}" for k, v in r["models"].items()) or "(no assistant turns)"
        print(f"{r['tool']:8} {r['session']}  {r['dir']}\n         {ms}")
        if SKILLS:
            sk = ", ".join(f"{k} x{v}" for k, v in (r.get("skills") or {}).items()) or "none"
            print(f"         skills loaded: {sk}")


if __name__ == "__main__":
    main()
