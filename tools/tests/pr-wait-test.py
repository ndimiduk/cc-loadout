#!/usr/bin/env python3
"""Run pr-wait against a fake `gh` that serves one fixture PR state per read.

Usage: python3 tools/tests/pr-wait-test.py
Exits non-zero if any case fails. Everything runs in a temporary directory.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PR_WAIT = Path(__file__).resolve().parent.parent / "pr-wait"
URL = "https://github.com/acme/widgets/pull/7"
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_GH_DIR"]
with open(os.path.join(d, "calls"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
reads = json.load(open(os.path.join(d, "reads.json")))
n = sum(1 for _ in open(os.path.join(d, "calls"))) - 1
r = reads[min(n, len(reads) - 1)]
if r == "fail":
    sys.stderr.write("gh: HTTP 502\\n")
    sys.exit(1)
if r == "logged-out":
    sys.stderr.write("To get started with GitHub CLI, please run:  gh auth login\\n")
    sys.exit(4)
if r == "bad-token":
    sys.stderr.write("gh: Bad credentials (HTTP 401)\\n")
    sys.exit(1)
print(json.dumps(r))
"""


def pr(**over) -> dict:
    base = {
        "state": "OPEN", "isDraft": False, "headRefOid": "aaa", "mergeable": "MERGEABLE",
        "reviews": {"nodes": []}, "comments": {"nodes": []}, "reviewThreads": {"nodes": []},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS", "contexts": {"nodes": []}}}}]},
    }
    base.update(over)
    return base


def read(p: dict, viewer: str = "me") -> dict:
    return {"data": {"viewer": {"login": viewer}, "repository": {"pullRequest": p}}}


def node(id: str, who: str, **extra) -> dict:
    return {"id": id, "createdAt": "2026-12-18T00:00:00Z", "submittedAt": "2026-12-18T00:00:00Z",
            "lastEditedAt": None, "author": {"login": who}, **extra}


def rollup(state, *contexts, head="aaa") -> dict:
    r = None if state is None else {"state": state, "contexts": {"nodes": list(contexts)}}
    return {"headRefOid": head, "commits": {"nodes": [{"commit": {"statusCheckRollup": r}}]}}


def blazar(state: str, at: str = "2026-12-18T00:01:00Z") -> dict:
    return {"__typename": "StatusContext", "context": "Blazar", "state": state, "createdAt": at, "updatedAt": at}


def check_run(id: int, status: str = "COMPLETED", conclusion: str | None = None) -> dict:
    done = status == "COMPLETED"
    return {"__typename": "CheckRun", "databaseId": id, "status": status, "conclusion": conclusion if done else None,
            "completedAt": "2026-12-18T00:02:00Z" if done else None}


def run(reads: list, *args: str, url: str = URL, gh: bool = True) -> tuple[int, str, str, list]:
    with tempfile.TemporaryDirectory(prefix="pr-wait-test-") as tmp:
        bindir = Path(tmp, "bin")
        bindir.mkdir()
        if gh:
            (bindir / "gh").write_text(FAKE_GH)
            (bindir / "gh").chmod(0o755)
        Path(tmp, "reads.json").write_text(json.dumps(reads))
        Path(tmp, "calls").touch()
        path = f"{bindir}:{os.environ['PATH']}" if gh else str(bindir)
        env = {**os.environ, "PATH": path, "FAKE_GH_DIR": tmp,
               "HOME": tmp, "TMPDIR": tmp}
        out = subprocess.run([sys.executable, str(PR_WAIT), url, "--interval", "0.02s", *args],
                             capture_output=True, text=True, env=env, timeout=30)
        calls = [json.loads(line) for line in Path(tmp, "calls").read_text().splitlines()]
        return out.returncode, out.stdout, out.stderr, calls


failures = 0


def case(name: str, reads: list, code: int, stdout: str | None = "", *args: str, url: str = URL, check=None,
         gh: bool = True) -> None:
    global failures
    rc, out, err, calls = run(reads, "--timeout", "1s", *args, url=url, gh=gh)
    problems = []
    if rc != code:
        problems.append(f"exit {rc}, want {code}")
    if stdout is not None and out != stdout:
        problems.append(f"stdout {out!r}, want {stdout!r}")
    if check:
        problem = check(out, err, calls)
        if problem:
            problems.append(problem)
    print(f"{'ok  ' if not problems else 'FAIL'} {name}" + "".join(f"\n       {p}" for p in problems))
    if problems:
        print(f"       stderr: {err.strip()}")
        failures += 1


quiet = read(pr())

case("no change waits until the timeout", [quiet], 8, "",
     check=lambda o, e, c: None if len(c) > 3 else f"only {len(c)} reads")
case("new review from someone else", [quiet, read(pr(reviews={"nodes": [node("R1", "alice", state="APPROVED")]}))],
     0, "review\n")
