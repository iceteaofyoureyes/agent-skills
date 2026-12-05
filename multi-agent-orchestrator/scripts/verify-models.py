#!/usr/bin/env python3
"""Report which models actually ran in a directory (read-only).

Sources, model fields only (never prints prompts, outputs or credentials):
- OpenCode: ~/.local/share/opencode/opencode.db (session_v2 + assistant messages)
- Codex:    ~/.codex/sessions/**/rollout-*.jsonl (session_meta.cwd, turn_context.model)
- Claude:   ~/.claude/projects/<encoded-dir>/*.jsonl (assistant message.model)

Usage: verify-models.py --dir <worktree> [--since <epoch seconds>] [--json]
"""
import argparse
import collections
import glob
import json
import os
import sqlite3
import sys

HOME = os.path.expanduser("~")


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
        models = collections.Counter()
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
                    "started": created // 1000, "models": dict(models)})
    return out


def codex(root, since):
    out = []
    for f in glob.glob(os.path.join(HOME, ".codex/sessions/*/*/*/rollout-*.jsonl")):
        if os.path.getmtime(f) < since:
            continue
        cwd, models = None, collections.Counter()
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                p = o.get("payload") or {}
                if o.get("type") == "session_meta":
                    cwd = p.get("cwd")
                elif o.get("type") == "turn_context":
                    cwd = cwd or p.get("cwd")
                    models[f"{p.get('model')} effort={p.get('effort')} "
                           f"approval={p.get('approval_policy')} "
                           f"sandbox={(p.get('sandbox_policy') or {}).get('type')}"] += 1
        if cwd and under(cwd, root):
            out.append({"tool": "codex", "session": os.path.basename(f), "dir": cwd,
                        "started": int(os.path.getmtime(f)), "models": dict(models)})
    return out


def claude(root, since):
    out = []
    enc = os.path.realpath(root).replace("/", "-").replace(".", "-").replace("_", "-")
    for d in glob.glob(os.path.join(HOME, ".claude/projects/*")):
        if not os.path.basename(d).startswith(enc):
            continue
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            if os.path.getmtime(f) < since:
                continue
            cwd, models = None, collections.Counter()
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    cwd = cwd or o.get("cwd")
                    if o.get("type") == "assistant":
                        m = (o.get("message") or {}).get("model")
                        if m:
                            models[m] += 1
            if cwd and under(cwd, root) and models:
                out.append({"tool": "claude", "session": os.path.basename(f), "dir": cwd,
                            "started": int(os.path.getmtime(f)), "models": dict(models)})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--since", type=float, default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = opencode(a.dir, a.since) + codex(a.dir, a.since) + claude(a.dir, a.since)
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


if __name__ == "__main__":
    main()
