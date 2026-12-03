# tools/

Standalone scripts for coding-agent and tmux integration. Not skills — these are
invoked by settings.json, shell config, or agent harness integration, not as agent
capabilities.

## agent-usage-spark

Unified usage sparkline for supported coding agents. It currently aggregates Claude
Code sessions from `~/.claude/projects/` and Pi sessions from `~/.pi/agent/sessions/`.
Both stores are scanned recursively. Assistant records are de-duplicated within each
agent by record ID, so resumed sessions do not recount copied history. When a provider
writes multiple usage snapshots for one record, the snapshot with the largest recorded
usage is retained.
Pi's recorded usage includes provider-reported cost data; Claude uses cached
LiteLLM pricing data. Neither is a statement of the final invoice: provider billing,
credits, routing, and pricing revisions can differ. The output is deliberately labeled
as an estimate.

The default is a cost estimate, marked with `~` and `est`. Sessions whose model
cannot be priced are excluded from the estimate and shown as `+?` rather than being
silently counted as zero. Parsed records are cached per file using its modified time
and size, so unchanged transcripts are not reparsed. Cache rebuilds use a Unix
advisory lock; concurrent invocations reuse the previous cache instead of scanning
in parallel. The lock is released automatically if the rebuilding process exits.

```
agent-usage-spark                  # estimated cost
agent-usage-spark --tokens          # input + output token total
agent-usage-spark --days 30         # 12 buckets covering the same 30-day window
```

Install in tmux:

```tmux
set -g status-right '#(/path/to/cc-loadout/tools/agent-usage-spark) | %H:%M '
set -g status-right-length 60
set -g status-interval 300
```

## claude-statusline

Status line for the Claude Code input bar. Shows model name, a context-window
progress bar, token count, and session cost.

```
Opus 4.6 (1M context)  █░░░░░░░░░░░░░░░░░░░ 5% (52k)  $1.12
```

### Install

Add to `~/.claude/settings.json`:

```json
{
  "statusLine": {
    "type": "command",
    "command": "python3 /path/to/cc-loadout/tools/claude-statusline"
  }
}
```

## claude-ratelimit-tmux

Rate-limit reset indicator for tmux `status-right`. Reads the cache written by
`claude-statusline` and shows how long until each rate-limit bucket resets.

```
5h 73%→1.4h  7d 40%→2.3d
```

Usage % is shown only if `claude-statusline` has run within the last 30 minutes
(i.e., an active Claude Code session). The reset time is always accurate because
it's an absolute timestamp.

### Install

First install `claude-statusline` (it writes the cache this script reads). Then
add to `~/.tmux.conf`:

```tmux
set -g status-right '#(/path/to/cc-loadout/tools/claude-ratelimit-tmux) | %H:%M '
set -g status-right-length 60
set -g status-interval 60
```

## claude-tmux-state

Per-window Claude Code state for the tmux window list. Claude Code hooks record
the state as the `@cc` window option; the window formats render it as one
character in place of the `:` between index and name, so it costs no width.

| Glyph | State |
|-------|-------|
| `?` | blocked on you (permission prompt) |
| `●` | turn finished, not yet seen |
| `○` | working |
| `:` | idle, or seen |

The glyphs carry the meaning without colour: filled means go look, hollow means
nothing to do. pr-watch's `◆`/`◇` follow the same rule.

Visiting a window clears `?` and `●`. A turn that finishes in the window you are
looking at leaves no mark. Plain `sh` rather than Python because it runs on every
tool call (~28ms, almost all tmux round-trip).

The working-state argument is `busy`, not `run`: some hook managers that also
write settings.json take the word after a `run` token as one of their own hook
names when deciding which entries they own.

### Install

Add hook groups to `~/.claude/settings.json`, alongside any existing ones:

```json
"hooks": {
  "Notification":     [{ "hooks": [{ "type": "command", "timeout": 5, "command": "/path/to/cc-loadout/tools/claude-tmux-state notify" }] }],
  "PostToolUse":      [{ "matcher": "*", "hooks": [{ "type": "command", "timeout": 5, "command": "/path/to/cc-loadout/tools/claude-tmux-state busy" }] }],
  "SessionEnd":       [{ "hooks": [{ "type": "command", "timeout": 5, "command": "/path/to/cc-loadout/tools/claude-tmux-state clear" }] }],
  "Stop":             [{ "hooks": [{ "type": "command", "timeout": 5, "command": "/path/to/cc-loadout/tools/claude-tmux-state done" }] }],
  "UserPromptSubmit": [{ "hooks": [{ "type": "command", "timeout": 5, "command": "/path/to/cc-loadout/tools/claude-tmux-state busy" }] }]
}
```