case("the viewer's own review and comment don't count",
     [quiet, read(pr(reviews={"nodes": [node("R1", "me", state="COMMENTED")]}, comments={"nodes": [node("C1", "me")]}))],
     8)
case("a pending review doesn't count",
     [quiet, read(pr(reviews={"nodes": [node("R1", "alice", state="PENDING")]}))], 8)
case("new conversation comment", [quiet, read(pr(comments={"nodes": [node("C1", "bot")]}))], 0, "comment\n")
case("an edited comment counts as new",
     [read(pr(comments={"nodes": [node("C1", "bot")]})),
      read(pr(comments={"nodes": [node("C1", "bot", lastEditedAt="2026-12-18T01:00:00Z")]}))],
     0, "comment\n")
case("a comment already there at start doesn't count", [read(pr(comments={"nodes": [node("C1", "bot")]}))], 8)
case("a reply in an existing review thread",
     [read(pr(reviewThreads={"nodes": [{"comments": {"nodes": [node("T1", "alice")]}}]})),
      read(pr(reviewThreads={"nodes": [{"comments": {"nodes": [node("T1", "alice"), node("T2", "bob")]}}]}))],
     0, "review_comment\n")
case("a comment-only review from someone else",
     [quiet, read(pr(reviews={"nodes": [node("R1", "alice", state="COMMENTED")]}))], 0, "review\n")
case("new inline review comment",
     [quiet, read(pr(reviewThreads={"nodes": [{"comments": {"nodes": [node("T1", "alice")]}}]}))],
     0, "review_comment\n")
case("merge", [quiet, read(pr(state="MERGED"))], 0, "state\n")
case("close", [quiet, read(pr(state="CLOSED"))], 0, "state\n")
case("draft toggled", [quiet, read(pr(isDraft=True))], 0, "state\n")
case("merged at start: nothing to wait for", [read(pr(state="MERGED"))], 3, "",
     check=lambda o, e, c: None if "merged" in e and len(c) == 1 else f"stderr {e!r}, {len(c)} reads")
case("closed at start waits for a reopen", [read(pr(state="CLOSED")), read(pr())], 0, "state\n")
case("conflict appears after GitHub recomputes",
     [quiet, read(pr(mergeable="UNKNOWN")), read(pr(mergeable="CONFLICTING"))], 0, "conflict\n")
case("a conflict GitHub hadn't computed at start",
     [read(pr(mergeable="UNKNOWN")), read(pr(mergeable="CONFLICTING"))], 0, "conflict\n")
case("a conflict already there at start doesn't count",
     [read(pr(mergeable="CONFLICTING")), read(pr(mergeable="UNKNOWN")), read(pr(mergeable="CONFLICTING"))], 8)
case("checks settle", [read(pr(**rollup("PENDING", blazar("PENDING")))), read(pr(**rollup("SUCCESS", blazar("SUCCESS"))))],
     0, "checks\n")
case("checks already settled at start don't count", [read(pr(**rollup("FAILURE", blazar("FAILURE"))))], 8)
case("a push, then the new head's checks settle",
     [quiet, read(pr(**rollup(None, head="bbb"))), read(pr(**rollup("PENDING", blazar("PENDING"), head="bbb"))),
      read(pr(**rollup("PENDING", blazar("PENDING"), head="bbb"))), read(pr(**rollup("SUCCESS", blazar("SUCCESS"), head="bbb")))],
     0, "checks\n",
     check=lambda o, e, c: None if len(c) == 5 else f"woke on read {len(c)}, want 5")
# GitHub marks the rollup FAILURE at the first failure, while other checks still run.
case("a check fails while others are running",
     [read(pr(**rollup("PENDING", blazar("PENDING"), check_run(1, "IN_PROGRESS")))),
      read(pr(**rollup("FAILURE", blazar("FAILURE"), check_run(1, "IN_PROGRESS"))))],
     0, "check_failed\n")
case("restarted after a failure, the rest finishing settles the checks",
     [read(pr(**rollup("FAILURE", blazar("FAILURE"), check_run(1, "IN_PROGRESS")))),
      read(pr(**rollup("FAILURE", blazar("FAILURE"), check_run(1, "COMPLETED", "SUCCESS"))))],
     0, "checks\n")
case("a status that stays pending holds the checks open",
     [read(pr(**rollup("PENDING", blazar("PENDING"), check_run(1, "IN_PROGRESS")))),
      read(pr(**rollup("PENDING", blazar("PENDING"), check_run(1, "COMPLETED", "SUCCESS"))))],
     8)
case("a cancelled run is not a failure",
     [read(pr(**rollup("PENDING", check_run(1, "IN_PROGRESS"), check_run(2, "IN_PROGRESS")))),
      read(pr(**rollup("FAILURE", check_run(1, "COMPLETED", "CANCELLED"), check_run(2, "IN_PROGRESS"))))],
     8)
case("a failed check run and the checks settling together",
     [read(pr(**rollup("PENDING", check_run(1, "IN_PROGRESS")))),
      read(pr(**rollup("FAILURE", check_run(1, "COMPLETED", "FAILURE"))))],
     0, "check_failed\nchecks\n")
