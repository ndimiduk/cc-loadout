#!/usr/bin/env python3
"""Assertion-based test of `pr-watch poll` against a fake `gh` serving fixture PRs.

Every piece of state lives in a fresh temporary directory: the inbox
(PR_WATCH_DB), the tmux socket list (PR_WATCH_TMUX_SOCKETS, pointing at no
server) and fake `gh` and `claude` commands first on PATH.
"""

import copy
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PW = os.environ.get("PW") or str(Path(__file__).resolve().parent.parent / "pr-watch")
W = Path(tempfile.mkdtemp(prefix="agent-prw-poll."))
# The fake answers each PR a query asks for, from the owner/repo/number
# variables, using the states in gh-prs.json; gh-raw.json replaces the
# whole response, as gh prints GitHub's error body for a failed request.
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys, time
w = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(w, "gh-calls"), "a") as f:
    f.write(json.dumps(args) + "\\n")
while os.path.exists(os.path.join(w, "gh-hold")):
    time.sleep(0.05)
if os.path.exists(os.path.join(w, "gh-fail")):
    sys.stderr.write("gh: network down\\n"); sys.exit(1)
if os.path.exists(os.path.join(w, "gh-raw.json")):
    print(open(os.path.join(w, "gh-raw.json")).read()); sys.exit(1)
host = args[args.index("--hostname") + 1]
fixture = json.load(open(os.path.join(w, "gh-prs.json")))
var = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("query="))
data, errors, i = {"viewer": {"login": fixture["viewer"]}}, [], 0
while f"o{i}" in var:
    url = f"https://{host}/{var[f'o{i}']}/{var[f'r{i}']}/pull/{var[f'n{i}']}"
    state = fixture["prs"].get(url)
    data[f"p{i}"] = {"pullRequest": state} if state else None
    if not state:
        errors.append({"path": [f"p{i}"], "message": "Could not resolve to a PullRequest"})
    i += 1