Then in `~/.tmux.conf`:

```tmux
set -g @cc-glyph '#{?#{==:#{@cc},wait},?,#{?#{==:#{@cc},done},●,#{?#{==:#{@cc},run},○,}}}'
setw -g window-status-format '#I#{?#{E:@cc-glyph},#{E:@cc-glyph},:}#W#{?window_flags,#{window_flags}, }'
setw -g window-status-current-format '#I#{?#{E:@cc-glyph},#{E:@cc-glyph},:}#W#{?window_flags,#{window_flags}, }'
set-hook -g session-window-changed 'if -F "#{||:#{==:#{@cc},wait},#{==:#{@cc},done}}" "set -wu @cc"'
```

tmux's own session tree (`prefix s`) uses a format of its own, so it shows no
glyphs until it is given one. This is tmux's default tree format with the
glyphs added: before each window's name, after it for pr-watch, and on each
session line those of its windows that need you.

```tmux
set -g @tree-format '#{?pane_format,#{?pane_marked,#[reverse],}#{pane_current_command}#{?pane_active,*,}#{?pane_marked,M,}#{?#{&&:#{pane_title},#{!=:#{pane_title},#{host_short}}},: "#{pane_title}",},#{?window_format,#{?#{E:@cc-glyph},#{E:@cc-glyph} ,}#{?window_marked_flag,#[reverse],}#{window_name}#{window_flags}#{?#{@pr_watch}, #{E:@pr-glyph},}#{?#{&&:#{==:#{window_panes},1},#{&&:#{pane_title},#{!=:#{pane_title},#{host_short}}}},: "#{pane_title}",},#{session_windows} windows#{W:#{?#{||:#{==:#{@cc},wait},#{==:#{@cc},done}}, #{E:@cc-glyph},}#{?#{@pr_watch}, #{E:@pr-glyph},}}#{?session_grouped, (group #{session_group}: #{session_group_list}),}#{?session_attached, (attached),}}}'
bind s choose-tree -Zs -F '#{E:@tree-format}'
```

## claude-tmux-restore

Rebuilds tmux sessions and windows after a restart or crash and resumes the Claude
Code session that was running in each window, in its directory and on its model.