case("a timed-out check run is a failure",
     [read(pr(**rollup("PENDING", check_run(1, "IN_PROGRESS"), check_run(2, "IN_PROGRESS")))),
      read(pr(**rollup("FAILURE", check_run(1, "COMPLETED", "TIMED_OUT"), check_run(2, "IN_PROGRESS"))))],
     0, "check_failed\n")
case("a status in error is a failure",
     [read(pr(**rollup("PENDING", blazar("PENDING")))), read(pr(**rollup("ERROR", blazar("ERROR"))))],
     0, "check_failed\nchecks\n")
case("a status failing again on the same head",
     [read(pr(**rollup("FAILURE", blazar("FAILURE")))),
      read(pr(**rollup("FAILURE", blazar("FAILURE", at="2026-12-18T00:03:00Z"))))],
     0, "check_failed\n")
case("an expected status holds the checks open",
     [read(pr(**rollup("FAILURE", blazar("EXPECTED"), check_run(1, "COMPLETED", "FAILURE"), check_run(2, "IN_PROGRESS")))),
      read(pr(**rollup("FAILURE", blazar("EXPECTED"), check_run(1, "COMPLETED", "FAILURE"),
                       check_run(2, "COMPLETED", "SUCCESS"))))],
     8)
case("a pending rollup holds the checks open, whatever the contexts read says",
     [read(pr(**rollup("PENDING", check_run(1, "IN_PROGRESS")))), read(pr(**rollup("PENDING", check_run(1, "COMPLETED", "SUCCESS"))))],
     8)
case("a push whose checks have settled by the next read", [quiet, read(pr(**rollup("SUCCESS", head="bbb")))],
     0, "checks\n")
case("several kinds at once, in a fixed order",
     [quiet, read(pr(state="MERGED", comments={"nodes": [node("C1", "bob")]},
                     reviews={"nodes": [node("R1", "alice", state="APPROVED")]}))],
     0, "state\nreview\ncomment\n")
case("a failed read is retried", [quiet, "fail", "fail", read(pr(state="MERGED"))], 0, "state\n")
case("failed reads are retried until the timeout", [quiet, "fail"], 8, "",
     check=lambda o, e, c: None if "HTTP 502" in e and len(c) > 3 else f"stderr {e!r}, {len(c)} reads")
case("a read that recovers leaves no error behind", [quiet, "fail", quiet], 8, "",
     check=lambda o, e, c: None if not e else f"stderr {e!r}")
case("a failed first read asks for a re-read once a read succeeds", ["fail", quiet, read(pr(state="MERGED"))], 0, "",
     check=lambda o, e, c: None if "re-read" in e and len(c) == 2 else f"stderr {e!r}, {len(c)} reads")
case("a rate limit is retried",
     [{"data": None, "errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]},
      quiet, read(pr(state="MERGED"))], 0, "",
     check=lambda o, e, c: None if "re-read" in e else f"stderr {e!r}")
case("access refused is an error",
     [{"data": {"viewer": {"login": "me"}, "repository": None},
       "errors": [{"type": "FORBIDDEN", "message": "Resource protected by organization SAML enforcement"}]}], 1, "",
     check=lambda o, e, c: None if "SAML" in e else f"stderr {e!r}")
case("gh not installed is an error", [quiet], 1, "", gh=False,
     check=lambda o, e, c: None if "pr-wait: cannot read" in e else f"stderr {e!r}")
case("a merge seen after a failed first read", ["fail", read(pr(state="MERGED"))], 3)
case("a missing PR is an error",
     [{"data": {"viewer": {"login": "me"}, "repository": {"pullRequest": None}},
       "errors": [{"type": "NOT_FOUND", "message": "Could not resolve to a PullRequest"}]}], 1, "",
     check=lambda o, e, c: None if "Could not resolve" in e and len(c) == 1 else f"stderr {e!r}, {len(c)} reads")
case("not logged in is an error", [quiet, "logged-out"], 1, "",
     check=lambda o, e, c: None if "gh auth login" in e else f"stderr {e!r}")
case("bad credentials are an error", ["bad-token"], 1, "",
     check=lambda o, e, c: None if "HTTP 401" in e else f"stderr {e!r}")
case("host, owner, repo and number reach gh", [quiet], 8, "",
     url="https://ghe.example.com/Org/repo.name/pull/42/files",
     check=lambda o, e, c: None if (c[0][c[0].index("--hostname") + 1] == "ghe.example.com"
                                    and "owner=Org" in c[0] and "repo=repo.name" in c[0] and "number=42" in c[0])
     else f"args {c[0]}")
case("not a PR URL", [quiet], 2, "", url="https://github.com/acme/widgets/issues/7")
case("bad duration", [quiet], 2, "", "--timeout", "6 hours")

print(f"\n{failures} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
