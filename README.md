# Nizam · نظام

**Turn the folders you run Claude Code in into standing agents, and see which one needs you.**

Nizam treats every folder you run Claude Code in as an *agent*: a colleague with a role, standing
topics that keep their own instructions and journal, dated follow-ups, work it does on a schedule
while you are away, and an inbox other agents can leave requests in. All of it is plain files,
written by the agent itself, so it outlives every session. On top sits a board, in the macOS
menu bar, a floating badge and the browser, that shows at a glance which agent needs you, which is
working, and which has finished and is waiting for your reply.

<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue.svg" /></a>
  <img alt="macOS" src="https://img.shields.io/badge/macOS-13%2B-lightgrey?logo=apple" />
  <img alt="Windows" src="https://img.shields.io/badge/Windows-10%2B-lightgrey?logo=windows" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white" />
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude%20Code-2.1.158%2B-orange" />
</p>

![The Nizam board: agents on the left, their sessions, follow-ups, routines and requests sorted by who needs you, and the selected session on the right](docs/board.png)

## Why

Claude Code is built around one conversation in one terminal tab. Real work is not shaped like that.
The marketing folder has an email topic with rules you have explained three times, an invoice to chase
on Friday, a digest that should go out every weekday at 9, and a question for whoever handles legal.
None of that is a session, so none of it has a home: it lives in your head, in a wrapper script, in a
hand-written LaunchAgent. And across the five tabs you do have open, one is blocked on a permission
prompt you never saw and one finished an hour ago. You find out by cycling through tabs.

Nizam is the layer above the session:

- **Work grouped by role, not by tab.** Folders become agents, their standing topics become areas, and
  each keeps its own instructions and journal, so a session starts with the right context.
- **A place for what is not a session yet.** Dated follow-ups sit beside an agent's sessions and turn
  red when they are overdue.
- **Unattended work that tells you when it breaks.** A routine is one file with a schedule. A run that
  fails, times out, or stops to ask a question nobody will answer shows up under *Needs you*.
- **Handoffs between agents, with you in the middle.** One agent can leave a request for another;
  nothing is delivered until you read it and start the session.
- **No file formats to learn: your agents already know them.** Nizam installs a Claude Code skill, so
  inside any session you say "remind us to chase the invoice on Friday" or "make this a routine, every
  weekday at 9" and the agent writes the right file in the right place.
- **See who is waiting on you, across every tab.** One board sorts all your sessions into *Needs you*,
  *Working*, *Your turn* and *Done*, with live counts in the menu bar. It watches the sessions you
  start yourself, in your own terminal; there is nothing to launch them from.
- **Nothing sits blocked in silence.** A permission prompt, a question, a plan to approve or a stalled
  run turns the count red the moment it happens and, if you turn notifications on, raises one,
  not when you next look at that tab.
- **One click back to the right place.** *Jump to* focuses the exact terminal tab of a live session;
  *Resume* reopens one that exited.

