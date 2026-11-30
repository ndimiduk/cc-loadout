#!/usr/bin/env python3
"""Assertion-based test of `pr-watch poll` against a fake `gh` serving fixture PRs.

Every piece of state lives in a fresh temporary directory: the inbox
(PR_WATCH_DB), the tmux socket list (PR_WATCH_TMUX_SOCKETS, pointing at no
server) and fake `gh` and `claude` commands first on PATH.
"""

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PW = os.environ.get("PW") or str(Path(__file__).resolve().parent.parent / "pr-watch")
W = Path(tempfile.mkdtemp(prefix="agent-prw-poll."))
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
w = os.environ["FAKE_DIR"]
with open(os.path.join(w, "gh-calls"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
host = sys.argv[sys.argv.index("--hostname") + 1]
if os.path.exists(os.path.join(w, "gh-fail")):
    sys.stderr.write("gh: network down\\n"); sys.exit(1)
out = json.load(open(os.path.join(w, "gh-" + host + ".json")))
print(json.dumps(out))
sys.exit(1 if out.get("errors") else 0)
"""
env = dict(os.environ, PR_WATCH_DB=str(W / "inbox.db"), PR_WATCH_TMUX_SOCKETS=str(W / "no-server"),
           TMUX_TMPDIR=str(W), FAKE_DIR=str(W), PATH=f"{W / 'bin'}:{os.environ['PATH']}")
(W / "bin").mkdir()
for name, body in (("gh", FAKE_GH), ("claude", "#!/bin/sh\necho '[]'\n")):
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


def check_run(id, name, conclusion, status="COMPLETED", at="2026-11-30T10:00:00Z", workflow="ci"):
    return {"__typename": "CheckRun", "databaseId": id, "name": name, "status": status, "conclusion": conclusion,
            "completedAt": at, "detailsUrl": f"https://x/run/{id}",
            "checkSuite": {"workflowRun": {"workflow": {"name": workflow}}}}


def ctx(p):
    return p["commits"]["nodes"][0]["commit"]["statusCheckRollup"]


def serve(prs, host="github.com", errors=None, viewer="me"):
    """prs: PR states in sorted-URL order for this host, None for a PR GitHub can't find."""
    data = {"viewer": {"login": viewer}}
    for i, p in enumerate(prs):
        data[f"p{i}"] = None if p is None else {"pullRequest": p}
    out = {"data": data}
    if errors:
        out["errors"] = errors
    (W / f"gh-{host}.json").write_text(json.dumps(out))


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
serve([a])
out = poll()
check("first poll succeeds", (out.returncode, out.stdout.strip()), (0, "1 PRs polled, 4 new events, 0 windows marked"))
check("first poll is baseline", unread(), [])
check("repeat poll records nothing", poll().stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")

# The query carries the repository as variables, not as query text.
call = json.loads((W / "gh-calls").read_text().splitlines()[0])
query = next(a for a in call if a.startswith("query="))
check("owner and repo passed as variables", ("o0=o" in call, "r0=r" in call, "n0=1" in call), (True, True, True))
check("query refers to the variables", "repository(owner: $o0, name: $r0)" in query, True)
check("hostname passed to gh", call[call.index("--hostname") + 1], "github.com")

# Comments: others' wake, the viewer's own don't, an edit replaces the earlier version.
a["comments"]["nodes"] += [comment("c1"), comment("c2", who="me")]
serve([a])
poll()
check("new comment by someone else", unread(), ["issue_comment"])
a["comments"]["nodes"][1]["lastEditedAt"] = "2026-11-30T11:00:00Z"
serve([a])
out = poll()
check("edit is a new event", out.stdout.strip(), "1 PRs polled, 1 new events, 0 windows marked")
check("edit replaces the earlier version", unread(), ["issue_comment"])
pw("--session", "A", "inbox")

# Review bodies and inline comments.
a["reviews"]["nodes"] += [review("r1", "COMMENTED", body="looks odd"), review("r2", "COMMENTED", body="  ")]
a["reviewThreads"]["nodes"] += [
    {"isResolved": False, "isOutdated": False, "path": "f.py", "comments": {"nodes": [comment("t1")]}},
    {"isResolved": True, "isOutdated": False, "path": "f.py", "comments": {"nodes": [comment("t2")]}},
    {"isResolved": False, "isOutdated": True, "path": "f.py", "comments": {"nodes": [comment("t3")]}},
]
serve([a])
poll()
check("commented review body and live inline comment only", sorted(unread()), ["issue_comment", "review_comment"])
inbox = pw("--session", "A", "inbox", "--peek").stdout
check("inline comment carries path", '"path": "f.py"' in inbox, True)
pw("--session", "A", "inbox")

# A reviewer's later verdict replaces their change request.
a["reviews"]["nodes"].append(review("r3", "APPROVED"))
serve([a])
poll()
check("approval replaces change request", unread(), ["approved"])
a["reviews"]["nodes"].append(review("r4", "CHANGES_REQUESTED", who="carol"))
serve([a])
poll()
a["reviews"]["nodes"][-1]["state"] = "DISMISSED"
serve([a])
poll()
check("dismissal replaces change request", unread(), ["approved", "review_dismissed"])
pw("--session", "A", "inbox")

# CI: a failure wakes; a pass reports only when it replaces a recorded failure.
ctx(a)["contexts"]["nodes"] = [check_run(1, "build", "FAILURE"), check_run(2, "lint", "SUCCESS"),
                               check_run(3, "test", "FAILURE"), check_run(4, "slow", None, status="IN_PROGRESS")]
serve([a])
poll()
check("new check failure only", unread(), ["ci_failure"])
ctx(a)["contexts"]["nodes"][0] = check_run(5, "build", "SUCCESS")
ctx(a)["contexts"]["nodes"][2] = check_run(3, "test", "SUCCESS", at="2026-11-30T12:00:00Z")
serve([a])
poll()
check("re-run passes replace failures, untouched lint posts nothing", unread(), ["ci_success", "ci_success"])
ctx(a)["state"] = "SUCCESS"
serve([a])
poll()
inbox = pw("--session", "A", "inbox").stdout
check("whole rollup passing posts once", inbox.count("all checks"), 1)
check("and only once per head", poll().stdout.strip(), "1 PRs polled, 0 new events, 0 windows marked")
ctx(a)["contexts"]["nodes"].append({"__typename": "StatusContext", "context": "Blazar", "state": "ERROR",
                                    "createdAt": "t", "updatedAt": "t2", "targetUrl": "https://x/b",
                                    "description": "build broke"})
ctx(a)["state"] = "FAILURE"
serve([a])
poll()
check("commit status failure", unread(), ["ci_failure"])

# Merge state: report transitions, not every base move.
pw("--session", "A", "inbox")
a["mergeable"], a["baseRefOid"] = "MERGEABLE", "b2"
serve([a])
poll()
check("conflict resolved without a push", unread(), ["mergeable"])
a["mergeable"], a["baseRefOid"] = "CONFLICTING", "b3"
serve([a])
poll()
check("conflict recurs on the same head", unread(), ["conflict"])
a["baseRefOid"] = "b4"
serve([a])
check("conflict persisting while base moves is not news", poll().stdout.strip(),
      "1 PRs polled, 0 new events, 0 windows marked")
a["mergeable"] = "UNKNOWN"
serve([a])
poll()
check("unknown mergeability changes nothing", unread(), ["conflict"])

# A push supersedes head events (CI, conflict) but not comments.
a["comments"]["nodes"].append(comment("c3"))
serve([a])
poll()
b = copy.deepcopy(a)
b["headRefOid"], b["mergeable"] = "h2", "MERGEABLE"
ctx(b)["contexts"]["nodes"], ctx(b)["state"] = [], "PENDING"
serve([b])
poll()
check("push drops head events, keeps the comment", unread(), ["issue_comment"])
pw("--session", "A", "inbox")

# A missing PR is reported; the others are still recorded.
pw("--session", "A", "add", P2)
serve([b, None], errors=[{"path": ["p1"], "message": "Could not resolve to a PullRequest"}])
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

# --print writes ingest lines and records nothing.
serve([b, pr()])
out = pw("poll", "--print")
lines = [json.loads(l) for l in out.stdout.splitlines()]
check("--print emits one line per PR", [l["pr"] for l in lines], [P1, P2])
check("--print leaves PR 2 unrecorded", poll().stdout.strip(), "2 PRs polled, 0 new events, 0 windows marked")
pw("--session", "A", "inbox")

# Merged: terminal, and reading it unsubscribes.
m = copy.deepcopy(b)
m["state"], m["mergedAt"] = "MERGED", "2026-11-30T13:00:00Z"
serve([m, pr()])
poll()
check("merge reported", unread(), ["merged"])
pw("--session", "A", "inbox")
check("reading the merge unsubscribes", pw("--session", "A", "list").stdout.strip(), P2)

# PRs on another host go to that host, in their own query.
P3 = "https://ghe.example.com/x/y/pull/7"
pw("--session", "A", "add", P3)
(W / "gh-calls").unlink()
serve([pr()])
serve([pr()], host="ghe.example.com")
check("two hosts polled, the new one as baseline", poll().stdout.strip(), "2 PRs polled, 0 new events, 0 windows marked")
hosts = sorted(json.loads(l)[json.loads(l).index("--hostname") + 1] for l in (W / "gh-calls").read_text().splitlines())
check("one query per host", hosts, ["ghe.example.com", "github.com"])

# Closed, reopened and closed again: each close is its own event.
P4 = "https://github.com/d/r/pull/1"  # sorts before P2 on github.com
pw("--session", "D", "add", P4)
serve([pr(), pr()])
poll()
c = pr()
c["state"], c["closedAt"] = "CLOSED", "2026-11-30T14:00:00Z"
serve([c, pr()])
poll()
check("close reported", unread("D"), ["closed"])
serve([pr(), pr()])
poll()
c["closedAt"] = "2026-11-30T15:00:00Z"
serve([c, pr()])
poll()
check("reopen and close again is a new event", unread("D"), ["closed", "closed"])
pw("--session", "D", "inbox")
check("reading the close unsubscribes", pw("--session", "D", "list").stdout.strip(), "")

# More PRs on one host than one query carries: split across queries.
many = [f"https://github.com/m/r/pull/{n}" for n in range(1, 22)]
pw("--session", "E", "add", *many)
(W / "gh-calls").unlink()
serve([pr() for _ in range(len(many) + 1)])
out = poll()
calls = [json.loads(l) for l in (W / "gh-calls").read_text().splitlines()]
github = [c for c in calls if c[c.index("--hostname") + 1] == "github.com"]
check("22 github.com PRs take two queries", len(github), 2)
check("every PR polled", out.stdout.strip(), "23 PRs polled, 0 new events, 0 windows marked")

print(f"fails={fails}")
if fails:
    print(f"state kept in {W}")
    sys.exit(1)
shutil.rmtree(W)