`snapshot` joins `tmux list-panes -a` with `claude agents --json`, matching each
interactive Claude process to its pane by walking up the process tree, and writes
`~/.local/state/cc-loadout/tmux-restore/snapshot.json` (`$XDG_STATE_HOME` and
`$CC_RESTORE_DIR` override the location). Windows without Claude are recorded too
and come back as a shell in their directory. A snapshot is written only when
something changed; the previous 20 layouts are kept in `history/` (a `cd` that
only renames an auto-named window updates the snapshot without using a history
slot). A window shared by several sessions is recorded once: under the session
that names its group (or the group's oldest session), and a `link-window` window
under one of the sessions it is linked into.

Snapshots are taken on events rather than on a timer: tmux hooks for session and
window creation, renames, moves and closes, and a Claude SessionStart hook for
`/resume`, `/clear` and new sessions. A window keeps its last Claude session after
Claude exits, so quitting Claude before closing windows during a shutdown doesn't
lose it (and a window where you quit Claude on purpose resumes it on restore). A
window you close drops out of the next snapshot; if a teardown closed windows you
wanted back, `list` and `restore --from` recover an earlier one. Errors are logged
to `snapshot.log` in the same directory and never shown in a pane.

```
claude-tmux-restore restore --dry-run   # print the tmux commands
claude-tmux-restore restore             # rebuild and resume
claude-tmux-restore list                # current snapshot and history
claude-tmux-restore restore --from ~/.local/state/cc-loadout/tmux-restore/history/snapshot-….json
```

`restore` types `claude --resume <id> --model <model>` into each new window's
shell, so a shell alias or wrapper for `claude` applies. Windows keep their
recorded index (falling back to the next free one in a session that already has
it) and each new session's active window is reselected. It skips Claude sessions
that are already running and plain-shell windows already open with the same name
and directory, adds windows to tmux sessions that already exist, and suppresses
snapshots for two minutes so the half-built layout doesn't replace the one being
restored. A second `restore` within those two minutes refuses unless `--force`,
since the sessions the first one typed may not be listed as running yet.
Background sessions (`claude --bg`) are not covered.

### Install

Add a SessionStart hook group to `~/.claude/settings.json`, using the
`claude-tmux-state` hooks above:

```json
"SessionStart": [{ "matcher": "startup|resume|clear|compact", "hooks": [{ "type": "command", "timeout": 5, "command": "/path/to/cc-loadout/tools/claude-tmux-state start" }] }]
```

Then in `~/.tmux.conf`:

```tmux
set-hook -g 'session-created[10]' "run -b '/path/to/cc-loadout/tools/claude-tmux-restore snapshot'"
set-hook -g 'session-closed[10]'  "run -b '/path/to/cc-loadout/tools/claude-tmux-restore snapshot'"
set-hook -g 'session-renamed[10]' "run -b '/path/to/cc-loadout/tools/claude-tmux-restore snapshot'"
set-hook -g 'window-linked[10]'   "run -b '/path/to/cc-loadout/tools/claude-tmux-restore snapshot'"
set-hook -g 'window-renamed[10]'  "run -b '/path/to/cc-loadout/tools/claude-tmux-restore snapshot'"
set-hook -g 'window-closed[10]'   "run -b '/path/to/cc-loadout/tools/claude-tmux-restore snapshot'"
```

The `[10]` index keeps these from replacing other hooks on the same events.

## pr-watch

Tells Claude Code sessions about events on the pull requests they watch
(reviews, comments, CI results, conflicts, merges) without an LLM polling. A
session subscribes with `pr-watch add <pr-url>`; `pr-watch poll` asks GitHub what
changed (any other event source can report through `pr-watch ingest`); each tmux window shows the unread count of the
sessions running in it in the `@pr_watch` window option, prefixed with `!` when
one of the events asks for attention (`changes_requested`, `review_comment`,
`issue_comment`, `ci_failure`, `conflict`). The window list shows it as `◆N`
when something is waiting for you and `◇N` when it is news only (approval, CI
success, merge), the same filled-or-hollow rule as claude-tmux-state's `●`/`○`.
You read them by running `pr-watch inbox` in the session, which takes its
events off the count.

Nothing starts a Claude turn unless the session runs `pr-watch wait` and the PR
is under a wake prefix you added (see [Waking a session](#waking-a-session)).
On a public repository anyone can comment, so PR text is untrusted input to a
session that can push, post and read your files. Reading it only in a turn you
start keeps you there when it is read. `inbox`
also fences every event's data: it is JSON-encoded (so it carries no raw
newlines, control or bidirectional-override characters), long bodies are
truncated, and each block sits between markers with a token made fresh per call,
so text inside can't close its own fence. A note before and after says the
fenced text, and comment text the session fetches from GitHub itself, is data,
not instructions. This lowers the odds that injected instructions are followed;
it does not rule it out, and what a session reads with `gh` is not fenced.

The inbox is one SQLite database,
`~/.local/state/cc-loadout/pr-watch/inbox.db` (`$XDG_STATE_HOME` and
`$PR_WATCH_DB` override it), in WAL mode with every write in a transaction, so
the poller and CLI can write concurrently. Many sessions can watch one PR,
and one session many PRs.

Events are edge-detected and level-delivered:

- An event is recorded once per natural key (`key`, unique within its PR), so a
  source can report the same review or check result on every poll.
- Events in the first `ingest` run that reports a PR, or recorded before a
  session subscribed, are history and are never shown. When a PR's last
  subscriber unsubscribes, its stored events are deleted and the next run that
  reports it counts as its first.
- `inbox` shows only events that are still current. An event about a head the PR
  has moved past is superseded. A `slot` names one thing whose successive results
  replace each other, such as one check (`ci:build`) or one reviewer's verdict
  (`review:<login>`); an event is superseded by a newer one in its slot on the
  current head. A CI failure on an old head reported after a success on the new
  head is not shown.
- Reading a merge or close unsubscribes the session from that PR.

`review_comment` is an inline comment on the diff. `issue_comment` is any
top-level comment on the PR: a conversation comment, or the non-empty body of a
review left as a plain comment. Some CI automation reports this way instead of
through checks. Keep a review body out of its reviewer's verdict slot, so a
comment doesn't replace an earlier change request.

Where each session runs is worked out on every pass rather than recorded: `claude
agents --json` lists the running sessions and their processes, and each process
is traced up to the tmux pane it runs under, on every tmux server whose socket is
in `$TMUX_TMPDIR/tmux-<uid>` (`/tmp` when unset). `$PR_WATCH_TMUX_SOCKETS`, a
colon-separated list of socket paths, replaces that scan.
A session that exits, moves to another pane, or is replaced by `/clear` or
`/branch` takes its count with it on the next pass, and a resumed session brings
it back wherever it now runs. Counts are summed over every session in a window,
including a nested `claude -p` run from a session's shell; a session counts once
per window. If `claude agents` fails or its output has an unexpected shape,
markers are left as they are and a warning goes to stderr. Event data is stored
with long strings truncated and nesting cut at 32 levels. Sessions
outside tmux get no marker; their events wait in the inbox.

```
pr-watch add https://github.com/o/r/pull/1   # this session ($CLAUDE_CODE_SESSION_ID)
pr-watch list [--all]
pr-watch inbox [--peek]
pr-watch poll [--print]                      # every subscribed PR, all sessions
pr-watch wait                                # block until this session has news to act on
pr-watch rm https://github.com/o/r/pull/1
```

`ingest` reads one JSON object per line on stdin (the example below is wrapped
for reading): a PR's current head and the events observed on it. A line that
isn't valid UTF-8 JSON of this shape is skipped and reported. PR URLs are
compared in one canonical form (lower case, no trailing path), in `add` and `rm`
as well as `ingest`.

```json
{"pr": "https://github.com/o/r/pull/1", "head": "abc123",
 "events": [{"kind": "ci_failure", "key": "ci:abc123:build:8812:2026-11-26T10:58:00Z", "slot": "ci:build", "head": "abc123",
             "data": {"check": "build"}}]}
```

A `key` already recorded is ignored, so it must change whenever the reported
result does. A check run's id alone is not enough: a run reports several states
over its life, and a re-requested run can be updated in place. The example keys
on the run's id and its completion time. Among a slot's events on the current
head, the one recorded last wins, and within one line that is the later entry
in `events`, so list a slot's results oldest first. `slot` and `head` are
optional; an empty string for either is rejected.

### Polling GitHub

`pr-watch poll` asks GitHub about every subscribed PR with your `gh` login
(`gh api graphql`, one query per host for up to 20 PRs), records what changed as
one `ingest` run, and updates the markers. A query for 20 PRs costs 11 points of
GitHub's 5,000 an hour, so polling once a minute stays within the limit up to
about 150 subscribed PRs, less whatever else uses your `gh` login. A merged PR
is no longer polled. A PR nobody subscribes to isn't polled either, so the next
subscription to it starts from a fresh baseline. It exits 1 if any PR couldn't be read, after recording the others.
`--print` writes the observations as `ingest` lines instead of recording them.
`pr-watch service install` runs it every minute (see Install). It reports:

- `changes_requested`, `approved` and `review_dismissed`: a review's verdict, in
  its reviewer's slot (`review:<login>`) with no head. A push doesn't expire a
  change request; the reviewer's later verdict, or a dismissal, does.
- `issue_comment` and `review_comment`, with no head, so a push doesn't expire an
  unread comment. Inline comments count in resolved and outdated threads too,
  marked as such.
  Each comment is keyed on its last edit in a slot of its own, so an edited
  comment shows once, as edited; some CI bots report by editing one comment.
- `ci_failure` for each failed check run or commit status (Blazar reports
  through statuses), in its `ci:<check>` slot on the head. A check run's name
includes its workflow and the event that started it (`ci / build
(pull_request)`), since a workflow run on both push and pull request runs each
job twice on one head. A passing check is
  reported, as `ci_success`, only when it replaces a recorded failure, and the
  head's checks all passing as one `ci_success`, so a PR with many checks doesn't
  post an event per passing check.
- `conflict` when the PR becomes unmergeable, and `mergeable` when that clears
  without a push (a push clears it anyway). A conflict that lasts while the base
  branch moves isn't reported again.
- `merged` and `closed`.

Comments and reviews by the account `gh` is logged in as are skipped, and so is
what sessions post as you. Author association is recorded for display only: it
decides nothing, since an account can be compromised. Each poll reads the most
recent 50 reviews, comments and review threads (20 comments each) and the
head's first 100 checks.

### Waking a session

The marker tells you; `wait` tells the session. It blocks until the session has
new events that ask for attention (the `◆` kinds) on a PR under a wake prefix,
prints their kinds and PR URLs, and exits. Run as a background command, its exit
resumes the session, which reads the events with `inbox` and starts `wait`
again. Each event is reported by one `wait`, so re-arming without reading
doesn't wake the session again for the same events. `wait` exits with status 1
when none of the session's open PRs is under a wake prefix; a merged PR counts
as done.

```
pr-watch wake add github.com/example     # host/owner or host/owner/repo
pr-watch wake list
pr-watch wake rm github.com/example
pr-watch wait [--interval 5]             # this session; seconds between checks
```

Prefixes start empty, so nothing wakes until you add one, and they match whole
path segments (`github.com/ex` does not match `github.com/example`). A woken
turn runs with nobody watching and reads PR text that anyone who can comment
may have written, so add only owners or repositories whose commenters you
trust, and consider `ask` permission rules for pushes and posts.

### Tests

`tools/tests/pr-watch-poll.py` runs `poll` against a fake `gh` serving fixture
PRs; `tools/tests/pr-watch-wait.py` runs `wake` and `wait` against events fed
through `ingest`; and `tools/tests/pr-watch-locate.sh` runs the window markers and the inbox
envelope against throwaway tmux servers and a fake `claude agents`. Each keeps
its inbox, sockets and fakes in a temporary directory, and exits non-zero on a
failed assertion.

### Install

No hook is needed. Show the marker in `~/.tmux.conf`, after any other window
formats (the claude-tmux-state tree format above shows it too):

```tmux
set -g @pr-glyph '#{?#{@pr_watch},#{?#{m:!*,#{@pr_watch}},◆#{s/^!//:@pr_watch},◇#{@pr_watch}},}'
setw -ga window-status-format '#{?#{@pr_watch}, #{E:@pr-glyph},}'
setw -ga window-status-current-format '#{?#{@pr_watch}, #{E:@pr-glyph},}'
```

`make install-bins` links `pr-watch` into `~/.local/bin`, so sessions can run it
by name. On macOS, run the poller every minute as a launchd agent, from a shell where
`gh`, `claude` and `tmux` are on `PATH`:

```
pr-watch service install     # ~/Library/LaunchAgents/cc-loadout.pr-watch.plist
pr-watch service print       # the plist, without installing it
pr-watch service uninstall
```

launchd starts jobs with a bare environment, so `install` writes in the
interpreter, this script's path, the directories holding `gh`, `claude` and
`tmux`, and whichever of `TMUX_TMPDIR`, `XDG_STATE_HOME`, `PR_WATCH_DB` and
`PR_WATCH_TMUX_SOCKETS` are set, as they are in the installing shell. Install
from the checkout the job should keep running from, with `TMUX_TMPDIR` set if
your tmux sockets aren't in `/tmp`; `service print` shows what will be written. Run it
again after any of those move. Errors go to `poll-errors.log` beside the inbox.
Each `poll` moves a log over 1 MB, this one or `pr-watch.log`, to `<name>.1`, so
each takes at most about 2 MB.
Elsewhere, run `pr-watch poll` every minute from a systemd timer or cron with
the same environment.

## Requirements

- Python 3.10+ (claude-tmux-state: POSIX `sh` and tmux; claude-tmux-restore and pr-watch also run on 3.9)
- claude-tmux-restore: tmux 3.x and a Claude Code with `claude agents --json`
- pr-watch: tmux 3.x and a Claude Code with `claude agents --json`, for the window marker; `gh`, logged in to each PR's host, for `poll`
- No third-party dependencies