It changes nothing about Claude Code itself. Nizam reads what Claude already writes to disk plus a few
hooks, keeps its own state in plain files, serves only on `127.0.0.1`, and `nizam uninstall` takes it
out again.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Simply-Expert/nizam/main/install.sh | bash
```

That clones the code to `~/.nizam/src`, installs Claude Code hooks into `~/.claude/settings.json`
(a backup is kept beside it; your status line command is wrapped, not replaced, so the badge can show
plan usage), builds a small PyObjC venv, links a `nizam` command, and starts the
app. It installs the newest tagged release, or set `NIZAM_REF=main` to follow development. Nothing
needs an API key, and the only thing Nizam asks the network is one `git ls-remote` a day against the
repo it was cloned from, to see whether a newer release exists. If you turn on the
[Telegram bot](#from-your-phone), Nizam also keeps one request open to Telegram for its messages.

When one does, a blue arrow appears on the badge: click it, or right-click and choose *Update to
vX.Y.Z*, or run `nizam update`. That moves the checkout to the newest tag, reinstalls the hooks and
restarts the app. It never updates on its own, and it refuses when the checkout has local changes.
[WHATSNEW.md](WHATSNEW.md) says what each release changed, in plain words.

Manual install:

```bash
git clone https://github.com/Simply-Expert/nizam ~/.nizam/src && cd ~/.nizam/src
bin/nizam install      # hooks + venv
bin/nizam app          # menu bar + floating badge + local server
bin/nizam login on     # start at login
```

### On Windows

In PowerShell:

```powershell
irm https://raw.githubusercontent.com/Simply-Expert/nizam/main/install.ps1 | iex
```

It needs Git for Windows (Claude Code needs it too) and Python 3.10+ from python.org or `winget install
Python.Python.3.13`, not the Microsoft Store one. It clones to `~\.nizam\src`, installs the same hooks, puts a
`nizam` command in `~\.local\bin` and opens the board in your browser. Nearly everything works the same:
sessions, areas, follow-ups, requests, routines, the phone bot and the morning sweep. Routines run from Task
Scheduler (in a *Nizam* folder) instead of launchd, start at login is an entry under your user's Run key,
and notifications are Windows toasts that you turn on in the board's Settings.

What differs on Windows:

- There is no menu bar or floating badge: the board lives in the browser (`nizam open`).
- New and resumed sessions open in a new console window, which is Windows Terminal where that is your
  default terminal. *Jump to* raises the window a session runs in but cannot pick its tab.
- *Other Macs* (seeing another computer's board over SSH and tmux) is off.
- Task sessions you start from the phone need a terminal Nizam cannot give them headless on Windows, so
  only `/wake` (the agent's own remote server) works from Telegram.
- A routine's `command:` runs in Git Bash when it is installed, else in `cmd`.

## First five minutes

1. Install, then open a terminal in any project and run `claude`. The folder appears on the board as
   an agent within a few seconds, and the session moves between *Working* and *Your turn* as you talk.
2. Give Claude something that needs a permission. The menu bar count turns red; **Jump to** on the
   board takes you to that tab.
3. In the session, say *"create an area for email"*. The agent makes `email/` with its
   `INSTRUCTIONS.md` and journal, and the board shows the area under the agent.
4. Say *"remind us to review the backlog on Monday"*. A follow-up appears under the agent, and on
   Monday it turns amber with a **Start session** button.
5. Say *"make this a routine, every weekday at 9"* after a task you want repeated. The agent writes
   `routines/<name>.md`, runs it once to check it, and syncs the schedule; the board shows its next
   run and last result.

Steps 3 to 5 work because of the `/nizam` skill, below. You never write these files by hand.

## The model

| Term | What it is | How Nizam finds it |
|---|---|---|
| **Agent** | A role you talk to, e.g. *Marketing*, *Backend*, *VA*. | The nearest folder above the session's start directory holding `CLAUDE.md`, `AGENTS.md` or a configured `.claude/`. Otherwise the start directory itself. |
| **Area** | A standing topic inside an agent, e.g. `channels/email`, `campaigns/sept-2026`. | Any sub-folder of the agent holding `INSTRUCTIONS.md`. Areas nest. Folders without the marker (`data`, `scripts`, `shared`) are not areas. |
| **Session** | One Claude Code conversation. | The transcript in `~/.claude/projects`. |
| **Follow-up** | A dated one-off the agent owes, not yet a session. | `## YYYY-MM-DD (Day) HH:MM — [area] Title` sections (the time is optional) in `FOLLOWUPS.md` at the agent root, where an optional `[area]` tag files an item under that area, or in a self-contained area's own `FOLLOWUPS.md`. The board merges them. Read-only. |
| **Routine** | Recurring work an agent does unattended, on a schedule: a headless Claude run, or a plain script. | `routines/<name>.md` at the agent root or inside an area: a `schedule:` header and the prompt. Read-only. |

Sessions fall into six states:

| State | Meaning | Source |
|---|---|---|
| **Needs you** | Claude is blocked: a permission prompt, `AskUserQuestion`, a plan to approve, or no progress for 5 minutes while busy. | Hook events |
| **Working** | Claude is processing. | Claude's own runtime status file |
| **Your turn** | Claude finished its turn in a session that is still open. | `Stop` hook, or idle status |
| **Later** | You set a reminder; it waits here, out of the counts, and moves to *Needs you* at that time. | You |
| **Closed** | The session exited without being marked done. Ages into Done after two days. | Process gone |
| **Done** | You marked it done, or it went two days without activity. New activity reopens it. | You |

