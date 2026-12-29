# What's new in Nizam

The newest release is at the top.

## 0.8.1 · 29 Dec 2026

- **See which agents work together.** Each agent's page now lists its *Connections*: who can ask it, whom
  it can ask, and what passed between them lately. Wake-ups are recorded from this version on.
- **You choose what happens when one agent asks another**, for each direction: it *waits for you* (as
  before, and still the default), it *answers only*, or it *does the work* in the background within its
  own rules. Each has a daily limit. *Answers only* cannot edit files, but commands you already allowed in
  Claude Code still work.
- **You hear about background work only when it needs you.** A run that stops or needs a decision shows on
  *Home* with the reason, and **Continue that run** picks it up. *Settings → Pause requests that start by
  themselves* stops new ones on every Mac.
- **Remove a connection from the board**, with **Undo**. New ones are still added in `links.md`.
- Between two Macs, update Nizam on both. Until then, requests to the older one wait for you.

## 0.8.0 · 28 Dec 2026

- **A follow-up can start by itself.** When you agreed to the work in a session, or one of the agent's
  standing rules covers it, the agent can set it to start at its time (`nizam followups auto`). The
  board shows when and on what grounds, with a **Cancel**. If the text or time changes, or the start
  is missed, it waits for you and says so.
- **A request can start at a time you choose.** Read it on the board, give it a time such as `2am` or
  `+45m`, and press **Approve to start then**. This Mac has to be on, with Nizam running.
- **Agents can take back or change a request they sent**, until it is started:
  `nizam request withdraw` and `nizam request replace`.
- **A routine that keeps finding the same thing shows it once**, with a count, and it stays dismissed
  once you dismiss it. A script can print `OUTCOME: CLEAR` when the problem is gone.
- **Nizam uses far less of your processor.** It refreshes every 10 seconds instead of 3 while the board
  is closed, so the menu bar counts and alerts can be a few seconds behind. An open board is as quick
  as before.
- **On Windows, a routine that last ran more than a day ago no longer breaks the board.**

## 0.7.3 · 24 Dec 2026

- **Nizam no longer eats your Mac's memory.** The menu bar app kept a copy of the whole board at
  every refresh, and could grow by several gigabytes in a day until the Mac ran short. Old copies
  are now freed. Update Nizam on every Mac that runs it.

## 0.7.2 · 16 Dec 2026

- **Sessions on your other Macs can open in the Claude app**, where you can paste and drag images,
  which a terminal over SSH cannot take. Pick it in Settings → *Other Macs* → *Open their sessions in*.
  The session still runs in the background on that Mac, and opens in the terminal if it does not
  connect within 20 seconds. Update Nizam on both Macs.

## 0.7.1 · 14 Dec 2026

- **Follow-ups and requests from another Mac open where they should.** Clicking one in the team
  chip used to open Home; now it opens on the Follow-ups page with that item selected, as it does
  for this Mac's agents.

## 0.7.0 · 13 Dec 2026

- **Nizam runs on Windows.** In PowerShell, `irm https://raw.githubusercontent.com/Simply-Expert/nizam/main/install.ps1 | iex`
  installs it. You need Git for Windows and Python 3.10 or newer from python.org, not the Microsoft
  Store build. The board opens in your browser, and Windows notifications stand in for the menu bar.
  Routines run from Task Scheduler, Nizam starts when you sign in, and sessions open in a new
  terminal window. Not on Windows yet: the menu bar badge, background tmux sessions and
  *Other Macs*.
- **Installing Nizam before Claude Code works.** `nizam install` used to stop with an error when
  `~/.claude` did not exist yet; now it creates it.

## 0.6.8 · 12 Dec 2026

- **`nizam app` typed in a terminal now starts Nizam in the background**, so closing the terminal no
  longer quits it, and launchd brings it back if it crashes. `nizam app --foreground` keeps it
  attached to the terminal, as before. If Nizam is already running, it says so.
- **Routines find Node from nvm.** Your nvm default version is added to a routine's PATH, and the
  login-shell PATH lookup is tried a second time when it comes back empty, as it sometimes does
  right after the Mac wakes.