out = {"data": data, **({"errors": errors} if errors else {})}
print(json.dumps(out))
sys.exit(1 if errors else 0)
"""
env = dict(os.environ, PR_WATCH_DB=str(W / "inbox.db"), PR_WATCH_TMUX_SOCKETS=str(W / "no-server"),
           TMUX_TMPDIR=str(W), FAKE_DIR=str(W), PATH=f"{W / 'bin'}:{os.environ['PATH']}")
(W / "bin").mkdir()
for name, body in (("gh", FAKE_GH), ("claude", "#!/bin/sh\necho '[]'\n"), ("tmux", "#!/bin/sh\nexit 1\n")):
    (W / "bin" / name).write_text(body)
    (W / "bin" / name).chmod(0o755)
fails = 0


def check(what, got, want):
    global fails
    if got == want:
        print(f"ok   {what}")
    else:
        fails += 1
        print(f"FAIL {what}: expected {want!r} got {got!r}")


def pw(*args):
    return subprocess.run([sys.executable, PW, *args], env=env, capture_output=True, text=True)


def pr(head="h1", state="OPEN", mergeable="MERGEABLE", base="b1"):
    return {"state": state, "mergedAt": None, "closedAt": None, "headRefOid": head, "baseRefOid": base,
            "mergeable": mergeable, "reviews": {"nodes": []}, "comments": {"nodes": []},
            "reviewThreads": {"nodes": []},
            "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "PENDING", "contexts": {"nodes": []}}}}]}}


def comment(id, who="alice", body="please fix", edited=None):
    return {"id": id, "body": body, "createdAt": "2026-11-30T10:00:00Z", "lastEditedAt": edited,
            "url": f"https://x/{id}", "authorAssociation": "NONE", "author": {"login": who}, "line": 3}


def review(id, state, who="bob", body=""):
    return {"id": id, "state": state, "body": body, "submittedAt": "2026-11-30T10:00:00Z", "lastEditedAt": None,
            "url": f"https://x/{id}", "authorAssociation": "MEMBER", "author": {"login": who}, "commit": {"oid": "h1"}}


def check_run(id, name, conclusion, status="COMPLETED", at="2026-11-30T10:00:00Z", workflow="ci",
              event="pull_request"):
    return {"__typename": "CheckRun", "databaseId": id, "name": name, "status": status, "conclusion": conclusion,
            "completedAt": at, "detailsUrl": f"https://x/run/{id}",
            "checkSuite": {"workflowRun": {"event": event, "workflow": {"name": workflow}}}}


def ctx(p):
    return p["commits"]["nodes"][0]["commit"]["statusCheckRollup"]


STATE: dict = {}


def serve(prs: dict):
    """Set PR states by URL (None: GitHub can't find it) and write the fixture."""
    STATE.update(prs)
    (W / "gh-prs.json").write_text(json.dumps({"viewer": "me", "prs": STATE}))


def calls():
    lines = (W / "gh-calls").read_text().splitlines() if (W / "gh-calls").exists() else []
    return [json.loads(l) for l in lines]


def unread(session="A"):
    """Kind of each unread event, read without marking."""
    text = pw("--session", session, "inbox", "--peek").stdout.splitlines()
    return [l.strip() for l in text if l.startswith("  ") and not l.strip().startswith(("<", "{"))]


def poll():
    return pw("poll")


P1, P2 = "https://github.com/o/r/pull/1", "https://github.com/o/r/pull/2"
pw("--session", "A", "add", P1)

# Baseline: everything present at the first poll is history.
a = pr(mergeable="CONFLICTING")
a["comments"]["nodes"].append(comment("c0"))
a["reviews"]["nodes"].append(review("r0", "CHANGES_REQUESTED", body="no"))
ctx(a)["contexts"]["nodes"].append(check_run(1, "build", "FAILURE"))
serve({P1: a})
out = poll()
check("first poll succeeds", (out.returncode, out.stdout.strip()), (0, "1 PRs polled, 4 new events, 0 windows marked"))
check("first poll is baseline", unread(), [])
check("repeat poll records nothing", poll().stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")

# The query carries the repository as variables, not as query text.
call = calls()[0]
query = next(a for a in call if a.startswith("query="))
check("owner and repo passed as variables", ("o0=o" in call, "r0=r" in call, "n0=1" in call), (True, True, True))
check("query refers to the variables", "repository(owner: $o0, name: $r0)" in query, True)
check("hostname passed to gh", call[call.index("--hostname") + 1], "github.com")
check("query asks for the run's triggering event", "workflowRun { event workflow { name } }" in query, True)

# Comments: others' mark, the viewer's own don't, an edit replaces the earlier version.
a["comments"]["nodes"] += [comment("c1"), comment("c2", who="me")]
a["reviews"]["nodes"].append(review("r-me", "CHANGES_REQUESTED", who="me", body="note to self"))
a["reviewThreads"]["nodes"].append(
    {"isResolved": False, "isOutdated": False, "path": "g.py", "comments": {"nodes": [comment("t-me", who="me")]}})
serve({P1: a})
poll()
check("new comment by someone else; the viewer's comment, review and inline comment skipped",
      unread(), ["issue_comment"])
a["comments"]["nodes"][1]["lastEditedAt"] = "2026-11-30T11:00:00Z"
serve({P1: a})
out = poll()
check("edit is a new event", out.stdout.strip(), "1 PRs polled, 1 new events, 0 windows marked")
check("edit replaces the earlier version", unread(), ["issue_comment"])
pw("--session", "A", "inbox")

# Review bodies and inline comments.
a["reviews"]["nodes"] += [review("r1", "COMMENTED", body="looks odd"), review("r2", "COMMENTED", body="  ")]
a["reviewThreads"]["nodes"] += [
    {"isResolved": False, "isOutdated": False, "path": "f.py", "comments": {"nodes": [comment("t1")]}},
    {"isResolved": True, "isOutdated": False, "path": "f.py",
     "comments": {"nodes": [comment("t2"), comment("t2-me", who="me")]}},
    {"isResolved": False, "isOutdated": True, "path": "f.py",
     "comments": {"nodes": [comment("t3"), comment("t3-me", who="me")]}},
]
serve({P1: a})
poll()
check("commented review body and inline comments in every thread", sorted(unread()),
      ["issue_comment", "review_comment", "review_comment", "review_comment"])
inbox = pw("--session", "A", "inbox", "--peek").stdout
inline = {d["url"]: (d["path"], d["resolved"], d["outdated"])
          for d in (json.loads(l) for l in inbox.splitlines() if l.startswith("  {")) if "resolved" in d}
check("inline comments carry path and their own thread's state; the viewer's skipped in every thread", inline,
      {"https://x/t1": ("f.py", False, False), "https://x/t2": ("f.py", True, False),
       "https://x/t3": ("f.py", False, True)})
pw("--session", "A", "inbox")

# A reviewer's later verdict replaces their change request.
a["reviews"]["nodes"].append(review("r5", "CHANGES_REQUESTED", who="dave"))
serve({P1: a})
poll()
check("change request marks", unread(), ["changes_requested"])
a["reviews"]["nodes"].append(review("r6", "APPROVED", who="dave"))
serve({P1: a})
poll()
check("approval replaces change request", unread(), ["approved"])
a["reviews"]["nodes"].append(review("r4", "CHANGES_REQUESTED", who="carol"))
serve({P1: a})
poll()
a["reviews"]["nodes"][-1]["state"] = "DISMISSED"
serve({P1: a})
poll()
check("dismissal replaces change request", unread(), ["approved", "review_dismissed"])
pw("--session", "A", "inbox")

# CI: a failure marks; a pass reports only when it replaces a recorded failure.
ctx(a)["contexts"]["nodes"] = [check_run(1, "build", "FAILURE"), check_run(2, "lint", "SUCCESS"),
                               check_run(3, "test", "FAILURE"), check_run(4, "slow", None, status="IN_PROGRESS"),
                               check_run(8, "e2e", "TIMED_OUT")]
serve({P1: a})
poll()
check("new failures, including a timeout", unread(), ["ci_failure", "ci_failure"])
pw("--session", "A", "inbox")
ctx(a)["contexts"]["nodes"][0] = check_run(5, "build", "SUCCESS")
ctx(a)["contexts"]["nodes"][2] = check_run(3, "test", "SUCCESS", at="2026-11-30T12:00:00Z")
serve({P1: a})
poll()
check("re-run passes replace failures, untouched lint posts nothing", unread(), ["ci_success", "ci_success"])
pw("--session", "A", "inbox")
ctx(a)["contexts"]["nodes"][0] = check_run(7, "build", "SUCCESS")
serve({P1: a})
check("a pass after a pass is not news", poll().stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")
ctx(a)["contexts"]["nodes"][4] = check_run(9, "e2e", "SUCCESS")
ctx(a)["state"] = "SUCCESS"
serve({P1: a})
poll()
inbox = pw("--session", "A", "inbox").stdout
check("whole rollup passing posts once", inbox.count("all checks"), 1)
check("and only once per head", poll().stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")
ctx(a)["contexts"]["nodes"].append({"__typename": "StatusContext", "context": "Blazar", "state": "ERROR",
                                    "createdAt": "t", "updatedAt": "t2", "targetUrl": "https://x/b",
                                    "description": "build broke"})
ctx(a)["state"] = "FAILURE"
serve({P1: a})
poll()
check("commit status failure", unread(), ["ci_failure"])
pw("--session", "A", "inbox")
# One workflow run on push and one on pull_request, same job name.
ctx(a)["contexts"]["nodes"] += [check_run(20, "unit", "FAILURE", event="pull_request"),
                                check_run(21, "unit", "SUCCESS", event="push")]
serve({P1: a})
poll()
poll()
check("same-named runs from two events stay apart", unread(), ["ci_failure"])

# Merge state: report transitions, not every base move.
pw("--session", "A", "inbox")
a["mergeable"], a["baseRefOid"] = "MERGEABLE", "b2"
serve({P1: a})
poll()
check("conflict resolved without a push", unread(), ["mergeable"])
a["mergeable"], a["baseRefOid"] = "CONFLICTING", "b3"
serve({P1: a})
poll()
check("conflict recurs on the same head", unread(), ["conflict"])
a["baseRefOid"] = "b4"
serve({P1: a})
check("conflict persisting while base moves is not news", poll().stdout.strip(),
      "1 PRs polled, 0 new events, 0 windows marked")
a["mergeable"] = "UNKNOWN"
serve({P1: a})
poll()
check("unknown mergeability changes nothing", unread(), ["conflict"])

# A push supersedes head events (CI, conflict) but not comments.
a["comments"]["nodes"].append(comment("c3"))
serve({P1: a})
poll()
b = copy.deepcopy(a)
b["headRefOid"], b["mergeable"] = "h2", "MERGEABLE"
ctx(b)["contexts"]["nodes"], ctx(b)["state"] = [], "PENDING"
serve({P1: b})
poll()
check("push drops head events, keeps the comment", unread(), ["issue_comment"])
pw("--session", "A", "inbox")

# A missing PR is reported; the others are still recorded.
pw("--session", "A", "add", P2)
serve({P2: None})
out = poll()
check("missing PR fails the run", out.returncode, 1)
check("missing PR named on stderr", "pull/2: Could not resolve" in out.stderr, True)
check("other PR still polled", out.stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")

# gh failing outright records nothing and doesn't crash.
(W / "gh-fail").write_text("")
out = poll()
check("gh failure exits 1", out.returncode, 1)
check("gh failure reported", "network down" in out.stderr and "Traceback" not in out.stderr, True)
(W / "gh-fail").unlink()
(W / "gh-raw.json").write_text(json.dumps({"message": "Bad credentials", "status": "401"}))
out = poll()
check("GitHub's own error is reported, not 'no such pull request'",
      ("poll github.com: Bad credentials" in out.stderr, "no such pull request" in out.stderr), (True, False))
(W / "gh-raw.json").unlink()

# --print writes ingest lines and records nothing.
serve({P2: pr()})
b["comments"]["nodes"].append(comment("c4"))
serve({P1: b})
out = pw("poll", "--print")
lines = [json.loads(l) for l in out.stdout.splitlines()]
check("--print emits one line per PR", [l["pr"] for l in lines], [P1, P2])
check("--print records nothing", unread(), [])
check("so the next poll records the comment", poll().stdout.strip(), "2 PRs polled, 1 new events, 0 windows marked")
pw("--session", "A", "inbox")

# Merged: terminal, reading it unsubscribes, and a merged PR is no longer polled.
m = copy.deepcopy(b)
m["state"], m["mergedAt"] = "MERGED", "2026-11-30T13:00:00Z"
serve({P1: m})
poll()
check("merge reported", unread(), ["merged"])
pw("--session", "Z", "add", P1)
check("a merged PR isn't polled again", poll().stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")
pw("--session", "A", "inbox")
check("reading the merge unsubscribes", pw("--session", "A", "list").stdout.strip(), P2)
pw("--session", "Z", "rm", P1)

# PRs on another host go to that host, in their own query.
P3 = "https://ghe.example.com/x/y/pull/7"
pw("--session", "A", "add", P3)
(W / "gh-calls").unlink()
g = pr()
g["comments"]["nodes"].append(comment("g1"))
serve({P3: g})
check("two hosts polled", poll().stdout.strip(), "2 PRs polled, 1 new events, 0 windows marked")
check("the new host's PR starts as baseline", unread(), [])
hosts = sorted(c[c.index("--hostname") + 1] for c in calls())
check("one query per host", hosts, ["ghe.example.com", "github.com"])

# Closed, reopened and closed again: each close is its own event.
P4 = "https://github.com/d/r/pull/1"
pw("--session", "D", "add", P4)
serve({P4: pr()})
poll()
c = pr()
c["state"], c["closedAt"] = "CLOSED", "2026-11-30T14:00:00Z"
serve({P4: c})
poll()
check("close reported", unread("D"), ["closed"])
serve({P4: pr()})
poll()
c["closedAt"] = "2026-11-30T15:00:00Z"
serve({P4: c})
poll()
check("reopen and close again is a new event", unread("D"), ["closed", "closed"])
pw("--session", "D", "inbox")
check("reading the close unsubscribes", pw("--session", "D", "list").stdout.strip(), "")
db = sqlite3.connect(str(W / "inbox.db"))
check("the last unsubscribe prunes the PR's events and deliveries",
      [db.execute(q, (P4,)).fetchone()[0] for q in (
          "SELECT COUNT(*) FROM events WHERE pr_url = ?",
          "SELECT COUNT(*) FROM prs WHERE pr_url = ?")]
      + [db.execute("SELECT COUNT(*) FROM deliveries WHERE seq NOT IN (SELECT seq FROM events)").fetchone()[0]],
      [0, 0, 0])
check("a PR someone still watches keeps its events",
      db.execute("SELECT COUNT(*) FROM events WHERE pr_url = ?", (P3,)).fetchone()[0] > 0, True)
db.close()

# Subscribing again after nobody watched: the gap is history, later events aren't.
r = pr()
r["comments"]["nodes"].append(comment("gap1"))
serve({P4: r})
pw("--session", "D", "add", P4)
poll()
check("resubscribing after a close doesn't replay the gap", unread("D"), [])
r["comments"]["nodes"].append(comment("after1"))
serve({P4: r})
poll()
check("and later events still show", unread("D"), ["issue_comment"])
pw("--session", "D", "rm", P4)
r["comments"]["nodes"].append(comment("gap2"))
serve({P4: r})
poll()
pw("--session", "D", "add", P4)
poll()
check("resubscribing after rm doesn't replay the gap", unread("D"), [])

# Another session leaving doesn't reset a PR someone still watches.
pw("--session", "F", "add", P4)
poll()
pw("--session", "D", "rm", P4)
r["comments"]["nodes"].append(comment("still-watched"))
serve({P4: r})
poll()
check("the remaining subscriber still sees new events", unread("F"), ["issue_comment"])
pw("--session", "F", "inbox")

# The last subscriber leaving while a poll waits on GitHub: the poll doesn't
# record the PR, so a later subscription still starts from a baseline.
(W / "gh-hold").write_text("")
before = len(calls())
inflight = subprocess.Popen([sys.executable, PW, "poll"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
for _ in range(200):
    if len(calls()) > before:
        break
    time.sleep(0.05)
else:
    check("in-flight poll reached gh", False, True)
pw("--session", "F", "rm", P4)
(W / "gh-hold").unlink()
out, _ = inflight.communicate(timeout=30)
check("in-flight poll succeeds", (inflight.returncode, out.decode().strip()),
      (0, "3 PRs polled, 0 new events, 0 windows marked"))
r["comments"]["nodes"].append(comment("gap3"))
serve({P4: r})
poll()
pw("--session", "D", "add", P4)
poll()
check("unsubscribing during a poll doesn't replay the gap later", unread("D"), [])
pw("--session", "D", "rm", P4)

# A source that reports PRs nobody subscribes to: `ingest` still records them,
# and an rm by a session that never watched the PR doesn't reset it.
P5 = "https://github.com/x/r/pull/1"


def ingest_line(key):
    line = json.dumps({"pr": P5, "head": "h1", "events": [{"kind": "issue_comment", "key": key}]})
    return subprocess.run([sys.executable, PW, "ingest"], input=line, env=env, capture_output=True, text=True)


ingest_line("i1")
pw("--session", "C", "rm", P5)
pw("--session", "B", "add", P5)
ingest_line("i2")
check("ingest records unsubscribed PRs; a stray rm keeps them", unread("B"), ["issue_comment"])
pw("--session", "B", "rm", P5)

# More PRs on one host than one query carries: split across queries, each PR asked once.
many = [f"https://github.com/m/r/pull/{n}" for n in range(1, 22)]
pw("--session", "E", "add", *many)
(W / "gh-calls").unlink()
serve({u: pr() for u in many})
out = poll()
asked = [a.split("=", 1)[1] for c in calls() if c[c.index("--hostname") + 1] == "github.com"
         for a in c if a.startswith("n")]
github = [c for c in calls() if c[c.index("--hostname") + 1] == "github.com"]
check("22 github.com PRs take two queries", len(github), 2)
check("each PR asked for once", sorted(asked, key=int), sorted(["2"] + [str(n) for n in range(1, 22)], key=int))
check("every PR polled", out.stdout.strip(), "23 PRs polled, 0 new events, 0 windows marked")

# Logs past the limit move aside at the start of a poll; smaller ones stay.
for name in ("poll-errors.log", "pr-watch.log"):
    (W / name).write_text("x" * 1_000_001)
    (W / f"{name}.1").write_text("older\n")
poll()
check("both logs over the limit move to .1, replacing the older one",
      [((W / f"{n}.1").stat().st_size, (W / n).exists()) for n in ("poll-errors.log", "pr-watch.log")],
      [(1_000_001, False)] * 2)
for name in ("poll-errors.log", "pr-watch.log"):
    (W / f"{name}.1").unlink()
    (W / name).write_text("x" * 1_000_000)
poll()
check("a log at the limit stays", [((W / n).exists(), (W / f"{n}.1").exists())
                                   for n in ("poll-errors.log", "pr-watch.log")], [(True, False)] * 2)
# An inbox that can't open still rotates, since the job's stderr gets its traceback each minute.
bad = W / "bad"
bad.mkdir()
(bad / "inbox.db").write_text("not a database " * 10)
(bad / "poll-errors.log").write_text("x" * 1_000_001)
out = subprocess.run([sys.executable, PW, "poll"], env=dict(env, PR_WATCH_DB=str(bad / "inbox.db")),
                     capture_output=True, text=True)
check("a poll whose inbox won't open still rotates", (out.returncode != 0, (bad / "poll-errors.log.1").exists()),
      (True, True))

# The launchd agent: fixed paths and environment, since launchd starts jobs bare.
out = pw("service", "print")
plist = plistlib.loads(out.stdout.encode())
check("service runs poll with this interpreter and script",
      plist["ProgramArguments"], [sys.executable, str(Path(PW).resolve()), "poll"])
check("service polls every minute and at load", (plist["StartInterval"], plist["RunAtLoad"]), (60, True))
check("service PATH reaches gh, claude and tmux first, then the system dirs", plist["EnvironmentVariables"]["PATH"],
      f"{W / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin")
check("service keeps the tmux socket dir and inbox location",
      (plist["EnvironmentVariables"].get("TMUX_TMPDIR"), plist["EnvironmentVariables"].get("PR_WATCH_DB")),
      (str(W), str(W / "inbox.db")))
check("service errors go beside the inbox", plist["StandardErrorPath"], str(W / "poll-errors.log"))
out = subprocess.run([sys.executable, PW, "service", "print"], env=dict(env, XDG_STATE_HOME=str(W / "xdg")),
                     capture_output=True, text=True)
check("service keeps every pr-watch location override",
      {k: v for k, v in plistlib.loads(out.stdout.encode())["EnvironmentVariables"].items() if k != "PATH"},
      {"TMUX_TMPDIR": str(W), "XDG_STATE_HOME": str(W / "xdg"), "PR_WATCH_DB": str(W / "inbox.db"),
       "PR_WATCH_TMUX_SOCKETS": str(W / "no-server")})
(W / "bin2").mkdir()
for name in ("claude", "tmux"):
    shutil.copy(W / "bin" / name, W / "bin2" / name)
out = subprocess.run([sys.executable, PW, "service", "print"], env=dict(env, PATH=f"{W / 'bin2'}:/usr/bin:/bin"),
                     capture_output=True, text=True)
check("service refuses without gh", (out.returncode != 0, "gh not found" in out.stderr), (True, True))

# install and uninstall against a fake launchctl, with HOME in scratch: never the real launchd.
FAKE_LAUNCHCTL = """#!/bin/sh
echo "$*" >> "$FAKE_DIR/launchctl-calls"
if [ "$1" = bootstrap ] && [ -f "$FAKE_DIR/launchctl-fail" ]; then echo "Bootstrap failed: 5" >&2; exit 5; fi
[ "$1" = bootout ] && exit 3
exit 0
"""
(W / "bin" / "launchctl").write_text(FAKE_LAUNCHCTL)
(W / "bin" / "launchctl").chmod(0o755)
home = W / "home"
senv = dict(env, HOME=str(home))
assert shutil.which("launchctl", path=senv["PATH"]) == str(W / "bin" / "launchctl")
agent = home / "Library/LaunchAgents/cc-loadout.pr-watch.plist"
uid = os.getuid()


def service(action):
    (W / "launchctl-calls").unlink(missing_ok=True)
    out = subprocess.run([sys.executable, PW, "service", action], env=senv, capture_output=True, text=True)
    lines = (W / "launchctl-calls").read_text().splitlines() if (W / "launchctl-calls").exists() else []
    return out, lines


if sys.platform == "darwin":
    out, lines = service("install")
    check("install replaces any loaded copy, then loads the agent", (out.returncode, lines),
          (0, [f"bootout gui/{uid}/cc-loadout.pr-watch", f"bootstrap gui/{uid} {agent}"]))
    check("install writes the printed plist", plistlib.loads(agent.read_bytes()), plist)
    (W / "bin3").mkdir()
    for name in ("claude", "tmux", "launchctl"):
        shutil.copy(W / "bin" / name, W / "bin3" / name)
    nogh = dict(senv, PATH=f"{W / 'bin3'}:/usr/bin:/bin")
    assert shutil.which("launchctl", path=nogh["PATH"]) == str(W / "bin3" / "launchctl")
    (W / "launchctl-calls").unlink(missing_ok=True)
    out = subprocess.run([sys.executable, PW, "service", "install"], env=nogh, capture_output=True, text=True)
    check("an install that can't build the plist leaves the loaded agent alone",
          (out.returncode, "gh not found" in out.stderr, (W / "launchctl-calls").exists()), (1, True, False))
    (W / "launchctl-fail").write_text("")
    out, lines = service("install")
    check("a failed bootstrap is reported", (out.returncode, "Bootstrap failed: 5" in out.stderr), (1, True))
    (W / "launchctl-fail").unlink()
    out, lines = service("uninstall")
    check("uninstall unloads and removes the agent", (out.returncode, lines, agent.exists()),
          (0, [f"bootout gui/{uid}/cc-loadout.pr-watch"], False))
    out, lines = service("uninstall")
    check("uninstall when not installed is fine", out.returncode, 0)

print(f"fails={fails}")
if fails:
    print(f"state kept in {W}")
    sys.exit(1)
shutil.rmtree(W)