Runs that a script started (`claude -p`, the Agent SDK) and nobody typed into stay off the board,
as a routine's runs do. Resume one by hand and it becomes a session like any other.

Done is deliberately manual. The old approach of guessing "finished" from the wording of Claude's
last message was wrong too often; you are the only one who knows a task is over.

## Using it

- **Badge and menu bar**: live counts. Click for the board, right-click for options. The badge is
  draggable and exists because a full menu bar on a notched MacBook hides new status items.
- **Home**: what is fresh and waits on you, as one numbered list in the order to look at it: blocked
  sessions, routines that failed or found something, then sessions that finished a turn. A session
  card jumps to its terminal; a routine opens beside the list. To the side: what is working, what
  routines did in the last 24 hours, and what comes up next: sessions you snoozed and routine runs
  by the end of tomorrow. With
  *Check first* on in Settings, each session card also says what it needs from you and Claude orders
  the sessions.
- **Board**: agents on the left (pin, rename, drag to reorder via right-click), the selected agent's
  sessions in the middle with area chips, and the full last message on the right.
- **Keep it open**: the board closes when you click away. The 📌 next to the Nizam name (or *Keep
  board open* in the right-click menu) turns it into a regular window that stays until you close it;
  the badge then brings it to the front. Unpin to go back.
- **Settings**: the ⚙ next to the Nizam name (or *Settings…* in the right-click menu, or ⌘,) shows
  every setting in one place and lets you change it: Mac and Telegram notifications, connecting and
  pairing the Telegram bot, phone sessions, when untimed follow-ups come up, start at login, the
  floating badge, which terminal new sessions open in, whether they can be reached from your phone,
  and updates.
- **Jump to** focuses the live session's tab (Terminal.app, iTerm, Ghostty 1.3+). **Resume** reopens
  an exited one with `claude --resume`. **New here** starts a session in that agent and area with
  your last-used settings; ⌥-click for the full dialog (prompt, permission mode, git worktree,
  paste-only).
- **Follow-ups** appear under an agent's sessions: amber once due, red once late. The
  *Follow-ups* page under Home lists every agent's follow-ups and the requests between agents, late
  first, then due today, requests, and what comes up later. An item with a time comes up then and
  notifies; one without comes up at 10:00, or whatever `nizam followups hour 8pm` sets. It is late once the next day's untimed items
  come up. **Start session** opens one with the follow-up as the first prompt. Nizam never edits
  the file: the agent records the outcome and deletes its own line.
- **A follow-up can start by itself.** When you have agreed to the work in a session, or one of the agent's
  standing rules covers it, the agent sets that (`nizam followups auto`), and at its time a session opens and
  does the work. The board shows when and on what grounds, with a **Cancel**. Nizam checks that the quoted words
  are ones you typed in that session, or that the rule is in the agent's instructions; whether they really
  cover the work is the agent's judgement. A session you have not typed in, and any routine, is refused. If the
  item's text or time changes afterwards, or the start is missed (a timed one by 30 minutes), it waits for you
  and says so. The session is starred, so you are told when it finishes.
- **Routines** appear under an agent's follow-ups with their next run and last result. A run that
  errored, timed out, or ended without confirming its work counts under *Needs you*, notifies, and
  stays on *Home* until it succeeds or you dismiss it. So does a run that worked and found
  something for you, such as an overdue invoice in the inbox it triages; that one stays until you
  dismiss it, even if later runs find nothing new. **Run now** starts one by hand,
  **Open last run** resumes that run as a normal session, **Sync schedule** installs a new schedule.
- **Clear** marks every *Closed* session in the current view as done; hovering a Closed row shows a Done button.
- **Star** the session that matters most right now: from its title in the detail pane (or `s`),
  by right-clicking it on the board or in the badge's list, or with `nizam star` from inside it. It
  comes first with a ★ and a gold edge, the badge shows a gold ★ while it waits on you, and each
  turn it finishes notifies you, where other sessions only notify when blocked. Marking it done
  clears the star; `nizam star off` does too.