- **Shift+Enter and Option+Enter add a new line in sessions Nizam starts in the background**,
  instead of sending the message, and links printed there keep their target.

## 0.6.7 · 8 Dec 2026

- **Every Mac says which mode its sessions start in.** *New sessions start in* in Settings is now
  kept with the rest of the board settings, not with the phone bot, so it works on a Mac that has
  no bot. Before, such a Mac started every woken agent, and every talk between its agents, in
  *Accept edits*. A mode you already picked carries over.
- **Sessions you start or wake on another Mac use this Mac's mode**, and so does a talk an agent
  here starts with an agent there. *Other Macs* shows each Mac's own mode and can change it.
- **Fixing or removing another Mac's routine from the board works.** The session it starts gave
  that Mac the board's `@mini:` path, which it does not know.

## 0.6.6 · 5 Dec 2026

- **Group your agents.** `nizam group set Work growth desk` puts agents in a group; `nizam group`
  lists them, and `order`, `rename`, `remove` and `rest` tidy them up. Agents in no group land in
  *Other*, or in the group you mark with `rest`. The team chip starts with a tab per group, each
  with a badge for its most pressing state, and shows only the picked group's agents; click a tab
  to switch, hover it to see its agents. The board's sidebar puts each group under its own title,
  and dragging an agent onto another moves it into that one's group.
- **A monitor that timed out no longer keeps a session "Waiting on 1 monitor".** A Monitor that
  hits its time limit ends without a status, so Nizam kept counting it as running.
- **Requests from another Mac reach an agent `links.md` names** even when its folder has no
  `CLAUDE.md`. Before, they came back *Not delivered: there is no agent at …*.

## 0.6.5 · 3 Dec 2026

- **Requests come back from a Mac that cannot reach this one.** If your laptop shows the mini but the
  mini has no way to the laptop, the mini's agents can now write to the laptop's all the same: the
  request waits on the mini until the laptop collects it, and how it ended goes back. In the
  mini's `links.md`, use the name `nizam doctor` prints on the laptop. Both Macs need this version.

## 0.6.4 · 3 Dec 2026

- **Requests reach agents on your other Macs.** Name one in `links.md` as `@<mac>:<folder>`, like
  `desk = @mini:~/work/desk`, and `nizam request send`, `wake` and `sleep` work as for any peer. The
  request waits on that Mac, both boards show it, and the note it is closed with comes back to the
  Mac that asked. Both Macs need this version.

## 0.6.3 · 30 Nov 2026

- **A session back from the sweep stops needing you once you go to it.** Opening it from the team
  chip or the badge, or resuming it in a terminal, now clears it from *Needs you*. Before, only
  typing into it did, so a parked session you had already looked at stayed *Back from sweep*.

## 0.6.2 · 30 Nov 2026

- **Morning sweep: tidy the sessions left open overnight.** Off until you turn it on in Settings.
  At 06:45 Saturday to Thursday (or when the Mac wakes, if it was asleep then), Claude reads how
  each open session ended. Finished ones are marked done and their windows closed. Up to three
  that would break something today stay in *Needs you* with the reason on the card. The rest are
  parked until 11:00, then all come back with one notification. Running, blocked, starred and
  recently touched sessions are left alone. `nizam sweep --dry-run` previews it.
- **New sessions start in the mode Settings says.** *New sessions start in*, under *Sessions and
  follow-ups*, now covers every start: ＋ New, follow-ups, routines, the menu bar and the phone.
  Before, one start in Accept edits made every later start use it too.
- **Team chip: idle agents fold into one drawer.** Agents with nothing going on for 12 hours sit
  together at the end of the chip; hover it to reach each one. Initials no longer clash (NooryBackend
  and NooryRNClient were both NO), and *Your turn (3)* counts the sessions waiting on you.
- **The menu bar app comes back after a restart.** A restart could leave Nizam thinking it was
  already running, so it quit at login and the badge and chip stayed hidden.
- **A slow board no longer holds clicks back.** Clicks made while the board was slow to refresh
  could run all at once when it caught up, so one *Start session* could start several sessions.

