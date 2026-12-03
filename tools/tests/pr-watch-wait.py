#!/usr/bin/env python3
"""Assertion-based test of `pr-watch wake` and `pr-watch wait`, fed through `ingest`.

Every piece of state lives in a fresh temporary directory: the inbox
(PR_WATCH_DB), the tmux socket list (PR_WATCH_TMUX_SOCKETS, pointing at no
server) and a fake `claude` first on PATH.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PW = os.environ.get("PW") or str(Path(__file__).resolve().parent.parent / "pr-watch")
W = Path(tempfile.mkdtemp(prefix="agent-prw-wait."))
env = dict(os.environ, PR_WATCH_DB=str(W / "inbox.db"), PR_WATCH_TMUX_SOCKETS=str(W / "no-server"),
           TMUX_TMPDIR=str(W), PATH=f"{W / 'bin'}:{os.environ['PATH']}")
(W / "bin").mkdir()
(W / "bin" / "claude").write_text("#!/bin/sh\necho '[]'\n")
(W / "bin" / "claude").chmod(0o755)
fails = 0


def check(what, got, want):
    global fails
    if got == want:
        print(f"ok   {what}")
    else:
        fails += 1
        print(f"FAIL {what}: expected {want!r} got {got!r}")


def pw(*args, session="A"):
    return subprocess.run([sys.executable, PW, "--session", session, *args], env=env, capture_output=True, text=True)


def ingest(pr, *events, head="h1"):
    line = json.dumps({"pr": pr, "head": head, "events": [dict(kind=k, key=key) for k, key in events]})
    return subprocess.run([sys.executable, PW, "ingest"], input=line, env=env, capture_output=True, text=True)


def start_wait(session="A"):
    return subprocess.Popen([sys.executable, PW, "--session", session, "wait", "--interval", "0.1"],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def finished(proc, within=3.0):
    """(exit code, stdout) if the wait ends within `within` seconds, else None (and stop it)."""
    try:
        out, _ = proc.communicate(timeout=within)
        return proc.returncode, out
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return None


T1, T2 = "https://github.com/trusted/r/pull/1", "https://github.com/trusted/r/pull/2"
U1 = "https://github.com/other/r/pull/1"
NEAR = "https://github.com/trustedx/r/pull/1"

# Prefixes: normalized from a URL or a bare prefix, whole segments only.
check("wake add accepts a URL and normalizes it", (pw("wake", "add", "https://GitHub.com/Trusted/").returncode,
                                                    pw("wake", "list").stdout), (0, "github.com/trusted\n"))
check("an uppercase scheme is accepted", (pw("wake", "add", "HTTPS://github.com/Trusted").returncode,
      pw("wake", "list").stdout), (0, "github.com/trusted\n"))
check("a host alone is refused", pw("wake", "add", "github.com").returncode != 0, True)
check("wake rm needs a prefix", pw("wake", "rm").returncode != 0, True)

# Nothing to wait for: no subscription under a prefix.
pw("add", U1, NEAR)
check("wait refuses when no subscribed PR is under a prefix (whole segments)",
      finished(start_wait(), within=2.0), (1, ""))

pw("add", T1, T2)
for pr in (T1, T2, U1, NEAR):
    ingest(pr)  # first report of each PR: the baseline

# Blocks on news-only events and on untrusted PRs; wakes on a trusted attention event.
w = start_wait()
time.sleep(0.5)
ingest(T1, ("ci_success", "ok1"))
ingest(U1, ("changes_requested", "cr-u"))
ingest(NEAR, ("issue_comment", "c-near"))
check("news-only and untrusted events don't wake", finished(w, within=1.0), None)
w = start_wait()
time.sleep(0.3)
ingest(T2, ("review_comment", "rc1"))
done = finished(w)
check("a trusted attention event wakes the wait", done and done[0], 0)
check("the wake names the kind and PR, not its text",
      done and [l.strip() for l in done[1].splitlines() if l.startswith("  ")], [f"review_comment {T2}"])

# Re-armed without reading: not woken again for the same event; woken for a new one.
w = start_wait()
check("re-arming without reading blocks", finished(w, within=1.0), None)
w = start_wait()
time.sleep(0.3)
ingest(T1, ("ci_failure", "f1"), ("conflict", "x1"))
done = finished(w)
check("a new event wakes the re-armed wait, all new events listed",
      done and sorted(l.strip() for l in done[1].splitlines() if l.startswith("  ")),
      [f"ci_failure {T1}", f"conflict {T1}"])
check("re-arming after a two-event wake blocks", finished(start_wait(), within=1.0), None)

# A failure superseded before anyone waits (the PR moved to a new head) doesn't wake.
pw("inbox")
line = json.dumps({"pr": T1, "head": "h1", "events": [{"kind": "ci_failure", "key": "f2", "slot": "ci:b", "head": "h1"}]})
subprocess.run([sys.executable, PW, "ingest"], input=line, env=env, capture_output=True, text=True)
ingest(T1, head="h2")
check("a superseded event doesn't wake", finished(start_wait(), within=1.0), None)

# Another session's wait is independent, and sees events since its own subscription.
pw("add", T1, session="B")
ingest(T1, ("issue_comment", "c2"))
done = finished(start_wait("A"))
check("A reports the comment first", done and done[0], 0)
done = finished(start_wait("B"))
check("another session wakes for its own unread events", done and done[0], 0)

# Unread trusted events present when a first wait starts wake it at once.
pw("add", T2, session="C")
ingest(T2, ("changes_requested", "cr2"))
done = finished(start_wait("C"), within=1.0)
check("a first wait reports unread events right away", done and done[0], 0)

# A merge of the last trusted PR ends a running wait, read or not.
pw("inbox", session="C")
w = start_wait("C")
time.sleep(0.3)
ingest(T2, ("merged", "m1"))
check("a running wait exits when its last trusted PR is merged", finished(w, within=2.0), (1, ""))
pw("inbox", session="C")
check("after the last trusted PR is unsubscribed, wait exits", finished(start_wait("C"), within=2.0), (1, ""))

# An unread event that becomes eligible after an earlier wake (its prefix added later) still wakes.
pw("add", U1, T1, session="E")
ingest(U1, ("issue_comment", "cu"))
ingest(T1, ("issue_comment", "ct"))
done = finished(start_wait("E"))
check("E wakes for the trusted comment only", done and [l.strip() for l in done[1].splitlines() if l.startswith("  ")],
      [f"issue_comment {T1}"])
pw("wake", "add", "github.com/other")
done = finished(start_wait("E"))
check("an older unread event under a newly added prefix wakes",
      done and [l.strip() for l in done[1].splitlines() if l.startswith("  ")], [f"issue_comment {U1}"])
pw("wake", "rm", "github.com/other")

# Removing the prefix stops waking, also for a wait already running.
pw("add", T1, session="D")
w = start_wait("D")
time.sleep(0.3)
pw("wake", "rm", "github.com/trusted")
check("a running wait exits when the prefix is removed", finished(w, within=2.0), (1, ""))
check("wake rm removes it", pw("wake", "list").stdout, "")
check("without a prefix, wait exits", finished(start_wait(), within=2.0), (1, ""))

# A version 2 inbox gains the new tables and keeps its data.
db = sqlite3.connect(str(W / "inbox.db"))
db.execute("DROP TABLE wake_prefixes")
db.execute("DROP TABLE reports")
db.execute("PRAGMA user_version=2")
db.commit()
before = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
db.close()
check("migration from version 2", (pw("wake", "add", "github.com/trusted").returncode, pw("wake", "list").stdout),
      (0, "github.com/trusted\n"))
db = sqlite3.connect(str(W / "inbox.db"))
check("migration keeps events and sets version 3",
      (db.execute("SELECT COUNT(*) FROM events").fetchone()[0], db.execute("PRAGMA user_version").fetchone()[0]),
      (before, 3))
db.close()

print(f"fails={fails}")
if fails:
    print(f"state kept in {W}")
    sys.exit(1)
shutil.rmtree(W)