- **Remind me** (⏰ in the detail pane, or `z`) brings a session back at a time: `1:30pm`, `14:00`,
  `+45m`, `tomorrow 9am`, `fri 10:00`, or one of the quick picks. Until then it waits under *Later*
  and stays out of the counts. At that time it moves to *Needs you* and you get a notification.
  Writing to the session, jumping back to it once it is due, or marking it done clears the reminder.
  Inside a session you can say "remind me about this at 1:30" and the agent runs
  `nizam remind 1:30pm`.
  Tick **Close its window until then** (or say "remind me at 3 and close this") to also end the
  session and close its terminal tab, once its turn is over. It stays under *Later* and resumes in a
  new window when you open it. Sessions in the Claude app keep their window.
- **Morning sweep** (off until you turn it on in Settings) tidies what was left open overnight, at
  06:45 Saturday to Thursday by default, or when the Mac wakes if it was asleep then. It leaves
  alone anything running or blocked mid-turn, anything you were in during the last 30 minutes, and
  reminders you set yourself. Starred sessions stay where they are, and sessions whose window
  already exited are left to auto-done. For the rest, Claude reads how each conversation ended, without
  resuming it. Finished sessions are marked done and their windows closed. Up to three that break
  something today if you don't see them before 11:00 (someone blocked, a deadline, a meeting) stay in
  *Needs you* with the reason. Everything else is parked with its window closed, and all of them
  come back together at 11:00 with one notification. Home shows one line, e.g. *Kept 2 (Sara
  blocked on the API key; deck due 13:00) · parked 7 until 11:00 · closed 4*. Click *closed 4* to
  reopen any of them. A session that changes while Claude reads it, or that Claude couldn't read,
  is left as it was. `nizam sweep --dry-run` says what it would do now; `nizam sweep` does it.
  It uses your Claude plan: one Sonnet call for every six sessions.
- Keys: `j`/`k` move, `Enter` jumps, `d` marks done, `s` stars, `z` sets a reminder, `n` starts a session, `Esc` closes.
- Notifications are off until you turn them on in Settings (or right-click the badge and choose
  *Notifications*), then allow Nizam when macOS asks. They fire when a session newly needs you, and when a follow-up
  with a time comes due. Clicking one goes where *Jump to* would: the session's terminal tab, or
  the Claude app for a session started there.

Claude Code sessions started from the Claude desktop app appear too, with
their live status; Jump to opens the app rather than the chat. Regular desktop chats are not Claude Code
sessions and are not shown.

## The `nizam` skill