## 0.6.1 · 27 Nov 2026

- **Other Macs: see and drive another Mac's Nizam from this one.** Add a Mac in *Settings > Other
  Macs* by name and SSH address. Its agents, sessions, routines and follow-ups join this board,
  the badge and the team chip, marked with its name, and opening, starting or starring one of
  them acts on that Mac. Sessions started there run in tmux and open here over SSH. Hide an agent
  that moved to another Mac but still has a copy here.
- **A dropped connection to another Mac no longer piles up.** Each reconnect after a network blip
  left the old SSH connection open, and after a few days the other Mac refused new SSH logins.
  The old connection is now always closed.
- **Windows that fill the screen stop at the team chip.** Turn it on from the menu (*Windows stop
  at the chip*, under *Team chip*); it asks for the Accessibility permission.
- **Team chip: names when there is room.** Quiet agents keep their name beside the avatar until
  busy ones need the space, and *New session* sits on the side of the list nearest the chip.

## 0.6.0 · 20 Nov 2026

- **Team chip: your agents in one strip across a screen.** A second floating window, made for a
  portrait screen under your terminals: one segment per agent with something going on, in the
  board's order, showing what is most pressing (blocked, a routine that needs a look, working, or
  your turn). Quiet agents shrink to their avatar, with a red bubble when follow-ups are due.
  Hover a segment for its open sessions, routines that need a look and due follow-ups, each with
  its own icon, plus *New session* to start Claude there. Click it for that agent's page on the
  board. Drag it to any screen and it fills that screen's width; the badge keeps its own place.
  Turn it on or off from the menu (*Team chip*).
- **Star a session.** A starred session comes first with a ★ on Home, agent pages and the badge's
  lists. The badge shows a gold ★ count while it is blocked or your turn, and each turn it
  finishes notifies on the Mac and Telegram. Star it from a right-click on the badge or board, or
  `nizam star` from inside the session ("star this"). Marking it done clears the star.
- **Follow-ups and requests get their own page.** They moved off Home to the page that was *All
  agents*, with every agent's follow-ups and the requests between agents, late first. Home keeps
  blocked sessions, routines that need you and finished turns; its *Coming up* strip shows
  snoozed sessions and the next routine runs.
- **Runs started by a script stay off the board.** Sessions started with `claude -p` or the Agent
  SDK that nobody typed into are hidden, like a routine's runs. Resume one by hand and it shows
  as usual.
- **An agent moved behind a symlink keeps its sessions.** Sessions started under the old path now
  land on the moved agent instead of a separate one.

## 0.5.0 · 17 Nov 2026

- **Home: everything waiting on you, in one list.** The board opens on a numbered list in the order
  to look at things: blocked sessions, routines that failed or found something, late and due
  follow-ups, requests from other agents, then sessions that finished a turn. Beside it: what is
  working, what routines did in the last 24 hours, and what comes up by the end of tomorrow. Open
  an item and its page slides over the list.
- **Park a session and close its window.** `nizam remind 3pm --close`, "remind me at 3 and close
  this", or *Close its window until then* in the remind box ends the session and closes its
  Terminal or iTerm tab once its turn is over. It waits under *Later* and resumes in a new window
  when you open it. Sessions in the Claude app keep their window.
- **Routines set their own effort.** Add `effort: low | medium | high | xhigh | max` to a routine;
  without it a routine runs at `medium`, not at whatever level was last saved with `/effort`.
- **The app starts again after a Python upgrade.** When the Python its environment was built on is
  gone, Nizam now rebuilds that environment from scratch, instead of leaving links to the old one
  that kept it broken.

## 0.4.6 · 17 Nov 2026

- **The badge shows per-model weekly limits, like Fable's.** Your plan can cap a single model each
  week on top of the overall weekly limit, and that cap can run out first. The badge now shows
  each limit side by side (all models, then Fable), and the hover names them. The per-model
  numbers come from Claude Code's `/usage`, checked at most every 15 minutes while you use Claude;
  it spends no usage and does not show on the board.

## 0.4.5 · 15 Nov 2026

- **The badge's hover list opens on the desktop you are on.** On any desktop but one, hovering a
  count could open its list out of sight on another desktop. It now opens next to the badge
  wherever you are.
- **A big message no longer drops a running session off the board.** When one message, usually a
  screenshot, was larger than the part of a long transcript Nizam reads, the session counted as
  empty and disappeared until later messages came in.

## 0.4.4 · 7 Nov 2026

- **Opening a routine run takes it off Needs you.** Open the run a routine flagged for you, or
  its last run when that one failed, and the routine stops waiting on you: the session it opened
  carries on from there. If that run's session is still live, Nizam goes to it instead of
  resuming a second copy.

## 0.4.3 · 2 Nov 2026

- **The board loads with projects in Documents.** If a Claude session had run in a folder under
  Documents, Desktop or Downloads, macOS could stop Nizam from looking inside its `.claude`
  folder, and the board stayed empty. Nizam now skips that folder and loads the rest.
  Follow-ups, routines and areas stored there still don't show until you give Full Disk Access
  to the Python that runs Nizam.

## 0.4.2 · 31 Oct 2026

- **Your turn counts only what is really waiting.** Sessions Nizam started in the background,
  from Telegram or for a follow-up while the Mac had no screen, no longer pile up there. One
  started for a follow-up or request stops once that item is gone from the list and its turn is
  over, and is marked done.
- **Idle agents go back to sleep again.** The 3-hour sleep never fired, because a running
  session keeps writing bookkeeping lines to its transcript and Nizam took that for activity.
  It now goes by the last message. Your own sessions in the same folder no longer keep a
  phone agent awake. This also stops sessions you marked done from reopening on their own,
  and lets auto-done work again.
- **One click, one place.** Clicking a background session between turns moves it into a
  window of your terminal. Before, it could open the web, the Claude app, or a second copy of
  the same session. Nizam never starts a second copy of a session that is still running.

## 0.4.1 · 28 Oct 2026

- **Most overdue first.** The Due list is now one list across all agents, sorted by how late
  each follow-up is, instead of grouped by agent in no particular order.
- **See which follow-ups are being worked on.** A follow-up you started a session on, from
  the board or from Telegram, is dimmed, marked *in session*, and moved to the bottom while
  that session is open. It stays on the list, and comes back as usual if the session ends
  with the item still in `FOLLOWUPS.md`. Its page offers *Open its session*. While it is in
  session it leaves the late counts and does not send a "due" message.

## 0.4.0 · 28 Oct 2026

- **Check first.** A new board view lists the sessions waiting on you as numbered cards, in
  the order to look at them, each with what it needs from you and up to three replies you
  could send. Click a card to jump to it. It is off by default, since each card costs a call
  on your Claude plan; turn it on in Settings.
- **Sessions you can reach from your phone.** Sessions Nizam starts or resumes now run with
  Remote Control, so the Claude app can pick them up. *Jump to* on a session no terminal
  shows opens it there, and a Telegram message about a blocked session gets an *Open
  session* button. A *Reachable from your phone* setting turns this off.
- **Agents can wake each other.** `nizam request wake <peer> "<topic>"` starts a session for
  a linked agent, and the two talk it through live; `nizam request sleep <peer>` ends it.
- **More from Telegram.** `/followups` also lists open requests between agents. A follow-up
  started from the phone opens in a terminal window at the Mac, or runs in the background
  when the lid is shut.
- **No more "waiting on you" while an agent is still working.** A session waiting on a
  background agent could show as waiting on you once its screenshots had pushed the agent's
  launch far back in the transcript.
- **A quicker menu bar.** The board is built off the main thread, and folders that hold data
  (thousands of subfolders) are no longer searched for areas, so the badge and menus stop
  freezing every half minute.
- **Jump to the right Ghostty tab.** Several sessions in one folder with the same title now
  each jump to their own terminal.

## 0.3.3 · 22 Oct 2026