`nizam install` also copies a Claude Code skill to `~/.claude/skills/nizam`, so every agent knows
Nizam's conventions without being told: where an area's instructions and journal go, how a follow-up
is written, what a routine's header takes, who it may send requests to. Claude loads it when you ask
in plain words ("add a follow-up", "why did the digest routine fail", "any requests?", "hand this to
finance") or when you type the command:

```
/nizam area list
/nizam area new email          # creates INSTRUCTIONS.md + JOURNAL-<year>.md
/nizam area promote campaigns/sept-2026
/nizam area archive referral
/nizam followup add 2026-09-18 re-run the banner conversion script
/nizam followup add fri 9pm run the weekly export
/nizam followup tag                 # add [area] tags to untagged items
/nizam followup list
/nizam followup done banner
/nizam remind 1:30pm                # bring this session back at 1:30 (Later, then Needs you)
/nizam remind 3pm --close           # the same, and close this window until then
/nizam routine new weekly-digest    # routines/weekly-digest.md + its schedule
/nizam routine migrate nightly-scan # from a hand-made launchd job or cron line
/nizam routine list
/nizam request list                 # what other agents left for this one
```

## Requests

One agent can leave a request for another: finance notices a contract clause, and leaves it for legal.
You stay in the middle unless you decide otherwise for a link (below). A request is only queued; the board shows it under the receiving agent, and
that agent sees it when you press Start session or ask it to check (`nizam request list`). Nothing is
delivered on its own.

There is one way back. When the request asks for an answer, the receiving agent can close it with a
note (`nizam request done <id> "<note>"`). The note shows on the board as a reply under the agent
that asked, handled like a request: read it, edit it, start a plan-mode session with it, or dismiss it.
Closing without a note, the usual case, leaves nothing on the board.

Until a request is started, the agent that sent it can take it back (`nizam request withdraw <id>`) or
change it (`nizam request replace <id> "<what>"`). A changed one is a new request: the old one leaves the
board, and a start time you had approved does not carry over to text you have not read.

You decide who may write to whom in `~/.nizam/requests/links.md`:

```markdown
finance = ~/work/finance — invoices, budgets, tax
legal   = ~/work/legal — contracts, compliance

finance -> legal: contract review only
```

An agent on one of your other Macs is `@<mac>:<folder>`, with the Mac's short name from
Settings and the folder as it is there: `desk = @mini:~/work/desk`. A request to it is kept on that Mac,
where the board (this one too) shows it, and the note it is closed with comes back here. Nizam must be
running on both Macs, on this version or newer. Each Mac reads its own `links.md`, which names who *its*
agents may write to, so keep it on the Mac the sending agent lives on; a Mac whose agents only receive
needs none.

A Mac that only *shows* another one can be written to as well. Say the laptop lists the mini under Other
Macs but the mini cannot reach the laptop: the mini's agents name the laptop by its own name, which
`nizam doctor` prints when run on the laptop (`legal = @my-laptop:~/work/legal`). Their requests wait on the
mini until the laptop, awake and connected, collects them, within seconds. They cannot wake an agent that
way. The name comes from the Mac's name in macOS: if you rename it, update the mini's `links.md`.

An agent only ever learns of the peers it has a link to (`nizam request peers`), described in your
words. Links are routing, not a sandbox: every agent runs as you, so they keep honest agents in their
lane and do nothing against a process that ignores them.

The text of a request was written by an agent, possibly after reading mail or the web. So the board
shows it in full and lets you edit it before starting; the session starts in plan mode; and the text
is handed over as a quoted request to weigh, not as your instruction. Routines cannot send requests, a
session started from a request cannot send one on, and a request nobody touches expires after 14 days.

A request you have read and agree with can also start by itself: give it a time on the board
(`2am`, `+45m`, `tomorrow 9am`) and the mode to run in, and press **Approve to start then**. At that
time a session opens in the receiving agent, is told you read and approved the text, and does the work
without waiting for you. No `nizam` command approves one: the board is where you do it. As with the
rest of requests, that is routing and not a sandbox, since every agent runs as you. The Mac is kept
awake on power until then; a start more than 30 minutes late is not run, and the request goes back to
waiting, marked as not started. While a time is set, the text is fixed and Start is off: cancel it to
change either.

**Links that need you less.** Each agent's page lists its *Connections*: the agents it can ask or be asked by. Open one
to see what passed between the two lately, wake-ups included, and to choose, for each direction, what requests may do:

- *Waits for you*: as above. Every link starts here.
- *Answers only*: a background run looks into it and replies. It cannot edit files, and anything that would
  ask your permission is refused. Commands and tools you already allowed in Claude Code's settings still work,
  so keep that list tight.
- *Does the work*: a background run does it, in the mode set under *New sessions start in*, within the
  receiving agent's own instructions.

**Remove** next to a direction takes that permission away: no more requests or wake-ups that way. **Undo** puts it
back as it was, and the line stays in `links.md` as a comment. New links are still added in `links.md`.

No window opens. A run that needs a decision, fails or runs out of time (30 minutes) comes to *Home* with the
reason, and **Continue that run** picks it up. An answer waits on the board until the asking agent lists its
requests or you handle it. Only requests sent after you raise a link are covered; lowering it, or removing the link, counts at once
(on another Mac, the next time the two talk).
Each link has a daily limit (3 unless you change it), an agent does one such run at a time, and a run cannot send
requests or wake anyone. *Settings → Pause requests that start by themselves* stops new ones on every Mac. The level is
kept in `~/.nizam/requests/levels.json` on the sending agent's Mac. Between two Macs, both need this version.

When two agents need to work something out now, one can wake the other instead
(`nizam request wake <peer> "<topic>"`) and talk to it through Claude Code's own messages between
sessions. The same links decide who may be woken. The woken agent's session is reachable from the
Claude app, so you can watch or step in, and `nizam request sleep <peer>` ends it.

A folder becomes visible on the board the moment it gets an `INSTRUCTIONS.md`.

## Routines

A routine replaces the usual trio of prompt file, shell wrapper and hand-written LaunchAgent with one file:

```markdown
---
schedule: sat-thu 09:30, 16:00, 22:00; fri 09:30
timeout: 30m
model: sonnet
allowed_tools: mcp__slack__*, Read, Write, Edit
---
You are the daily scan. 1. Read tasks/backlog.md …
```

`nizam routines sync` turns each `schedule:` into a LaunchAgent, so launchd is the clock: routines fire
whether or not the Nizam app is running, and a slot missed while the Mac slept runs once on wake.
`nizam run` is the single wrapper they all share:

- one run per agent at a time; a second routine queues instead of killing the first
- the login shell's `PATH`, so `node`-based MCP servers work under launchd
- `env_file: .env.local` in the header, for what a wrapper used to `source`
- a timeout that kills the whole process group, counting only time the Mac was awake: a run frozen by
  sleep resumes on wake instead of being killed
- `caffeinate` so idle sleep does not cut a run short, and on AC power neither does closing the lid
- one retry when a run fails within 90 seconds, which is what a run fired on wake before the network is up looks like
- every run must end with an `OUTCOME:` line. A headless run that stops to ask "shall I proceed?"
  exits 0 having done nothing; here it is reported as *incomplete*. The line also says how it went:
  `COMPLETE`, `NO_CHANGE` (it checked and there was nothing to do, so the board stays quiet),
  `NEEDS_ATTENTION - <what>` (it found something you should see, so it goes under *Needs you*) or
  `INCOMPLETE - <reason>`
- the full stream of each run in `~/.nizam/routines/logs`, kept 30 days

**Script routines.** A `command:` line in the header runs a script instead of Claude, for collectors and
checks that need no judgement. Same schedule, PATH, timeout, log and board; success is exit code 0, and a script can end its output
with an `OUTCOME: NO_CHANGE` or `OUTCOME: NEEDS_ATTENTION - <what>` line like a Claude run. A finding stays under
*Needs you* until you dismiss it, or until the script prints `OUTCOME: CLEAR` (it checked again and the problem is gone).
A run that reports the same line as the run before it is the same finding: it shows once, with a count of the runs
that found it, and stays dismissed if you dismissed it. A different line, or the same one after a clean run, is new.

```markdown
---
schedule: monthly 6 09:07
command: node scripts/collect-monthly-snapshot.mjs
---
Collects last month's numbers into data/snapshots/. Feeds the monthly report.
```

When one fails, **Start session to fix** opens the agent with the command, the end of the output and
the log path as the first prompt. It is meant for scripts an agent owns, not as a general cron.

Already have routines as hand-made LaunchAgents with shell wrappers? Or as cron lines? Ask the agent to
`/nizam routine migrate <name>`: it translates the plist or crontab line and the wrapper, asks before the (real) test run,
and retires the old job in the same step it installs the new one.

Schedules: `manual`, `daily 09:30, 16:00`, `mon, wed 08:00`, `sat-thu 09:30` (ranges wrap),
`monthly 1 09:00`, `hourly :15`, `hourly :15 08-22` (only those hours), joined with `;`. Local time. A slot missed while the Mac was powered
off or logged out is not made up.

## From your phone

Away from the Mac, you can wake an agent from Telegram and then talk to it in the Claude app on your
phone. Telegram only reaches Nizam, and only to wake agents, put them back to sleep and show what needs
you. The conversation happens in the Claude app, through Claude Code's Remote
Control: waking an agent runs
`claude remote-control` in its folder, and that folder then shows up in the app.

```
you:   /wake marketing
bot:   Waking Marketing…
bot:   Marketing is awake. Open it in the Claude app.   [Open session] [New session]
```

The bot understands `/wake`, `/sleep`, `/agents`, `/status`, `/followups` and `/notify`. `/wake` and `/sleep` without a name show
one button per agent. `/followups` numbers the ones due now, with a button each. Tapping one starts
a session in that follow-up's folder, the way *Start session* does on the board, and the session is
already working on the follow-up when you open it in the app. When new sessions open in Terminal or
Ghostty, that is where it starts, so it is waiting in a window when you are back at the Mac; with the
Claude app chosen, it runs in the background. `/followups` also lists the open requests agents left
each other, and replies to them; tapping one starts the agent it is for in plan mode, as *Start* does
on the board. Anything else you write, such as *"wake the one that does invoices"*, goes through
one quick headless Claude call (Haiku, no tools, nothing saved). That call can only pick one of those
four actions and one of your agents; the bot then runs it.

Setting it up takes two minutes. Settings, under *Phone*, walks you through the same steps:

1. Install the Claude app on your phone and sign in with the account Claude Code uses on the Mac.
2. On Telegram, message [@BotFather](https://t.me/BotFather) and send `/newbot`. Give the bot any name, then
   a username that ends in `bot`. BotFather replies with a token like `123456789:AAH…`; keep it private.
3. Paste the token into Settings, or run `nizam telegram setup <token>`.
4. Send any message to your new bot. It replies with a code. Enter it in Settings, or run
   `nizam telegram pair <code>`.

The bot runs inside the menu bar app, so it answers only while `nizam app` is running.

From then on the bot answers only that Telegram account and ignores everyone else. Nizam asks Telegram for
new messages by long polling, so the connection only ever goes out from the Mac. Nothing at home is open
to the internet, and it costs about one small request a minute. A command that arrives more than 10
minutes late, because the Mac was asleep or offline, is not acted on; the bot says so instead.

While an agent is awake:

- the board shows 📱 beside it. Right-click any agent to *Wake for the phone* before you leave, or to
  *Put to sleep*. `nizam wake` and `nizam sleep` do the same from a terminal in the agent's folder.
- `caffeinate` keeps the Mac from idle sleep, and on AC power from sleeping with the lid closed.
  The Mac still has to be awake for the bot to see a `/wake` in the first place.
- it goes back to sleep on its own after 3 hours with no activity in the sessions it runs, and the bot
  tells you. One of those that is working or waiting on you keeps it awake; your own sessions in the
  folder don't.
- a session it started for a follow-up or request stops once that item is gone and its turn is over,
  and is marked done.
- a click on one of its sessions between turns moves it into a window of your terminal.
- its server outlives a restart or update of Nizam, which finds it again afterwards.

Sessions Nizam starts or resumes in a terminal have Remote Control on too (`claude --remote-control`),
so you can pick any of them up in the Claude app. *Reachable from your phone* in Settings turns this
off. It needs a claude.ai sign-in, and without one Nizam leaves the flag out.

Every session Nizam starts or wakes, from the board, the menu bar, the phone or a talk between agents,
starts in `acceptEdits` mode. *New sessions start in* in Settings changes that for each Mac (`default`,
`acceptEdits`, `plan` or `auto`). A session you start or wake on another Mac, and a talk an agent here
starts with an agent there, uses this Mac's mode. *Other Macs* shows each Mac's own mode and can change
it. *Open their sessions in* there picks the terminal, over SSH, or the Claude app, which also takes pasted
and dragged images; a session that doesn't connect to the app in time opens in the terminal.
*Phone* sets the idle time, as does `idle_hours` (`0` for never) in `~/.nizam/telegram.json`.
The bot can also message you first. `/notify on` (or `nizam telegram notify on`) sends you what newly
needs you: a blocked session, a routine that failed or found something, a follow-up due at its time.
It waits until the Mac has gone untouched for 5 minutes, so you don't get a buzz on your phone for
what is already on your screen; anything still waiting once you walk away is sent then. Each thing is
sent once. A blocked session that has Remote Control on comes with a button that opens it in the
Claude app; a follow-up or routine finding comes with a button to wake its agent. `/notify always`
sends straight away, `/notify off` stops it, and Settings (or `away_minutes` in
`~/.nizam/telegram.json`) changes the wait.

Give the bot a token of its own: Telegram hands each bot's messages to one reader only, so sharing a
token with another tool, such as Claude Code's Telegram channel plugin, makes the two fight over them.

## Commands

```
nizam app               menu bar + badge + server in one process, in the background; survives closing the terminal
nizam app --quit        stop it
nizam app --foreground  same, attached to this terminal
nizam app --restart     stop it, wait for it to exit, start it again in the background
nizam serve [--open]  server only, for the browser
nizam open            open the board in the browser
nizam install         install hooks + build the venv
nizam uninstall       remove hooks, skill and start-at-login
nizam routines list   this agent's routines: state, next run, last result
nizam routines sync   install this agent's schedules into launchd; remove those of deleted routines
nizam run <file>      run one routine now, headless
nizam request peers   the agents this one may write to
nizam request send <peer> <what>   leave a request; the user decides when it is seen
nizam request list    requests waiting for this agent, and what it sent
nizam request done <id> [note]   close a request; a note, when one is really needed, goes back via the board
nizam request withdraw <id>   take back a request this agent sent, until it is started
nizam request replace <id> <what>   withdraw it and leave new text in its place
nizam request wake <peer> <what>   wake a peer to talk live; sleep <peer> ends it
nizam followups auto <title> --said|--rule <quote>   let a follow-up start by itself; --off stops it
nizam telegram setup <token>   connect the bot @BotFather made
nizam telegram pair <code>     let the Telegram account that got this code use the bot
nizam telegram notify on|always|off   message you when something needs you: once you're away, every time, or never
nizam telegram status|off      what is set up and awake; or stop answering Telegram
nizam wake | nizam sleep       make this agent reachable from the Claude app on your phone, or stop it
nizam login on|off    start at login (LaunchAgent)
nizam doctor          check wiring, and say whether a newer release exists
nizam update          move to the newest release, reinstall the hooks, restart the app
nizam update --check  only say whether a newer release exists
```

## Files

| Path | Contents |
|---|---|
| `~/.nizam/state.json` | Your decisions: done flags, session titles, agent display names, pins, order, prefs |
| `~/.nizam/events.jsonl` | Hook events, including short snippets of prompts and replies. Trimmed to the last 14 days. Treat as private. |
| `~/.nizam/routines` | Routine run records (`runs.jsonl`, with the tail of each run's final reply), per-run logs, locks. Treat as private. |
| `~/.nizam/requests` | `links.md` (who may write to whom; yours to edit) and `requests.jsonl` (every request, refusal and outcome). Treat as private. |
| `~/Library/LaunchAgents/co.nizam.routine.*` | One per scheduled routine; written by `nizam routines sync`, removed by `nizam uninstall` |
| `~/.nizam/telegram.json` | The bot's token and the paired Telegram accounts, readable only by you. `telegram-state.json` beside it holds where polling got to and pairing codes. |
| `~/.nizam/remote` | `awake.json` (which agents are awake, and their links) and each server's log, trimmed as it grows |
| `~/.nizam/update.json` | The last update check: installed version, newest version, when. `update.log` beside it holds updates started from the badge. |
| `~/.nizam/venv` | PyObjC for the Mac shell |
| `~/.nizam/src` | The code, when installed with the one-liner |
| `~/.claude/settings.json` | Gets eight `nizam/hook.py` hook entries; `nizam uninstall` removes them |
| `~/.claude/skills/nizam` | The `/nizam` skill; removed by `nizam uninstall` |

## Requirements

macOS 13+, Python 3.10+ able to create a venv (Homebrew or Xcode command-line tools),
Claude Code 2.1.158 or newer. No third-party Python packages outside the venv.

Windows 10 or 11, Python 3.10+, Git for Windows, Claude Code 2.1.158 or newer. No third-party Python
packages at all.

## Lineage

Nizam started as a rewrite of [claude-sessions-status](https://github.com/blink22/claude-sessions-status)
after the folder-and-heuristics model stopped fitting how the agents were actually used.

## License

MIT. See [LICENSE](LICENSE).