- **Connecting Telegram, step by step.** Settings, under *Phone*, now walks you through it:
  the Claude app on your phone, what BotFather asks for, where the token goes, and pairing.
  Once connected, the bot's name opens its chat. If the menu bar app is not running, Settings
  says the bot cannot answer and how to start it.
- **Links open from the menu bar app.** Clicking *@BotFather* or your bot in Settings did
  nothing there before; now it opens Telegram or your browser.
- **Pair from Settings.** The pairing code the bot sends now says you can enter it in
  Settings, not only in a terminal.

## 0.3.2 · 22 Oct 2026

- **The bot comes back on its own.** If Nizam crashes, macOS now starts it again within
  seconds, so the bot keeps answering. Choosing Quit still keeps it quit.
- **Quicker after the Mac wakes.** The bot reconnects to Telegram as soon as you open the
  lid, instead of waiting up to a few minutes on a connection that died during sleep.
- **No surprise taps.** A button you pressed while the Mac was asleep is no longer acted on
  hours later. The bot tells you it arrived late, so you can tap it again.
- **A warning when the bot goes quiet.** `nizam telegram status` and `nizam doctor` now say
  when the app has not heard from Telegram for over 5 minutes.

## 0.3.1 · 22 Oct 2026

- **Start a follow-up from your phone.** `/followups` numbers the ones due now, with a button
  each. Tap one and its agent wakes on that follow-up, the way *Start session* does on the
  board. Open the session in the Claude app and it is already working on it.
- **Claude in Chrome on the phone.** Sessions you open on an awake agent can use Chrome when
  `/chrome` is on for your Mac. Before, they started without it.
- **A much quicker bot.** On networks without working IPv6, every message to and from the bot
  could wait up to 15 seconds. Replies now come back in well under a second.

## 0.3.0 · 22 Oct 2026

- **Wake an agent from your phone.** Connect a Telegram bot of your own, send `/wake marketing`,
  and talk to that agent in the Claude app on your phone. `/sleep`, `/agents`, `/status` and
  `/followups` work too, and so does plain text like "wake the one that does invoices".
- **Your phone tells you when something needs you.** Send the bot `/notify on`: it messages you
  once you have been away from the Mac for 5 minutes, once for each thing.
- **Routines say what they found.** A run that checked and found nothing stays quiet. A run that
  found something you should see goes under Needs you, and stays there until you dismiss it.
- **A Settings page.** Click the gear next to the Nizam name, or press ⌘,, to see and change
  every setting in one place, including setting up the Telegram bot.
- **New sessions in the Claude app.** Choose *Claude app* under *New sessions open in*: new
  sessions open there with the folder and the task filled in, ready for you to send.
- **Pin and gear match.** Both buttons at the top of the board are now plain grey icons.

## 0.2.5 · 20 Oct 2026

- **Notifications are opt-in.** They are off until you turn them on: right-click the badge
  and choose *Notifications*, then allow Nizam when macOS asks.
- **Clicking a notification takes you there.** It opens the session's terminal tab, or the
  Claude app for a session started there, instead of Script Editor. Anything else opens the
  board on that item.
- **A lower, softer sound.** Notifications use Bottle instead of Tink.
- **Closed and Done fold away.** Click either header on the board to collapse it to its count.

## 0.2.4 · 7 Oct 2026

- **Follow-ups at a time of day.** Give a follow-up a time (`## 2026-10-01 (Thu) 21:00 — Title`)
  and it comes up then, with a notification. Items without a time come up at 10:00, or at the
  hour you set with `nizam followups hour 8pm`.
- **Follow-ups any date out.** Agents no longer refuse dates more than two weeks away.
- **Resumed routines settle the run.** Resume a failed routine's session and finish it: the
  board takes that result instead of leaving the run Incomplete.
- **Hover works on every desktop.** The floating badge now shows its lists on hover on every
  Space, not just one.

## 0.2.3 · 28 Sep 2026

- **Come back to a session later.** Click ⏰ Remind me on a session (or press z) and
  pick a time. It waits in a new "Later" list, then moves to "Needs you" with a
  notification when the time comes.
- **Or just ask.** Inside a session, say "remind me about this at 1:30".
