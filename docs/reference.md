# Reference

Everything Chief of Staff does, in detail: what you see, what it does on its own, what it asks
you, and every setting's edge cases. Start with the [Guide](guide.md); come here for the exact
behavior. How it is built: [ARCHITECTURE.md](ARCHITECTURE.md). What keeps agents in bounds:
[SECURITY.md](../SECURITY.md).

Workers and Chief of Staff's own sessions run on Copilot, Codex or Claude Code (see [Workers on
other coding agents](#workers-on-other-coding-agents)). Where this page says *Copilot*, it means
Copilot in particular; a worker on Codex or Claude Code does the same through its own agent,
except where a section says otherwise.

**Your work**

- [Home](#home): the chat, *Needs you*, the task areas, Artifacts, a worker's chat, the sidebar
- [Giving work](#giving-work)
- [Tasks and workers](#tasks-and-workers): states, teams, routing, a busy worker, [your other
  sessions](#your-other-sessions)
- [Where workers work](#where-workers-work): worktrees, folder settings, the sandbox, caches,
  [disk space](#disk-space)
- [Receipts](#receipts) · [Reviewing changes](#reviewing-changes) · [Share links](#share-links)
- [When a session needs you](#when-a-session-needs-you): cards, [Your OK and Handled for
  you](#your-ok-and-handled-for-you)
- [Decisions](#decisions)

**Learning you**

- [How you work: learned, and kept up to date](#how-you-work-learned-and-kept-up-to-date)
- [Checks learned from mistakes](#checks-learned-from-mistakes)

**While you're busy or away**

- [Focus](#focus) · [Autopilot](#autopilot)

**Connections**

- [Slack](#slack): [delegate by reaction](#delegate-by-reaction), [the thread is your
  conversation](#the-thread-is-your-conversation), [watch only these
  channels](#watch-only-these-channels)
- [GitHub reviews](#github-reviews) · [Pull requests: keeping your PRs
  moving](#pull-requests-keeping-your-prs-moving): [reviews of others'
  PRs](#review-others-prs-in)
- [Watches: what to look out for](#watches-what-to-look-out-for) · [When you are
  away](#when-you-are-away)
- [Send to Chief](#send-to-chief): [from a hotkey](#from-a-hotkey)
- [Abilities: skills, plugins and MCP servers](#abilities-skills-plugins-and-mcp-servers) ·
  [Images](#images) · [Following threads](#following-threads)

**Oversight and agents**

- [Watchdog](#watchdog) · [What runs without asking](#what-runs-without-asking)
- [Models and usage](#models-and-usage)
- [Workers on other coding agents](#workers-on-other-coding-agents)
- [Security details](#security-details): the fine print behind SECURITY.md

**Running it**

- [Daily summary and your profile](#daily-summary-and-your-profile)
- [Settings and environment variables](#settings-and-environment-variables)
- [Installing and running](#installing-and-running) · [Updating](#updating) · [Data](#data)

## Home

Home is the one screen you work from: your conversation with the Router on the left, everything
that needs you or is under way on the right, and the sidebar.

**The chat.** What you asked, the Router's short answers, and one line for each thing that
happened (*Started “Fix the flaky login test”*, *Fix the flaky login test finished · View*; a
worker that could not go on says why, *Slack couldn't go on: …*). **View** brings up the task's
card on the right instead of repeating its report; lines from Slack, the Watchdog and other
sessions, and a report's line, open in place. Two or more lines of the same kind in a row fold
into one: the Router's routing (*4 routing updates*, with each started worker's agent mark when
more than one agent is on) and what teammates told each other (*↔ 5 team messages*).

**Needs you.** Questions and forms from workers, sign-ins, decisions, a folder to pick, Slack
replies, PR reviews and replies to approve, PRs ready to merge, a worker's command waiting for your
OK (*Allow once?*), sends a restart interrupted, and failed or blocked tasks.

- Each card has one main action (*Send*, *Answer*, *Accept*…); the rest is behind **⋯**. A card
  leaves as soon as you act, with a short note; if that failed, it comes back with the reason. A
  button shows a spinner at once, and what it does beside it when that takes a moment.
- **Allow once?** shows a worker's command that needs you (see [What runs without
  asking](#what-runs-without-asking)): the exact command, what it does, where it runs. *Allow once*
  lets that command run once, within half an hour, and tells the worker to run it now; *Allow for
  this task*, where the card has it, lets what the card says it covers run with no more cards until
  the task ends; *Don't allow* tells it not to. Its line in the worker's chat leads here.
- **Merge** merges the PR as shown; anything pushed since stops it (the card says so and goes;
  the PR comes back once its new commits are ready). A PR in a stack on GitHub merges through
  GitHub's merge for stacks, in the background (*Merging…*); one above open PRs of its stack says
  first that those merge with it, and *Merge all 3* merges them as shown (a PR below that changed
  is shown again first).
- **A Slack reply someone answered before you sent it** is not sent: its card shows what they
  wrote, marked new, with *Send anyway* (held again only if someone writes after that). A reply
  you emptied is not sent either. A draft its worker withdrew or replaced leaves, and its chat line
  says so.
- **A worker's question** (or the Slack session's) stays until you answer or dismiss it, also when
  its task was cancelled or finished meanwhile: answering means you want the work, and the task goes
  on with your answer. One a worker went on without (no answer in time) says so and leaves when its
  task ends (see [When a session needs you](#when-a-session-needs-you)); a result whose question is
  open is never accepted for you. One the Router answers for you, from what you said before, leaves
  and its task goes on. Each of the Slack session's questions has its own card.
- **A note of the Router's that needs you** (*The Router*, marked *Urgent* when it can't wait)
  stays until *Got it*, *Open* or your next message to the Router.
- **Your OK** gathers the approvals that only need your OK (habits, checks, a changed decision, a
  folder, a PR ready to merge, a sign-in), a line each; **Handled for you** is one quiet line under
  it (see [Your OK and Handled for you](#your-ok-and-handled-for-you)).
- **A draft from a finished task** (a Slack reply, a PR review, a reply on your own PR) is the
  task's one card: the task's result is inside it (*Result of …*, with receipts, news, *Follow
  up*, *Request changes*, *Create PR*), and its one action sends the draft and accepts the task
  (*Send & accept*, *Copy & accept*).
- While the page is open, a short note at the bottom tells you what comes for you (click to go
  there): what needs you, and away from Home, news too; not what the session you are looking at
  says itself, and only what is urgent while you [focus](#focus).

**Tasks.** Four areas after *Needs you*, then *Artifacts*. Every area folds (its count stays in
sight; *Needs you* reopens by itself when something new comes). Every task is one row, the same
everywhere: its title (click to open it into its whole card; **▴** or Esc folds it), where it
stands and why, its latest progress (its current step and for how long, *Waiting for background
process* when a command it left running goes on, or its latest report), its worker as a small
link (its name, or *Worker chat*; an icon on a narrow panel; opens its chat at that task), what it
made, and the one action that matters now. A task is
finished only once you accepted it and nothing is left to run or monitor. Every count counts
tasks. Hover anything for more (its id, worker, credits).

- **Needs you**: every finished result (*Awaiting acceptance*, marked *New* until you open it)
  with *Accept*, *View report*, *Follow up* and *Request changes* (say what to change: its next
  report is a new result to accept); questions (why it asks, its choices as buttons, what it does
  next); tasks stopped, failed or blocked; news on finished work (*Update*); a PR of yours to fix
  (*CI failing*, *changes requested*, *merge conflicts*). A report that changed no code, opened no
  PR and has nothing failing is accepted for you ten minutes after you last had it open, or a day
  after it finished, and listed under *Handled for you* with *Undo*; never while it is open in
  front of you (unfolded on Home, its report shown, or in its worker's chat, in a tab you can
  see: the page says so every half minute). A read counts for the result as it was when you
  opened it: one back for review after a follow-up, amended, or with news since waits for you to
  open it again. Nothing else is accepted for you:
  not by time, by its worker moving on, nor by its PR being merged. Your own *Accept* can be taken
  back too: *Undo* on its toast, or *Reopen* in the done card's **⋯** (not once a task that
  waited for its acceptance has started on it). Taken back, it no longer counts for the task's
  PR: *Merge when ready* turns off until you accept again.
- **Running**: tasks being worked on now (a worker does one at a time). A result you asked more
  about (in its card, or in its worker's chat) shows here as *Following up* while its worker is
  at it, and as *Waiting for background process* while a command it left running for it goes on;
  the task itself stays finished, back under *Recently finished* once that ends. So does any
  worker at work, or with a command it started still running, with none of its tasks open (its task
  finished or accepted): it is at work, between tasks.
- **Monitoring**: tasks nobody has to act on now that wait for something: a review, CI or the
  merge of a PR it made (also once accepted), a reply on a thread it follows, a check-back
  (`check_back`, for a long run), a run it started, a slot (*Queued*), its turn (*Up next*) or its
  worker's return (*Paused*). A row says what it waits for and on what (*Waiting for approval ·
  app#594*), when it was last checked and when next, and on hover what wakes it; a check-back
  says when, its day too when that is not today (*Checks back tomorrow at 7:12 AM: …*), and a PR
  Prepared for you keeps moving says what it waits on (*shop#51 · Merges when ready: waiting for
  an approval of this commit*). Long quiet, it says so (*No updates for 26h*) and stays: it is
  never taken for finished.
- **Overdue**: no activity for *Overdue after* hours (Settings → General, 4 by default) and
  nothing to wait on. Its worker is asked once where it stands; *Nudge* asks again at once
  (reopening a closed worker; if it can't, the row says why). No answer within the hour brings it
  to *Needs you*.
- **Recently finished**: accepted tasks with nothing left to monitor, and tasks cancelled or set
  aside (which say so, never *Done*), newest first, 30 at a time (*Show more*), for three days. A
  PR you reviewed for someone else ends here once your review is in; news on it comes back as an
  *Update*. Accepted work its worker goes on with as a new task is that task's row (*Still
  following* here). *Monitoring* and *Recently finished* scroll on their own and hold still under
  the mouse. A long text you read on a card there (a report, a result, an update), your mouse on
  it, stays where it is on the screen as rows come and go around it, read where you were.

**Runs and check-backs.** A check-back is on the runs it names (`runs`, by link or name), else on
those its worker declared or updated in the turn it set it, and is kept when the task is reported
done while one of them goes on. On accepted work, a check-back report that only says each run is
still going is what the row says (*reported running just now · next in 59 min*), not an *Update*;
anything else is (a run ended, failed or new, a failure said in words). A GitHub Actions run (its
link may carry *?pr=…*) is read on GitHub every few minutes until it ends (while reading fails, its
tooltip says why and when it was last read); a run Chief of Staff can't read itself shows when its
worker last said where it stands (*reported running 3h ago*). A run nobody has told of for a day
(its worker is not at it, no check-back on it) is *Status unknown · reported running 2d ago*, and
*status unknown* (amber, never folded away) on Artifacts and on its task's chips. A finished task
with nothing else to wait on then comes to *Needs you* (*Status unknown*) with *Mark ended* and
*Stop tracking* (*Mark ended…* and *Stop tracking…* to pick among several runs), and says so when a
later report no longer lists the run; otherwise **⋯** has them. A run you stopped tracking is *not
tracked*, gray, never counted as running; the task leaves *Monitoring* once none of its runs is
followed.

**Artifacts** (last on Home): a table of the PRs, documents and runs your tasks delivered, and the
Jira tickets linked to those tasks. Combine **Item type**, **Status** and **PR ownership**;
*Clear filters* shows everything again. Filtering changes only the view, not what is tracked.

- PRs show their GitHub labels. *My PRs* means you authored the PR; *Others’ PRs I reviewed*
  requires evidence of a submitted review, not just a review request. A PR whose author isn't
  known is not counted as someone else's. Ownership filters apply only to PRs.
- A Jira ticket shows its reported status, or *Unknown* if none is known. A finished task
  doesn't mean its ticket is Done. No Jira sign-in or account-wide sync is needed.
- Each PR says what the task did to it (*Created*, *Modified*, *Reviewed*) and where it stands on
  GitHub (*draft*, *in review*, *changes requested*, *CI failing*, *awaiting approval*, *ready to
  merge*, *merged*…); a document or run as its worker last said. A PR is listed for the task that
  made, changed or reviewed it, never for one that only mentions it.
- What needs a look (failing CI, changes asked for, a failed, waiting or unknown run) comes first,
  each task's together, so one task's merged PRs never push another's failing one out of sight.
- Three runs of a task or more are one line with the latest, failed, waiting and unknown ones
  under it (name, status in a word: *failed*, *waiting*, *unknown*, *running*, *pending*, *done*,
  *ended* or *not tracked*, and since when: *ended · just now* once you marked it), the rest behind
  *+N*, counted in the same words (*9 runs · 1 failed · 1 waiting · 3 running*; all done, *9
  done*).
- A CI build its worker declared (Jenkins, Buildkite, GitLab, CircleCI, Azure DevOps) is a run;
  on your computer, where a dev server's page can be called anything (*/pipelines/new*), only a
  page that says which it is (Airflow, Flyte, a Prefect flow run,
  GitLab's */-/pipelines/*, a Jenkins named so). Files, mockups, screenshots, CSVs, logs, links
  it only mentions, a document site's home page, pages of this computer (*localhost*, loopback,
  *0.0.0.0*, *[::]*, *.localhost*, names your hosts file maps there) and dev servers on your
  network are not listed; they stay on its card. Anything that can bring a task under *Needs you*
  is on Artifacts too.
- **✕** takes one off the list (on a runs line, all its runs, with *Undo*); *Show … taken off*
  brings each back. A followed PR that can't be read says why (no access, not found, GitHub's rate
  limit, GitHub not answering, with *Retry*); *Stop following* stops it for that task only.
- A task's **⋯** has *Copy report* (markdown for a PR description), *Create PR* (for commits on a
  branch of its own that no PR is from yet), *Rename…* and, when its latest result is about
  something else, *Move the latest result to a new task…* (*Undo split* for ten minutes).

**A worker's chat.** Click a task's title (or *Open worker*) for its worker's full timeline at
that task's report: every step, report and message, and a box to talk to it directly; **← Home**
goes back. Its **⋯** (top right) has its model, its permission checks, its folder and *Close
worker*. A file path in a report or message opens the file when it is in a worker's folders
(Markdown formatted); other paths are copied.

- **Stop**, next to *Thinking…* (or *Waiting for background process*), interrupts the session
  and any command it left running. Its task waits under *Needs you* as *Stopped* until *Go on*
  (or *Go on with a note…*), a message in its chat, or *Cancel* (work you typed into a finished
  task's chat too: *Cancel* ends only that, its result stands); what it was sent during that turn
  goes out again with its next message. "Stop all my work" to the Router does the same (*Stopped
  by the Router*); it cancels only when you say cancel. *Stop* on the Router's own answer (on
  Home) sticks: what you stopped isn't answered later unless you ask again.
- **Cancel** lets the worker go on with its other tasks at once (also after a restart); its
  waiting replies and reviews go with it. A task whose result was already reported stays done with
  it, and the Router says it had finished. The Router hears of a cancel with its next message and
  doesn't start that work again (nor does a new Router after a handover) unless you ask.

**Writing a message.** Each chat's box keeps what you write with whom it is for: on Home, the
worker, agent or shared card you picked; on a team's page, its *To* line. It stays through other
views, Back and a reload (images stay in the page: after a reload the box says how many weren't
kept, to add again or leave out). Two tabs show the box as last written in either. If the browser
can't store it (storage full or off), your words stay in that page and it says so once.

**Sending a message.** Enter empties the box and the message shows at once, with *Sending…* under
it when it takes a moment. The same message sent again to the same chat while the first is on its
way (the same words, pick, card and images) sends nothing more (the message stands out instead).
An answer never changes the box. A message that can't be sent waits above the box, in its own
chat, as *Not sent —* and why, with *Put back* (into an empty box that isn't locked, to change or
send again as a new message) and *Delete*. One whose answer was lost (a reload mid-send, the connection) says *Not
confirmed — it may have been sent* until the page finds it *Received* or *Handled*; *Put back a
copy* makes a new message, which may arrive twice. In other tabs, one still on its way from a tab
that hasn't answered for three minutes (frozen, or the computer asleep) says *Not confirmed* too,
until that tab answers; *Delete* there hides it, and it comes back as *Not sent* if it's refused.
Nothing is sent again by itself. On Home, a worker closed since you
picked it says *closed* in the box, and Enter refuses until you remove it (×); a shared card goes
to the Router, so a card with a worker picked is refused too. Under your latest messages a chat says
where they stand: *Waiting to be sent*, *Sent*, *Received* (its conversation shows it), *Handled*
(that turn ended). One the conversation doesn't show within 20 seconds, and the agent doesn't
hold either, is sent again (*Not received yet — sending again*); after two tries it says *Not
delivered* and tells you. One that waits says why: *Not sent yet: you stopped this worker* or *Not
sent yet: waiting for a free worker slot*, each with *Send now* (over the limit if need be); *Not
sent yet: waiting for memory* (or disk space, or another task) goes once that allows. Home's copy
of what you wrote a worker (*→ worker*) and a task's row show the same.

**Which task a message is about.** In a worker's chat, it answers the task that asked you (or
the card it waits on), and that task goes on at once; otherwise it is about the task you opened
the chat at or scrolled to. At the chat's end, or sent from Home with @, it is about the task the
worker is on, its only one, or the one it last heard of (your message, or the Router's on a task
it had); when that word started a task of the Router's while several are finished, it is a task
of its own, named from your message. The box says which (*Message about “…”*, *A new task for this
worker…*; on Home, the *To* line says *as a new task*).

- **About finished work**, the worker's answer is an *Update* that keeps the result, unless it
  changed code, or redid or corrected the work: then that is its new result (to review again if
  you hadn't accepted it), and the one before is under *Earlier reports*. Either way it is a line
  in the Router's chat once, so it stays in sight while the worker follows up (*Following up*).
  Its answer to the Router's note about finished work never is.
- **Something else** ("New, separate task: add mod() on a new branch", another PR or question)
  is told apart by the worker, not by its words: it reports that work as a task of its own, with
  your message and what it ran, and the first task keeps its result (or goes on). A result moved
  to a task of its own (*Move the latest result to a new task…*, or by the Router) takes its PRs,
  links and commands along; the result it followed up on stays as you had it.
- **More asked of a reported result** (*Follow up…*, or the Router continuing it) comes back as
  the whole result, updated: the worker is told its report replaces the result, and one that
  reports only what it added is asked once for the whole. Written from Home with @, the answer
  shows there too, once. The same result said again (a line on top of it, its work unchanged) is
  no new result: its card shows it as said now (still yours to accept), with what is new as an
  *Update* and anything it left out under *Earlier reports*, and no second *finished*.

**The sidebar.** Home (its count, what needs you, is the only count anywhere), your workers
(running first), then *Closed* and *Other sessions* (your own sessions of Copilot, Codex or
Claude Code on this computer). Settings and Usage are the icons at the bottom.

- A worker's dot says where it stands, in Home's terms (hover, or *?* beside *Workers*): amber,
  a task needs you; pulsing blue, at work (*between tasks* when none of its tasks is open, as its
  chat's header says: *Working · between tasks*); a blue ring, waiting on something (*↻ in 12
  min*, or *↻ 3:28 PM* past the hour, what it checks on hover; *waits on “…”*; else *queued*,
  *up next*, *overdue*…); grey, nothing open (folded under *Nothing open*). A worker at work is
  never folded: what it is doing wins over its tasks.
- Workers are one list by where they stand (teams are on Home). A worker started from another's
  conversation has ⑂ after its name (*Started from “…” with its conversation, because … was busy*).
  A worker is named by its work (the task it is on, else its newest), its first title in the
  tooltip.
- On a narrow window Home shows *Chat*, *Needs you* and *Tasks* one at a time; narrower still (a
  phone), the sidebar folds behind **☰** with what needs you counted on it.

Until you set your code folder (see [Where workers work](#where-workers-work)), Home asks for it;
*Not now* hides that card, and Settings still has it.

## Giving work

Type on Home. Several things at once is fine: the Router splits them into tasks and starts a
worker for each, in parallel; a task that needs another's result waits and starts with it. The
Router replies in one line; each worker's report comes to you whole, as a card, and the Router
doesn't repeat it.

- **To one worker:** type `@` and pick it (a few letters of its name, spaces too: `@fix ch`; Esc
  closes the list). The message goes straight to it (`→ worker` in the chat), and the Router hears
  of it with its next message. Or open the worker, or use *Add a note* in its card's **⋯**.
- **Images:** paste, drop, or use the paperclip (up to five, 5 MB each). A message holds up to
  200,000 characters, so a long log or document can be pasted whole (the box counts from 180,000;
  a longer one stays for you to shorten). In the chat, a long message of yours shows its first 12
  lines (or 1,500 characters), with *Show all*. The Router reads a message of more than 20,000
  characters as its start and end and gives it to a worker, which gets all of it: the Router's
  later turns don't pay for it again. What Chief of Staff itself guesses from such a message
  (its language, the PRs it asks to act on, whether it asks for work in your own folder, which
  you then confirm on a card) it reads from its first and last 10,000 characters; its links are
  found anywhere in it.
- **Progress:** ask the Router ("how is it going?"): it answers at once from what each worker is
  doing and said last. Ask it to put a question to a worker and the answer comes to Home once, a
  line marked *Answer*; it changes nothing about the task. Routine progress reports stay on the
  task's card (the latest, four before it under *Earlier updates*).
- **A message during a long step** (a query, a build) reaches the worker at once: Copilot moves
  the running command to the background, and a note says so. The worker is told the command is
  still running and to wait for its result before it reports anything that depends on it; a
  done report is not taken until that command has ended. (Claude Code can move a command for a
  message too; Codex takes the message after the step.)

Instructions you keep giving ("run a small smoke job before the full one") are
[learned](#how-you-work-learned-and-kept-up-to-date). `chiefofstaff --demo` shows all this
without an account.

## Tasks and workers

A **worker** is a session of a coding agent (Copilot, Codex or Claude Code) with its own folder.
A **task** is something you asked for, with a goal, a status and a result. A worker can take
several tasks over time, so later work on the same subject reuses its context.

**States:** *queued* (waiting for a slot or for tasks it depends on), *running*, *waiting* (it
asked something or is blocked), *review* (ready for you), *done* (you accepted it), *failed* (it
couldn't start, or can't be done, and says why; *Retry* with an optional note) and *cancelled*. A
failed task the Router gives to another worker is marked replaced, so no *Retry* stays beside it.

A task that needs another's result starts once that one reports done; one that must build on
work you have checked (an API others code against) waits for your *Accept* instead (*waiting for
your review of …*).

A worker's **helpers** (the subagents it starts: Copilot's background or task agents, Claude
Code's subagents, Codex's child agents) work for it: each gives its result to the worker, and the
worker reports the task once all of it is done. Chief of Staff refuses a helper what acts for its
worker: a report (it would end the worker's task), a question or a message to you, the Router or
another worker, a follow, a check-back, a draft, a decision, a repository added. A helper can
still look things up (other workers, PRs).

### Workers that work together

Tasks that run at the same time and need each other (two sides of one change, a value one finds
that the other uses, a shared schema) are started together and told about each other.

- They pass what the other needs straight to it (`tell_session`, or `ask_session` for a
  question), in their own words, at once, without a Router turn.
- A worker waiting for another's message waits quietly (*waiting for “…”*, on its card and in the
  Router's list) and goes on when it arrives: one whose question to it is open, or that names it
  as the one it waits for (*the Build check worker*, *Beta's answer*), is not asked for a report
  meanwhile. When the other finishes, its result reaches those still at work.
- A turn that ends without a report is never taken for a finished task: what it said is kept as
  progress and it is asked once whether it is done (or it goes to you, if you asked to see that
  task); still silent, it waits for your *Accept*. Last words that ask you something (*Should I
  continue?*) are a question: it waits under *Needs you*, its task open.
- What they tell each other is information, never new work: a change of course (scope, approach,
  overlap) goes to the Router, which decides or asks you. Independent tasks started together are
  not linked.

### Teams

When the Router splits one request into parts that work together (or one that starts once
others are done), those parts are a **team**, named in your own words for what the request asks
(*Ship checkout v2 for acme-shop*; never only where, as *In the shop repo*). Only tasks made for that one message and linked on purpose (works
with, waits on, or replaces another) make one; workers that only talk, or work on another
request, never do. What grows out of a part stays in its team: a worker that does it instead
(the Router replaces it, *Continue with…*), work split off it, a helper started for it. A worker
the Router starts later for more of the same request joins it too: one for more you asked of it
(*also have Codex add tests for that*: the Router says it's that team's), or one that waits on
or works with its parts when no new request of yours started it (a part's report, an event);
Home's line for it says so (*Started “Draft FAQ”, joining “Ship invoices”*). A team that was
done isn't done any more once a part joins it: it comes back under *Teams*. A new request of
yours is its own, even one that waits on a part. Parts have short whole names (*Login page*,
*Token writer*; a word every part shares stays, *Glossary draft*), never cut inside a word nor
ended on one that leads to the next (*Draft README section*, not *… section for*).

*Teams*, above *Running*, has a row per team: its request, a bar with a segment per part, what
needs you (*Waiting on you · answer UI*), else the newest change (*Email answered Order page · 3
min ago*, stronger until you look) and, once all parts are done, the outcome (*Done · 3 PRs
merged · 1 h 13 min*). A done team's row stays until you've seen it, then leaves ten minutes later
(at once with its ×); *Past teams · N* lists earlier ones. Under the mouse, Teams holds still (a
team that comes meanwhile is added at the end until the pointer leaves). A team's page is where you
run it (a reload opens it again, with the part you had open and what you read where it was; a team
that is gone, or whose page can't be read as it opens, opens Home with a short note). What you read
on it (the line under your mouse, else what has the keyboard's focus, else the line in the middle)
stays where it is on the screen as what is above it changes (the brief, a part's question or
answer, a part joining, a new line in a timeline), and what has the keyboard's focus keeps it as
the page is drawn again. On it:

- **The brief**: where the request stands in a sentence and the one thing that moves it, done
  right there: a part's question with its options, *Review* with *Accept* and *Request changes*,
  *Retry* for a failed part, *Nudge* for one held up by another's answer.
- **Since you looked**: what changed since you last had the page in sight (a question for you, a
  part done, a PR merged, a question or answer between parts once it holds a part up; never a
  note), each jumping to its part.
- **The plan**: the parts in the order work moves on a rail (a part that waits on others comes
  after them: *Then*, *Then, side by side*), each with an avatar, its state in plain words (at
  work, what the top of its timeline says), how long, what it made, one action and **⋯** (*Tell
  it…*, *Open its chat*, *Stop*, *Follow up…*, *Cancel this part…*). A part continued outside
  the team says *Continued in “…” outside this team*; one waiting on such a task, *Waiting on “…”
  (outside this team)*. Click a part for its timeline: what it does now, in Home's *Running*
  words (*Now: Run the cart tests · 3 min*, as its steps go), then what it reported (progress,
  its question, its result) and what you answered or told it, newest first, and when it started.
- **So far**: what the team made, what was decided for this request (an older decision a part
  relies on is under *Also applies*, folded) and what to watch (a question holding a part up, a
  result that won't come, a change a part hasn't confirmed). From 1100 px wide it takes Home's
  side panel while the page is open; narrower, it is under the plan.
- **Tell the team**: sends your word to the parts on its *To* line (*Change ▾*): a part at work
  reads it now, one not started gets it when it starts, a done part only when you tick it (it
  reopens as a follow-up). A part you chose that can't be told any more (cancelled since) is
  said at *Send*: untick it under *Change ▾*, where *Back to the default* also undoes your
  choice. Each is told who else got it; the Router keeps one copy for its next turn. The line
  under the plan says where each has it (*✓ read*, *when it starts*), and each part's answer
  comes under it, by the part (its first words on its way to its next steps, then its answer);
  a click opens its chat.
- **Delivered**: when done, the brief says what it came to (*Done in 1 h 13 min: 3 PRs merged and
  2 decisions kept.*), with *Copy summary* (Markdown).
- What the parts told each other is folded at the bottom (*API → UI · note*).

A team's state is what Home's own rows say, in the same words. Things move only when something
happens (a result travels down the rail, a changed line brightens), and nothing moves with
*Reduce motion* on in your system. What you type on the page (an answer in the brief or under a
part, the changes you ask for, *Tell the team*) stays as it is while the page changes, and the
brief stays on the question you are answering. An answer box whose question was answered
elsewhere (another tab, Home) goes, and your words wait above the *Tell the team* box as *Not
sent*, to *Put back* (addressed to that part) or *Delete*. An answer whose reply was lost on its
way back (the part may have it) waits there as *Not confirmed*, with *Put back a copy*, as the
composer's messages do. Either waits on its own team's page, even if you have opened another
team since.

**Short names, faces and the worker's tabs.** Workers are named in the Router's lines and each
other's chats by one short name: a team's worker by its part's name on the team page, another
from its first task, ending on a whole phrase (*Token Scout*; change it in **⋯** → *Short name*,
the team page too), with a face: its first character in a color of its own (workers started together never
share one; a team's part has its part's face, as on the team page). A worker's chat has *Work*
(everything), *Tools* (its steps) and *Reports*. What it and other workers told, asked and
answered each other is a line each in *Work*, in its place: theirs (*↔ QA checklist asked this
worker: Which flags ship on by default?*) and its own (*Told …*, *Asked …*, *Answered …*); click
it for the words and *Open*. In the
Router chat several such messages in a row are one line (*↔ 5 team messages · 1 waiting 9 min*),
opening to the last three.

**Who a worker works with.** At the top of a worker's chat (it scrolls away with the history), a
box shows the workers it told, asked or answered, or waits on (and those that did so to it), from
any request: folded to one line (*Works with 3 workers · Release notes waits on this worker*,
amber while a wait holds one up), open, a small map: this worker in the middle, the others around
it (five, then *+N*), each with its status and agent. Each line is named for what passed last and
counts the messages between the two, the same at both ends (*answered · 2*; a result handed over
counts too). A wait is dashed (*waits on*), amber while it holds one up: on a task's result, or on
a worker's word (its worker reads *waiting on a worker*); once done it stays as *waited on*.
Click a worker to open it, a line's name to show its latest message in this chat.
It opens by itself while something is held up (folded on a phone); fold or open it and it stays so
for that worker. A worker in a team has *Open team* there.

**A question held up for half an hour.** A question between workers that holds its asker's task
up for half an hour comes under *Needs you*, a card per question: *Nudge* tells the one asked
that its asker waits (once every half hour), *Open* shows the team or the chat. The Router isn't
handed the messages: its next turn gets a short digest (who told or asked whom, what waits), and
it reads the thread only when you ask or a question there holds a task up.

### Routing to the right worker

Your message reaches the Router with the workers whose record matches it (title, task, files,
branches, reports; keyword search, Chinese included). For a subject a worker already knows, the
Router:

- **continues** its task (a correction, more information, a follow-up; a finished task reopens),
- gives it a **new task** with its own result to review, or
- starts a **new worker that builds on earlier results** (`context_from`) for an independent
  change with its own branch and PR, or work that must run in parallel: it gets the earlier
  results, folders and files, not their conversations.

Ask for a new worker in so many words ("a new worker", 新开一个 worker) and you get one; *new
because* quotes you. `spawn_worker` refuses once when related workers exist, so the Router
decides explicitly; so does a new task for a worker given one in the last half hour ("oh wait,
one more thing" is more of that task), unless the Router says why it's another. The timeline
shows *New task … for …*, *Continued in …* or *Started … · new because …*.

**A worker whose branch started before newer commits is told.** A worker with its own
worktree may get more work: a new task or follow-up from the Router, or your own *Follow up*,
*Request changes* or message in its chat (not an answer to its question card). If the branch it
started from has commits since, the message says so: *main has 1 commit your branch … doesn't
have (main is at ae58c6a; your branch started from 4f1c2d0)*. That branch is origin's default
branch as last fetched, or your own checkout's branch for a repository with no origin. If the
request is about those commits, the worker brings them into its branch first or explains in its
report why it didn't. Chief of Staff doesn't fetch anything to check this.

**A busy worker's new task starts at once.** When the worker that knows the subject is busy (two
or more tasks open, or at work for twenty minutes straight) and a slot is free, its new task goes
to a **second worker** that starts with its conversation so far (Copilot's session fork, up to
its last finished turn) and a note on what the first is doing. It works in its own folder and
branch; the first goes on undisturbed (if you had just rejected its draft, it is told a second
worker has the new request). The Router chat says *⑂ Started a second worker from “…” (it was
busy) for “…”*; the sidebar shows ⑂, its row *Worker from “…”*, and its chat *Its context went
to a second worker for “…”*. Work you ask for in parallel goes
to a second worker at once, busy or not, and a new worker you ask for on a known subject can
start from that conversation too. With every slot taken, or when only that worker can do it (its
branch or PR, or you asked for it), the task waits. On Codex or Claude Code (not forked yet), or
when a fork fails, the second worker gets a brief instead (tasks, findings, folders and files) and
runs where any new worker would, or on the agent you named.
Always on since 0.1.65 (its switch is gone; `fork_busy` stays `true` in the saved settings for an
earlier version).

### Closing, reopening and limits

- Workers close themselves when their PR is merged or closed. Finished workers that follow
  nothing close after 24 hours idle (*Close finished workers after*, Settings → General → More),
  unless something of theirs is under *Needs you*.
- Talk to a closed worker, or press *Reopen*, to continue with its conversation and checkout.
  Closing a worker at work stops it and cancels its open tasks (the Router hears of it); reopening
  brings back the ones it had started, stopped, waiting for *Go on* or *Cancel*. What a worker
  left running (a dev server) ends when you close it, or Chief of Staff.
- At most *Workers at once* (Settings → General, up to 1000) run together; the rest queue.

**Your computer stays responsive.** An idle session is light (about half a megabyte; one that
has worked, about ten, plus the MCP servers it starts); what weighs is what workers run.

- While less than 10% of memory is free (macOS's memory pressure, Linux's available memory), new
  work waits (*Waiting for memory: 6% free on this computer*) and starts once memory frees up.
  Running work is never stopped.
- A worker quiet for ten minutes lets go of its Copilot session, ending the MCP servers it
  started; its next message picks it up where it was. Not one in a turn, waiting in one for you,
  with a command still running, or open in a terminal.

### Your other sessions

*Other sessions* in the sidebar lists sessions Chief of Staff doesn't manage, the ones you
started in a terminal (Codex's and Claude Code's too, while those agents are on). Those open in a
terminal now come first, marked *open*. Opening one shows its latest conversation, kept current.

**What is listed.** Sessions a program made (through Copilot's SDK, a script's batch) are not
listed unless you continued one in a terminal; when in doubt, a session is listed. Left out:

- one-shot `copilot -p` runs when something shows a program made them: ten or more starting with
  the same words, each ended within 5 seconds of its answer and begun within two minutes of the
  one before (or 30 seconds after it ended); or two or more named alike `batch: …` with `copilot
  -p --name`;
- a worker's, made while it ran a command in its folder (for as long as the command ran; two hours
  if its end wasn't seen), or where a `copilot -p` command of its ran (its folder, a folder it
  went to, `/tmp` or `$TMPDIR`).

Time and folder alone are not enough: your questions in a folder a worker also uses stay yours,
and a few alike (five to nine) stay listed (`chiefofstaff tidy-sessions` names them). A single
`copilot -p` you run, and every session you typed more than one message in, resumed or have open
(unless named `batch: …`), is listed. After an upgrade, what an earlier version decided is decided
again, oldest first. Workers name each batch call `batch: <their task>` and give it its own
`COPILOT_HOME`, so those sessions never reach yours. The Router doesn't see the left-out ones
either.

**Moving them out of the way.** `chiefofstaff tidy-sessions` shows which old sessions it would
move (how many, how large, examples, who made them, what was learned from them) and the few alike
it leaves, after reading every log; it changes nothing. `chiefofstaff tidy-sessions --apply`, in
your own terminal, moves
them to `~/.copilot/session-state-moved-by-chiefofstaff/<date>/` with a `manifest.json`; move a
folder back to have a session again. Nothing is deleted; sessions open now, changed in the last
hour, or that couldn't be checked stay. Words read from them and not learned from yet are dropped;
styles or habits learned from them stay until you remove them in Settings → *You*.

**Where each stands.** Each row's dot is read from the log Copilot keeps (no model call; nothing
stored or sent): amber when it asks you or it's your turn, a pulsing ring while it works, dashed
after 15 minutes without progress, a ring when idle, green when finished; for a wait, how long
replaces *open*. Hover for the question or last answer. At most five rows show, those waiting for
you first (*N more*). A row whose status can't be told looks as before and says why. Off: *In the
sidebar, show where my other sessions stand* (Settings → General → More).

**Continue one here** by sending it a message: it becomes a worker with its conversation so far,
working in its own folder (nothing moved or copied), checked as every worker is. One you started
with `--yolo` or `/allow-all` keeps that mode in its log, and Copilot restores it whenever the
session is reopened: Chief of Staff puts it back to asking before each command (*Checks restored
for …*, said once). *Copy resume command* gives `copilot --resume <id>` to continue in a terminal
instead. The Router knows these sessions too and can read one open in a terminal, but never types
into it; to continue one that isn't open anywhere, it asks you first (*Continue a session
here?*).

**Open in a terminal.** Chief of Staff never writes to a session another window has open (two
writers would mix up its history). Such a session, or a worker you opened in a terminal, is shown
read-only, *Working in a terminal* with its current step; continue there, or `/exit` there to
message it here. The Watchdog and idle closing leave it alone meanwhile. What a worker did in a
terminal shows in its timeline, also when Chief of Staff wasn't running. To open a worker there,
**⋯** → *Continue in a terminal* (any open worker that isn't working) lets go of it first and copies
its agent's command, `copilot --resume <id>` for Copilot. A Copilot worker resumed by hand while
Chief of Staff still holds it (until it lets go of a quiet one) can hang on *Resuming session…*.

In a timeline, what a session says on the way to its next steps ("Now the tests:") folds into the
line of steps; its answers, reports and questions stand out.

## Where workers work

You set one **code folder**: where your repositories live, like `~/workspace`.

```
~/workspace/                 your code folder
  acme-api/                  your repositories, one copy each; workers never touch them
  acme-web/
  .chief/                    Chief of Staff's task folders (hidden)
    fix-login-a1b2/          one folder per task
      acme-api/              a git worktree of acme-api on branch chief/fix-login-a1b2
    research-flags-e5f6/     research: an empty folder for notes
```

- **Projects.** Every git repository in the code folder (two levels down) is a project. The
  Router matches a task to one by its name, git remote and README headline, and asks you on a
  card when it isn't sure. One a task needs that isn't there (a GitHub `owner/name` or a git URL)
  is cloned into the code folder once and stays.
- **Worktrees.** Each worker works in its own task folder, with a **git worktree** of each
  repository it changes, on branch `chief/<task>` from the latest default branch of `origin`
  (only that branch is fetched, once for workers that start together). Your checkouts are never
  touched, and parallel workers never share one.
- **Clones a worker makes** in its own folder count as its checkouts at its task's end. Chief of
  Staff reads them through a git folder of its own, without their git config or filters, so files
  git-lfs keeps are not compared (*2 LFS files not checked*).
- **Your checkout, to read.** A task that changes no code may read your own checkout, but nothing
  it does writes there, on any agent, with or without the sandbox: edits are refused, and so are
  commands that write there (a redirection, `tee`, `sed -i`, `cp`, `mv`, `rm`, `touch`, git that
  changes files, the index or branches, an install, a build or a test run), and a program Chief of
  Staff can't read run there on files there. Such a command gets the worker a copy of its own, made
  once: a worktree of your checkout's commit with your uncommitted changes copied in (never
  through a link; files over 20 MB, links leading out and nested repositories are left out, and
  it is told which). On Windows, PowerShell and cmd lines are read the same way. A worker in its
  own worktree can't write in the checkout it came from either; a build or test it runs there runs
  in such a copy, on your files as they are.
- **Working in place.** A worker starts in your own folder (no worktree), and may change it, only
  when you ask in so many words for the work to be done there (*directly in my folder*, *no
  worktree*; in Chinese *直接在我的目录里改*, *不用 worktree*). Words that say not to (*don't work
  directly in my folder*, *do not do this without a worktree*, *不要直接在我的目录里改*) never
  count. Asked in other words, such as another language or only *in place* or *not a copy* (of
  what?), or both ways at once, you confirm it on a card first (*In my folder* or *In a copy*);
  otherwise the worker gets a worktree of its own. Each decision or question such a worker asks
  you says *Acts in your own checkout, not a copy* and names the folder.
- **Follow-ups** go to the same worker and folder. When a worker closes, its worktrees are removed
  if they hold nothing uncommitted (branches stay); reopening brings them back. A worktree with
  ignored files you may want (an edited `.env`, a report) is kept, its build output deleted (see
  [Disk space](#disk-space)).
- **Fresh checkouts.** A worktree has no dependencies and none of the ignored files: workers
  install what the project needs (per its README or `AGENTS.md`). Gitignored files it needs are
  copied from your checkout: `.env` and `.env.*` by default, or what a `.worktreeinclude` at the
  repository root lists (gitignore syntax, as Claude Code uses). Only ignored files, and never for
  workers that read Slack.

Settings → General → More → *Other project folders* adds folders outside the code folder;
*Task folders* puts task folders elsewhere. A worker's header opens its folder in Finder or VS
Code.

### What workers load

Workers run like the sessions you start in a terminal with their agent: they load your plugins,
MCP servers (yours, your company's, a repository's own `.mcp.json`), skills and custom agents,
and their commands can use what yours can (your tools, keychain, Docker, other repositories). A
worktree of a repository you trust in Copilot is trusted too. Workers follow your settings for
Copilot's own sandbox if you use it. Copilot's experimental extensions load too, except while
Chief of Staff runs Copilot's own version because yours is newer than it supports.

### Folder settings (with the sandbox on)

Without the worker sandbox (the default), a worker already runs commands as you, so its folder's
agent settings are never held for your word and nothing is checked. A hook or server it plants
stays in that folder and loads in later sessions there, yours too: turn the sandbox on for
repositories you don't trust. With it on:

- **What is held.** A repository's hooks and MCP and language servers (`.github/hooks/`,
  `.mcp.json`, `.github/mcp.json`, `.github/lsp.json`, `.github/copilot/`, `.github/extensions/`,
  custom agents in `.github/agents/` and `.claude/agents/`, the hooks of `.claude/settings.json`
  and `settings.local.json`) and the scripts they run (a hook's `check.sh`, an MCP server's
  `tools/server.py`) would run outside Chief of Staff's checks.
  Chief of Staff keeps what they hold when it makes a worker's folder, or first hands a worker
  your checkout, and the timeline says once which ones workers there use ("Workers in ~/code/app
  use the agent settings there: .mcp.json."). A file carried from your checkout counts as your
  checkout holds it. Any other folder found with such files waits for you to look once.
- **When they change.** They are read again before each turn and start, and as a tool starts
  when a quick look sees a change. If one changed (a worker wrote it, a merge brought a teammate's
  change, you edited yours), the worker starts no turn there (one at work stops) and its timeline
  says what changed. **Use these settings** lets it go on, with the task it was on; undoing the
  change does too. It shows *waiting for you*, and the Router hears it once. Settings too many or
  too large to check wait the same way; the button then uses them unchecked until they change.
- **Most changes never ask.** Settings byte for byte as the commit the checkout was made from, or as
  your checkout's trusted copy holds them, are yours. A `settings.json` changed only in keys that
  run nothing (`model`, `theme`, `outputStyle`, `spinnerTipsEnabled`, `alwaysThinkingEnabled` in
  `.claude/`; `model`, `effortLevel`, `contextTier`, `respectGitignore` in `.github/copilot/`;
  `$schema`), or an `enabledPlugins` turning on only plugins you have on yourself (same marketplace,
  not redefined there), goes through.
- **Your word in its chat.** A message to a waiting worker shows **Use these settings**, **Start a
  new worker** (the task goes on in a fresh checkout, your message with it) or **Cancel
  message**. Saying it plainly ("use these settings", "approve", 同意; a bare "ok" right after the
  line that asks) counts for the settings that line showed, with *Undo*. A worker in its own
  worktree that waits 15 minutes hands its task to a new worker in a fresh worktree; if the task is
  cancelled or replaced, it closes, and what you wrote goes to the task's new worker or is dropped
  with a line on Home.
- **Servers it develops.** What a server runs (its build, `node dist/index.js`) is the worker's
  to build and edit: nothing waits.
  When it changed since you last let it be used, that server is off for the worker from its next
  turn, quietly listed under [Handled for you](#your-ok-and-handled-for-you) with *Turn on*; only
  when the worker calls it does its timeline say so.
- **Links and project code.** A settings file that links out of its folder is compared by what it
  leads to, and never used if that's a folder workers can write; a link to an agent's own folder
  (`~/.claude`) or a special file is never used; a program a setting runs through a link (a
  virtualenv's `python`) counts as one on your PATH. When a setting runs project code Chief of Staff
  can't hold (`uv run`, `npm run`, `npx`, a loop or pipe it doesn't follow), the timeline says
  once that changes to it aren't caught. Agent homes (`~/.codex`, `~/.claude`, `~/.copilot`) are
  never read as a folder's settings.
- **Workers can't change them.** Their tools don't edit those files; their commands can't change
  them in your checkout, nor, in their own worktree, the MCP server files Copilot loads by itself
  or the scripts hooks run. Before a merge, rebase or pull, a worker checks what it would change
  (`git diff --name-only HEAD...main`) and tells you in one line if it touches them; an update
  that fails partway gets it told to put its tree back.

### The sandbox

With the **sandbox** off (the default), a worker's commands run as you on any agent: they can
change or delete any file you can (Chief of Staff holds only a few for your OK, such as `rm -r` of
your home or root and a push to the default branch, and with *Ask first*, `sudo`, each in the ways
[Known limits](../SECURITY.md#known-limits) lists: some other names of your home folder aren't
read).

With it **on** (Settings → General → Workers → *Advanced*, off by default; always for workers
that read Slack, except on Codex):

- Shell commands write only to the worker's workspace, checkouts and repositories' `.git` (not
  their hooks or config, your checkout's `HEAD` and index, or files git would read in their place
  such as `.git/commondir`), and can't read `~/.ssh`. They can't use Docker or Kerberos tickets, or
  read your home and other repositories.
- On Copilot they never see your GitHub token and can't use your keychain: git and gh sign in
  through Copilot's local proxy with stand-in values. Claude's sandbox leaves the keychain, where gh
  keeps its login, reachable on macOS; Chief of Staff refuses a command that prints a token, as the
  floor reads a line ([Known limits](../SECURITY.md#known-limits)). A `GH_TOKEN` or `GITHUB_TOKEN`
  you start Chief of Staff with is kept out of every worker's commands' environment, sandboxed or
  not (below), and in Copilot's and Claude's sandbox a command can't read it in its agent's own
  process either (`ps` shows no other process's environment there).
- On macOS, Copilot workers use `gh` in it once Copilot's certificate is trusted: while the sandbox
  is on, Copilot runs workers and the certificate isn't trusted, Settings → General → Workers →
  *Advanced* opens by itself with a line saying so and *Trust the sandbox's certificate*, which
  shows what it runs (`copilot sandbox ca create`, then `copilot sandbox ca trust`; `rotate` when
  one must change first), asks first, and runs them (macOS asks for your password); if it fails,
  *Try again* and the commands under *Details*. Claude Code's sandbox needs no certificate. Codex
  can't run workers while the sandbox is on.
- It needs macOS or Linux (`bwrap`); on Windows commands run unsandboxed. On Linux it can't hold
  a file that doesn't exist yet, so Chief of Staff looks for new git files that change what git
  runs (`.git/commondir`, a new `hooks/`, a `config.worktree`) after each turn and before it runs
  git: the worker waits until you click **Use it** ("A git file appeared in .git (commondir)…").
  One in the private folder of a worktree Chief of Staff made is moved aside by itself, with *Put
  back* under *Handled for you*.
- The sandbox holds paths, so Chief of Staff also remembers each `.git` folder a worker could
  replace and compares it before and after each turn: one replaced makes the worker wait, with no
  git run there, until you look (`ls -la .git`, its `config` and `hooks/`) and click **Use this
  .git**.
- Workers may start servers on localhost (a test's server, Gradle's daemon); your own Gradle
  daemons' and Jupyter servers' tokens stay unreadable (their folders, `~/.gradle/daemon` and
  Jupyter's `runtime`, are made empty if missing). Workers that read Slack can't reach
  localhost.
- On macOS some tools behave differently inside it: Playwright's Chromium runs in a single process
  (Firefox, WebKit and full Chrome can't start); Java reaches github.com only once the certificate
  is trusted; uv before 0.9.29 crashes there (`brew upgrade uv` or `uv self update`). Workers are
  told, and report it rather than retry.
- Hooks of your Copilot plugins run in the sandbox too; one that writes elsewhere fails, noted
  once. Add its folder under *Also writable in the sandbox* to let it write.

### Workers' caches

Sandboxed workers share package caches in a folder of their own
(`~/Library/Caches/chiefofstaff/workers` on macOS, `~/.cache/chiefofstaff/workers` elsewhere): what
one downloads, the next finds. Your caches are read-only to them, so a worker never changes what
your builds run, yet nothing you have is downloaded again:

- Gradle reads your dependency cache, Maven your local repository and Go your module downloads
  directly; Playwright finds your browsers through links.
- The rest (npm, pnpm, Yarn, Bun, pip, uv, poetry, pre-commit, corepack, Cargo, NuGet, deno,
  Electron, ccache and sccache, Gradle's and Maven's distributions, Go's build cache) is copied
  from yours in the background as copy-on-write clones. Where the disk can't clone (ext4, another
  volume), up to 8 GB and a quarter of the free space is copied, and the first worker after a
  start may download the rest once. Each pass looks only at folders of yours that changed.
- Each worker's shell gets its tools pointed there, and a temporary folder of its own, so installs
  and builds work as in your terminal: uv's Pythons and tools, corepack's pnpm and Yarn, Maven's
  wrapper, `go get`, your Go tools at `$(go env GOPATH)/bin`, and Gradle (without native libraries,
  with its own daemon). Your caches are found where your own configuration in home keeps them
  (`cache=` in `~/.npmrc`, pip's `cache-dir`, Maven's `localRepository`…), never where a project's
  says.
- *Start workers' caches from yours* off (Settings) keeps your caches out of theirs. **Storage**
  shows the folder's size, and *Clear* empties it when no worker uses it (a Yarn PnP worktree then
  needs `yarn install`). On macOS node-gyp builds native modules there too, with your headers
  linked in (npm 11.5+ warns "Unknown env config devdir"); Electron's `@electron/rebuild` keeps its
  headers in `~/.electron-gyp`, read-only to workers.

**What sandboxed workers read.** Copilot's *dev-tool access* (which opened your caches read-write)
is off for them: nothing in your home is writable but that folder and their temporary folders, and
they read only what Chief of Staff names: their toolchains (your `PATH`, `~/.local/bin` included;
nvm, pyenv, asdf, mise, SDKMAN, JDKs, uv's Pythons, rustup for a Rust project…) and, on your own
tasks, the few caches they read in place (Gradle's, Maven's, Go's modules, Playwright's browsers,
pre-commit's hooks, Yarn's global cache, pnpm's store) and what a private registry needs
(`~/.npmrc`, `~/.m2/settings.xml` and `settings-security.xml`, pip's, uv's, poetry's and Go's
configuration, `~/.netrc`, Cargo's credentials, mise's configuration).

**Workers that read Slack** have caches of their own in their workspace, can't read yours or the
registry and credential files build tools use (`~/.npmrc`, `~/.m2/settings.xml`,
`~/.gradle/gradle.properties`, `~/.pypirc`, `~/.netrc`, `~/.git-credentials`,
`~/.aws/credentials`…), and of a toolchain read only what runs (`bin`, `lib`, `share`), never its
configuration or caches (a node's `etc/npmrc`, Maven's `conf/settings.xml`, Homebrew's `var`,
GOPATH's modules, pnpm's store). Each worker's shell setup is its own and goes when it closes. Chief
of Staff never writes through a link a worker made there. No worker can change Chief of Staff's own
code or Python, unless you asked it to work in place in Chief of Staff's own checkout.

### Disk space

Workers' builds fill folders fast, so Chief of Staff cleans up after them and watches the disk:

- **When a worker closes**, what a build makes again is deleted from its worktrees, and only what
  git ignores: build output, dependencies and caches (`build/`, `node_modules/`, `.venv/`,
  `.gradle/`, `.next/`, `*.egg-info`, `__pycache__`…). The worktree stays only for your other
  files (logs, an edited `.env`, a report) or uncommitted changes, with why recorded. Tracked
  files, new files, a folder with its own `.git` and anything a link leads to are never deleted.
- **A worker idle for 3 days** (*After idle (days)*, in Storage) with nothing queued, running or
  waiting gets the same cleanup, never while a program runs in its folder, another open worker
  uses it, it is open in a terminal, or it is marked *Keep its files*.
- **Free space**: below 30 GB or 5% of the disk (whichever is more), one alert names the biggest
  folders and what can be cleaned. Below 10 GB or 2%, new worker turns wait ("waiting for disk
  space") while running ones go on. Both clear once there is room.
- **Storage** (the disk icon, amber or red when the disk is low) shows free space, each worker's
  folder largest first, what can be cleaned, why a kept worktree stays, recent cleanups, and what
  it couldn't delete. From there: review a worktree's files, clean its build output, delete a
  closed worker's worktree (type "delete"; its branch stays), mark *Keep its files*, and set what
  counts as build output or must never be cleaned. A worker's size includes the git folders Chief
  of Staff keeps to read its clones (packed past 256 MB, gone with the clone).
- **uv's cache** is shown, never deleted. Each `uvx chiefofstaff@latest` of a new version leaves
  an environment there; `uv cache prune` removes unused ones. Never run `uv cache clean` while
  Chief of Staff runs: it can delete the environment it runs from. `uv tool install
  chiefofstaff`, then `uv tool upgrade`, avoids the pile-up.

## Receipts

A worker's report is its claim; receipts are what Chief of Staff observed:

- **Commands** it ran and their exit codes, recognized as tests, checks or builds (also tests run
  through a project script, known by the runner's summary, and runs it handed to a sub-agent).
- **Changes**: commits and edits in its checkouts (`git diff` against where its branch started),
  each task's own, from when it was taken up to its result, less what other work changed in
  between. In a folder of yours (not a worktree), a file is the task's when its edits wrote it,
  or it changed while one of its commands ran (by the time the agent says it ran, since 0.1.83) that
  names it or writes files it doesn't name (a
  glob, a script); what you, a pull or another task changed meanwhile is not counted (*not
  counted: 2 files*). A new file too large to count is *1 large new file*.
- **PRs** it reported, with their state and checks.

The review card shows them under *Observed* and flags disagreements: *Says tests pass, but no
test run was observed*, *The last test run failed (exit 1)*, *Checks are failing on acme/app#7*,
*Says it made changes, but its checkouts have none* (each report says whether it changed files).

- **✗→✓ tests**: the same tests (or more) failed, then passed, with code changed in between (an
  edit of code, not notes, by the worker or a sub-agent, or a command that wrote it: a patch,
  `sed -i`, a script, a formatter). Another test failing first, or a rerun with nothing changed,
  is *✓ tests*; tests that passed before the last code edit say *✓ tests · before last edit*.
- **Live.** The card updates as soon as a test run, push or commit ends, also after the report.
  A run still going shows *… tests running*. A command that never ran (refused, blocked) is no
  failed run; in `pytest && git push`, a rejected push is not failed tests.
- **PR state**, as GitHub has it now: *app#7 · ✓ CI · approved*, *CI running*, *✗ CI* (hover for
  the failing checks), *merged*. When the PR's checks passed after the last local test run
  failed, the card says so (*✗ tests locally*, and *The last local test run failed (exit 1), but
  the checks on … pass now*): CI has the newer word.
- **CI that never started** (Actions minutes or spending limit used up, account locked) is no
  failure: the card says once *CI didn't run on app#7: GitHub Actions minutes are used up*, and
  nothing asks for a fix. A PR of yours whose only unpassed checks never ran is still offered to
  merge on *Your OK* (*Merge? · CI didn't run*, with what its worker checked itself); when branch
  rules require those checks, *Merge* says so.
- *Copy report* puts goal, result and receipts into markdown.

**Acceptance criteria.** For work that can be checked, the Router gives the task 1–4 *done when*
criteria: a test that passes, a command and its output, a request and its response (for a bug
fix, a regression test that fails before and passes after). The worker reports each with its
evidence; the summary it writes never counts as evidence.

| Mark | Meaning |
| --- | --- |
| ✓ | **Verified**: the evidence names a command the worker was seen running, and it passed (a search that found nothing, `grep` exiting 1, backs "none remains") |
| ~ | **Claimed**: reported as met, but nothing observed backs it |
| ✗ | **Not met**, or reported met while the command behind it failed |
| – | **Not checked** |

Above them, one verdict: *✓ Verified*, *Partly verified · 2/3*, *Criteria not verified* or *✗ Not met*.
The separate *✓ tests* chip means a test command passed, not that it proved the requested result. A
criterion is verified only by a run of all the tests it speaks of ("all tests pass" needs the
whole suite, not one file), on the code as it is.

**When you ask for changes, the criteria can change too.** After *Request changes* (or a
follow-up that asks for more), the worker restates the *done when* criteria for the revised
task: it keeps the ones that still apply, rewrites the ones your request changes and adds new
ones. After *Request changes*, the first report that leaves them out is sent back to ask for
them. The card then checks the restated criteria. The earlier ones stay visible but are not
checked: *Done when rewritten by its worker after your changes · 2 earlier criteria not
checked* (hover to see them). Nothing reported for the earlier criteria counts toward the new
ones. Autopilot never accepts a result whose criteria its worker rewrote.

**Evidence is about one version of the code.** The card shows the commit it was checked at (*at
2dbecc5*, *+ edits* for uncommitted ones). When the code changes after that (more commits, edits,
another task in the same worker), or a decision it relied on changes, the card says *Out of date*
and why; not when a later task changed other files.

## Reviewing changes

Click the changes on a review card (*+12 −3 in 2 files*) to read the worker's diff: its commits,
uncommitted edits and new files from where its branch started (also after the worker closed).
Click a line (or Tab to it and press Enter) to comment; *Send to the worker* sends all comments as
one follow-up, each with its file and line, and the task comes back for review when it's done.

**Create PR** pushes the worker's branch to `origin` and opens a pull request with your `gh`:

- titled from its commits' subjects (else the task's title), with its report as the description
  (less what it said about pushing or a PR) and what was checked; an open PR from that branch is
  reused;
- pushed over http(s), ssh, git or a local path, as all of Chief of Staff's own fetches and pushes
  (never through a remote helper such as `codecommit::`); from a clone in the worker's folder, only
  to GitHub's own address for the repository;
- uncommitted work is not pushed: follow up and ask the worker to commit first (also work in a
  submodule; one Chief of Staff can't read says why, with *Open it anyway*).

An open worker then follows the PR (reviews, comments and CI go to it). Its task stays under
*Monitoring* until the PR is merged or closed, and waits for your *Accept* (merging doesn't
accept it).

## Share links

*Share…* (a finished card's **⋯**, right after *Copy report*; also a finished report in its
worker's chat, and its line on Home) makes a link to the card that anyone holding it can open in a
browser, with nothing to install or sign in to.

- **The preview** shows what will be included. What looks private (tokens, keys,
  passwords, private or internal addresses, Slack links, email addresses) is in red: *Remove* (the
  whole secret: a private key's block, an AWS key with its secret, the password in a link) or
  *Keep* each; all exports wait until all are decided. Paths are shortened. Never shared: the
  worker's conversation, the changes themselves, cost and Slack threads. A card is shared as it is
  now. *Share…* on a report shares that report: the card while the report is its result; once its
  task is at work again, has a newer result or is gone, the report as it was filed (its words,
  title and time, none of the card's checks, criteria or PRs), and the dialog says so. A progress
  note or a question has no *Share…*.
- **Offline link:** paste it into a browser address bar. No app, sign-in or web host needed.
  **Link for Chief of Staff:** click it with 0.1.65 or later running locally on port 8765.
  **Download HTML file:** a script-free copy, also usable when a link would be too large.
  Anyone with a copy can keep or forward it. Sender not verified; dates are informational.
- **Older links only:** *Share…* on a card with a live gist link shows it, to copy or *Revoke*;
  Settings → You → *Shared links* lists those links. Their existing encrypted expiry and original
  viewer still apply. New shares have no gist, expiry or revocation.
- **Saving a report you received.** Paste a link alone into Home's message box (no worker, agent
  or card picked with it) and press Enter,
  or use *Open Home to save a copy* and confirm *Save on Home*. Opening the viewer alone does
  neither. Chief of Staff saves the card itself, as a line in the chat, and sends the
  link to no AI. It is someone else's words, read as information. *Start a task from this* puts it
  above the box: your words go to the Router with the card quoted. The same link again shows the
  copy you have, which stays after the link ends (⋯ *Remove* deletes it).

## When a session needs you

Sessions ask instead of guessing. Each ask is a card under *Needs you*, with a desktop
notification. A card you decide keeps its place a moment, saying what came of it, before the list
closes up; for half a second after a card came, moved or changed under a mouse that hasn't moved
(not as you scroll), a click of it lands on nothing there, so a double-click decides one card and
a card that just came in never takes a click meant for what was there (Enter and Space act at
once). The rows of *Prepared for you* and *Tasks* hold off a click the same way.

- **Decisions**: a choice that is yours (scope, a trade-off, a risky change such as a
  migration), with why it comes up, the options and what each means, and a recommendation; pick
  one or write your own. Workers that hit the same question share the card, and one answer
  reaches all of them at once, even mid-turn. A worker that asks again in other words updates its
  card (*updated 10:42*). Answering in the worker's chat, or with *Reply* on its task, answers
  its card too (a question back, "what does B change?", doesn't; with several of its cards open,
  one your words don't point to stays: say *npm test: allow once*, or *yes to both*). A card whose
  task is cancelled
  or fails leaves, and its worker is told; one asked with a result stays when you accept that
  result, until you answer or dismiss it. A closed worker leaves its card, and reopened, waits on
  it again.
  *Not now* leaves it undecided:
  the worker goes on with its own pick if that's easy to undo, or asks you again; *Undo* on that
  note brings the card back before the worker hears. See [Decisions](#decisions).
- **Questions**: a worker reports one when it needs you (asked again, it is the same question,
  updated), or uses the agent's own question tool (Copilot's `ask_user`) for quick facts. Your
  answer reaches it at once, and the Router hears it too. A question back in its chat leaves the
  question open (one that names an option, "use 9090?", answers it). Asked again in the same
  words a few minutes after you answered it on its card, it gets that answer, not the card again. A worker blocked on a teammate waits
  under *Monitoring* ("Waiting for “…”"), not here. A question-tool ask waits at most an hour; then
  the worker goes on, and the question stays, saying so, until you answer or dismiss it or its
  task ends (a replacing task inherits it). A later answer reaches the worker as a message on its
  task, also after a restart.
- **Forms and links**: an MCP tool asks for input, or for you to open a link.
- **Sign-ins**: an MCP server needs OAuth. Sign in in the browser tab; the card closes by
  itself. The agent keeps the sign-in for every session (see [SECURITY.md](../SECURITY.md)).
- **Connections**: an MCP tool works but says an account must be connected. Every session it stops
  (Watch for you included) shares one card: the last error, how many sessions wait, and the link
  (*Open link* only on your click; *Link supplied by …* when it isn't the server's own). Connect,
  then *I've done it*: each session retries once, and the card closes when a retry works (still
  failing, it says to check the tool in that agent in your terminal, then *Try again*). Watch for
  you scans again at once from where each watch was last covered; meanwhile Settings says
  *connection needed*. Workers reach MCP servers as their agent's client
  (*copilot-cli/chiefofstaff*, *claude-code/…*, *codex-mcp-client/…*), so a server that keeps
  connections per app needs one for each agent, and their cards say which (*… needs you to connect
  Glean for Claude Code*). A failure while Copilot's own sign-in card for that server is open joins
  it.
- **A folder**: the Router isn't sure where a task belongs. When the one folder it offers is a
  configured project, it is picked, the chat says so with *Change*, and no card comes.
- **Approvals**: Slack replies and PR reviews drafted in your voice. Edit and *Send*; or, under
  **⋯**, *Ask to redo…* (say what should change; a new draft comes) or *Reject* with a reason the
  session learns from.
  - A Slack draft shows where it goes (DM, channel, thread) and the latest message there, read
    from Slack, so you can check it answers the right conversation. When someone wrote there
    after the draft, *Send* doesn't send: the card shows what they wrote, with *Send anyway*.
  - A newer draft for the same conversation replaces the older one; a session can withdraw a draft
    that turned out wrong; an empty reply is never sent.
  - A worker's question about its draft ("send it?") is answered by what you do with it. Edits to
    a finished task's draft reach its worker with its next message, without waking it.
  - When someone asked for the review or reply in a Slack thread its worker follows, that worker
    is woken once you send, to tell them there.

The Router knows what waits for you (each card's recipient, what it answers, its task, the
workers' questions) and hears what you did with each draft.

There are no per-tool settings: Chief of Staff uses whatever your agents have (MCP servers,
CLIs). For a new ability ("read our company docs"), the Router starts a setup worker that finds
what is available, asks you to sign in, checks it works and records how in **environment notes**
for later sessions (editable in Settings).

### Your OK and Handled for you

What is safe is handled for you, and what only needs your OK is one card.

**Your OK** holds approvals that don't speak as you and aren't decisions: habits to keep, checks
to use, a changed decision to see, a folder to pick, a PR ready to merge, a sign-in, a session to
take over, your profile. One line each with its button (*Keep*, *Use*, *Got it*, *Merge*, *Sign
in*…); **⋯** has the rest and *Details*. Lines that are local and undoable in Settings (a changed
decision seen, a check, a habit not about secrets, money or what goes out) are marked *safe*, and
**Approve all safe** takes them, each checked again as it is then. It counts once everywhere. A
merge, a sign-in, a reply or review in your voice, a decision and spending past a limit are never
approved for you nor with others.

**Handled for you**, one quiet line at the end of *Needs you* while the last week has any, lists
what Chief of Staff did instead of asking, newest first, with *Undo* where it still means
something:

- a report with no code, no PR and nothing failing, accepted ten minutes after you last had it
  open (never while you do; a hidden or closed tab, or a computer asleep, isn't reading), or a day
  after it finished (*Undo* puts it back for good);
- a changed decision every affected worker said changes nothing for, closed;
- a habit your own words backed three times or more, kept (*Undo* drops it; once you undid more
  than one in five, they wait on *Your OK* again);
- the one configured project a task fits, picked (*Change*);
- with the sandbox on, a server that changed in a worker's folder, kept off (*Turn on*); on Linux,
  git files that appeared in a worktree folder of Chief of Staff's own, moved aside (*Put back*);
- what a start cleaned up: your messages to a worker held for its folder's settings that can no
  longer go, one line per worker with what became of the task (a worker left with nothing open
  closes, said in the same line).

Folder settings that wait for your word are not on *Your OK*: each is its worker's own row with
*Use these settings*.

## Decisions

Chief of Staff keeps your decisions ("v1 is email login only"), each with the tasks that rely on
it: your answers on decision cards (or in the worker's chat), and decisions you state to the
Router ("SMS login is out for v1"), linked to the work asked in the same message, and to a
finished task only when what it delivered relies on it.

**Change one and the work follows.** Tell the Router ("change of plan: SMS login is in after
all"). The new decision replaces the old, and:

- every worker whose task relied on it is told at once, also mid-turn; each worker once, however
  many of its tasks rely on it;
- finished tasks that relied on it reopen (only when the answer itself changed), their checked
  results marked *Out of date*;
- a *Decision changed* card shows before and now, the tasks affected, how many checked results
  need redoing, and what each worker confirmed (`ack_decision`). When nothing changes for any of
  them it closes by itself (under *Handled for you*); otherwise it stays for your *Got it*.
  Changes of one decision within two hours are one card.

Work that doesn't rely on the decision carries on untouched.

**One choice, asked once.** Whatever an ask comes by (a decision card, a worker's question or
blocked report, a question card, a Router note, an ask at the end of a report), it is filed under
its *subject*, the choice it is about. Sameness is decided by Chief of Staff, not the asker, with
no model call: two asks are the same when they share most of their telling words (numbers such as
*1.11* whole; Chinese by character pairs) and neither asks something the other doesn't. "Which
port should the API server use?" and "…the metrics server…" are two choices, as are staging and
prod. Two teammates who each waited for the other and then both ask you ask one choice.

**What an ask names tells it apart**, in English and Chinese, also when the options are the same
(since 0.1.83): for example a command (between backticks, after "run", or one that starts as a
common tool does: `git push …`), a file or folder, a branch or repository, a PR or issue, a link,
an @name, a #channel, a version, an amount, or a date or time. "Run `npm test`?" and "Run
`npm publish`?" are two choices, and so may be "Merge the PR?" and "Merge PR 13?" (only one says
which). The same name written another way is the same: backticks or none, other spacing or quotes
in a command, *PR 12*, *#12* or its link, *v22* or *22*, *May 3* or *3 May*. A plain word that
says more closely which thing is meant ("Restart the server?", "Restart the billing server?")
tells two asks apart too. It reads words, not meaning, and leans to a second card over an answer
you gave to something else; still, a detail only one of them adds ("… for the beta users") may go
unseen: the worker given your answer reads which question you answered, and asks its own if it is
another.

- **Within one request** (a team's workers) **or one worker's tasks**, asks of one choice are one
  card: *Asked by 2 workers + the Router: one answer reaches them all*, with each ask folded in
  (*Not the same* splits one off). A team's page says it once (*A and B ask you: …*).
- **Across requests** nothing joins by itself: the card says *Possibly the same as “…”* (and what
  you decided on it), and **Merge** makes them one.

**Any answer settles it.** A pick on any card, your reply in a waiting worker's chat, or the
Router passing on your answer (`answers_question`, *Answered through the Router*): every other ask
of that choice is answered where it was asked, each worker hears it once, and the Router once.

- Your pick, or your own words on a first ask, is kept as your decision on that choice, replacing
  the one before. Words that pick none of the options of a choice decided before are a note; the
  decision stays.
- A question with no options (a file, a token) is answered for every worker that asked, not kept
  as a decision.
- A card of a choice you decided before says so (*Decided before: you picked “1.11” at 10:01*).
  A card still open when its choice was decided another way replaces that decision when you answer
  it: never two in force.
- A decision the Router records on a choice you decided replaces it, as a change does; one that
  only says the same value in other words is kept quietly (nothing redone or reopened); one only
  possibly the same is kept beside it. A decision the Router records for tasks already given
  reaches their workers too.

**Asked again.** A worker that asks a choice you decided (in its request, or for its own task)
gets your decision back, not a card, with the question you answered and how to ask its own if it
is another one; it asks again only to have you reconsider, saying why. A
worker whose open tasks rely on a decision it wasn't told reads *Decisions in force for your
tasks* once, with its next message. A worker that asks before reading your answer (or a newer
message about its task) gets that instead, noted under *Handled for you*. A worker's open
question moves with its work to another agent. One that asks again what its open question asks
leaves that ask open.

**Reconsidering.** When what a worker found calls a decision into question, its card says *You
answered this at 10:02 (“…”). Asked again because: …*. **Keep** (or *Not now*) leaves your answer
in force; words that name no option are a note to the worker; picking an option replaces the
decision and tells every task that relied on it. Decided another way meanwhile, the card leaves.

**Done with an ask.** A *done* report that asks you something at its end is held once (the worker
is told to ask on a card or leave it out); sent again as it was, its ask becomes its question
under *Needs you*. Reported done while its own decision card is open, it is held the same way;
done again, the card leaves (*No longer needed: its task is done*).

A card keeps a worker's words whole: a long question, why or effect folds with "…" and **More**;
option words are never cut. A question over 1,500 characters is refused with how to say it
shorter, never cut silently.

## How you work: learned, and kept up to date

Chief of Staff keeps learning how you write and work, so its sessions get closer to doing it as
you would.

**How you write.** Every two hours (and on *Learn now*) it reads what you wrote since: Slack
messages you sent, your PR reviews and review comments (on the account active in `gh`; not what
Chief of Staff posted for you), commit messages in your projects (not those a worker or Copilot
made), what you asked your own Copilot sessions, and what you told the Router. Only your own
words; others' are never kept. Nothing is read before your first request: the first read comes
two minutes after it.

- A short-lived worker, which can only propose, describes how you write in each place: answers
  and reports to you, Slack DMs, Slack channels, PR reviews, commit messages (language, length,
  tone, greetings, formatting, a quote or two).
- Each style applies at once where it belongs (the Slack session and Slack readers get your Slack
  style; workers your commit and review style; the Router and workers answer you as you talk to
  them), and the Router chat says what was learned. Settings → *You* → *Writing styles* shows each
  with its version; *Undo* goes back one. *Learn from what I write* off stops reading.
- **Language** is never learned: answers are in the language of the message they answer, a Slack
  reply in the language of the message it replies to (or of what you said to answer). What you
  write to one worker changes only its answers; a task for a request that came without you (a
  Slack message) reports in that request's language.
- Of your Copilot sessions, only those you talked in (two messages or more) are read: not one-shot
  `copilot -p` runs or a single question, nor sessions a program, worker or script made (see
  [Your other sessions](#your-other-sessions)). What Chief of Staff on another computer of yours
  posted on the same account is learned as your own writing: you approved it.

**How you want work done.** Sessions also learn from what you do with their work: your decisions
(especially against a recommendation), review comments, follow-ups, notes on a retry, reasons for
a cancel, drafts you edit (each line comment you rewrite or drop, a verdict you change) or reject,
decisions you change, and instructions you keep giving the Router and workers. Only your own
choices and words count; what a session proposed is kept as context.

- Once a few new pieces come in, the learning worker turns them into **habits** (*Give every
  database migration a rollback migration*), each with where it applies and what it rests on.
- A habit your own words backed three times or more, and not about secrets, money or what goes
  out, is kept at once, with *Undo* under [Handled for you](#your-ok-and-handled-for-you). The
  others are on *Your OK* (*Keep*; *Details* opens the **Learned from your work** card to keep,
  reword or untick each). Only what you keep goes into your sessions' instructions.
- Settings → *You* → *Habits* lists those in use (remove any, or add your own: they apply from the
  next message). The page's last line shows how close the sessions get to you: the share of
  recommendations taken, drafts sent as written and results accepted as they were, over the last
  30 days and the 30 before. *Usage* shows what the tasks that used the most cost.

## Checks learned from mistakes

When a worker's test run fails and a later run passes after it changed the code, Chief of Staff
keeps both versions (git commits under `refs/chiefofstaff/`, never touching the worker's
checkout). A short-lived worker reads the failure and the fix and, when it shows a mistake that
can come back (a blocking call in async code, a forgotten migration), proposes a check: a shell
command that fails when the mistake is there (`! git grep -nE '^[[:space:]]+time[.]sleep' --
'src/*.py'`). The check first runs on both versions: it must fail on the mistake and pass on the
fix. A **Check learned from a mistake** card shows it with that proof; *Use this check* turns it
on.

From then on, when a worker in that repository says it is done with changes to files the check
covers, the check runs on a clean copy of its work. Failing, the worker is sent back once to fix
it (or say why it doesn't apply); still failing, the review card flags it. Settings → *You* →
*Checks* lists them, how often each ran and caught something, and turns any off. Checks run in a
sandbox (no network, no writes, nothing in your home but the repository readable), so they need
macOS (`sandbox-exec`) or Linux (`bwrap`), not Windows.

## Focus

**Focus** (top of Home) holds notifications for 30 minutes to 4 hours. The Router keeps working:
Slack messages that need a reply get drafts, code work goes to workers, noise is ignored; only
what it marks urgent (an outage, someone blocked on you today) gets through. The chat says
*Focusing for 1h*, and the top of Home until when. When it ends you get one summary: messages and
PR activity that came in, replies drafted (not those replaced or withdrawn), tasks finished, and
how many things need you, counted as *Needs you* counts them.

## Autopilot

Off by default. Tick *Autopilot* in Settings → General, under *On its own*. Its *Options*:
*Credits a day* (100 by default: a daily limit on what it spends), *Acts in* (*All your
projects*, or *Only these…*: one `owner/name` per line), and *Autopilot record* once it has run.
*Only these…* takes a worker when every checkout Chief of Staff made for it is of a GitHub
repository on the list, by its `origin` as the checkout was made. Another repository the worker
cloned itself leaves it out, and so does a worker with no project, or one started before Chief of
Staff kept that `origin`.

**Turning it on.** Home's *Autopilot* menu: *For 2 hours*, *Until 9:00 AM* (your daily summary's
time) or *Until I turn it off*. Or write one of its commands to the Router, exactly: `autopilot
on` (2 hours, or until that morning time if sooner), `autopilot until 5pm`, `autopilot for 3h`,
`autopilot until I turn it off`, `autopilot off` or `stop autopilot`; in Chinese `开 autopilot`,
`开 autopilot 到下午5点`, `autopilot 开两个小时`, `关 autopilot`. Chief of Staff answers these
itself, saying until when; anything else, near misses too, goes to the Router as usual. While it
runs, Home's header says *Autopilot · until 6:00 PM · 4 done · 2 waiting for you* with **Stop**,
and the sidebar *Autopilot until 6:00 PM*.

**What it does.** It adds no capability; it changes who answers. While it is on:

- **It answers only from what you said yourself**: a message you typed in the page (in that
  worker's chat, or to the Router when it gave that very message to the task), your answer to a
  decision card in the page, or a habit you wrote or kept there. Each answer quotes a whole
  sentence or clause of yours that names the option it chose (and no other) or holds the whole
  answer, from words where nothing says no, in English or Chinese (*Redis? No.* never means Redis;
  *Use Postgres, not Redis* waits for you). It shows in the worker's chat (*Autopilot answered:
  Postgres, because you said “Postgres for v1”*). It decides where the Router runs, with the
  Router's model and effort. Never your word: what workers note, what the Router writes or
  decides, files in a repository, away answers, Send to Chief notes and Slack messages.
- **It answers in the one place a question was asked**, settling it there, never kept as your
  decision. A choice more than one worker asked (or the Router noted too) waits for you, so your
  one answer reaches them all (*Set aside: others asked the same choice…*). A worker that asks
  again a choice it decided gets that decision while it is on (*Autopilot answered again:
  Postgres, as it decided before*); while it is off, the card is yours and says *Autopilot
  answered this at 10:02 AM (“Postgres”). Your answer changes it.*
- **While it looks at a decision card** (a minute or two), the task shows under *Running* as
  *Autopilot is looking at this*, not under *Needs you*; you can still answer (the row's ⋯ →
  *Reply…*). If Chief of Staff restarts meanwhile, the card is yours (*Set aside: Chief of Staff
  restarted before Autopilot decided*).
- **What waits for you**, saying why: what nothing you said settles (*Set aside: nothing you
  said settles it*), a recommendation alone, a permission that protects you (below), and
  anything irreversible or outside this computer (a migration, a release).
- **It allows a worker's command for you.** A command that waits on an *Allow once?* card is
  allowed once, as your own *Allow once* would (it runs once, within half an hour), and the
  worker's chat says *Autopilot allowed once: …*. It does the same for a worker you told to go
  on after its task finished, and for one still working in the turn it reported in; a card of
  a stopped task waits for you. Its OK lets through only what Autopilot may allow, however the
  command reads when it runs. The permissions that protect you wait for you,
  saying why (*Set aside: only you can allow pushes to a default branch and force pushes*; each
  of yours its line holds, since 0.1.81: *…force pushes, and what goes out in your voice*): a
  push to a default branch or a force push, and a PR's merge by a worker that asks first (by
  `gh pr merge`, GitHub's API or its MCP server: it lands on the PR's base); anything posted as
  you (a comment, reply, review or approval, on GitHub or Slack), or taken off an issue but its
  labels and milestones (a reaction), and a comment deleted (since 0.1.81); deleting a
  repository; your tokens and credentials (secrets, keys, gh's sign-in, what GitHub Actions may
  do with its token); your own files and
  work (your checkouts, your home folder's dotfiles, anything outside the worker's folders,
  another PR's branch deleted as it closes); publishing and making something public (a release
  in a public repository, a repository made public, a package, a gist, what a worker that reads
  Slack could send out, Actions variables of an organization or an environment or shown to other
  repositories: a repository's own it allows); deleting your home folder and the like on your
  computer (as the floor reads them), and a card for `sudo` (a worker that asks first gets one in
  the ways [Known limits](../SECURITY.md#known-limits) lists); and what Chief of Staff can't read,
  but a line it can't read whole counts as the strictest of what it names (since 0.1.83).
  So does a command whose line holds one of them anywhere, a card from before Autopilot could read
  it, and every card once today's credits are used. What the floor refuses outright (your
  credentials printed) stays refused.
- **A result is accepted only after its own run of the task's checks**: at the exact commit, in a
  private copy, offline (no network, credentials or keychain), with only the dependencies already
  there (workers' shared caches, filled from yours), the tree checked before and after.
  Uncommitted work, a weakened test or checks that reach outside the copy are left for you; checks
  that can't run offline wait for you (*Couldn't verify offline: it waits for you*); uv before
  0.9.29 crashes in the macOS sandbox, and its card says so (*Couldn't verify: uv 0.9.21 crashes
  in the sandbox; uv 0.9.29 or newer fixes it*). That run happens in GitHub Copilot's sandbox:
  where Copilot isn't set up (turned off, as with Claude Code or Codex alone, not installed or
  signed out), Autopilot accepts no result. Each one waits for you (*Autopilot checks results
  offline in GitHub Copilot's sandbox, which isn't set up here: it waits for you*), and Settings
  → Autopilot says so; it still answers cards for you. While Copilot is starting or can't
  start, results wait with *Couldn't verify offline*.
  On a new Copilot version it
  waits for that version's safety check first. *Done when* criteria about how the work is kept,
  such as *Test files are unchanged*, *The fix is committed on its branch*, *started from
  current main* or *the working tree is clean*, it checks itself in the repository (no test
  file in the branch's changes, a commit of the task's own on the worker's own branch, the
  branch has main's latest commit, nothing uncommitted), never by running the worker's `git`
  commands again; if one doesn't hold, the result waits for you and says why (*“Test files are
  unchanged” doesn't hold: its branch changes tests/test_more.py (since 4f1c2d0)*). Every other
  criterion needs a test, check or build it runs again, or the result waits for you (*“git log
  -1” isn't a test, check or build, so Chief can't check “…” itself*). A result it leaves for
  you says why on its row until you accept it or the result changes, also after the run ends
  (Stop, or at its time). An accepted result says *Accepted by Autopilot*
  (*Why* opens its entry), never yours. While its checks run, the task shows under *Running* as
  *Autopilot is looking at this*, not under *Needs you* (its ⋯ still has *Accept*). What waited
  on it starts.
- **It follows up with a worker whose task isn't done** (since 0.1.83), as you would with a
  "continue". A worker whose turn is over is told to go on after 10 quiet minutes, or 2 when its
  last words ask only whether to (*Should I continue?*, *要继续吗?*); a question or a card that asks
  only that is answered so (below). The message restates the task's goal and says to do only that. It is
  marked as Autopilot's in the worker's chat (*Autopilot followed up: go on with “…”*), and kept in
  the record and under *Followed up* in *While you were away*.
  - **What counts as asking only that:** the question's own words, with no choices or plain ones
    (*Continue*, *Stop*); or its choices, when one goes on with the task and every other only stops
    or waits: *Yes, write two.md (Recommended)* beside *Stop here*, *继续写 two.md* beside *先停*. It
    is answered with that choice. All the choice says must be in the task as it was given: plain
    words of going on (*the next one*, *step 2*, *the rest*), and files or things the task names.
    Two ways to go on, a *No* that does something (*No, roll it back*), and anything the task
    doesn't say wait for you. So may a worker whose task says to check with you, or to stop there
    for now.
  - **A worker that asks already when you turn it on** is looked at once then, as if it asked now.
    What it doesn't answer stays yours as it was, saying why. One that stopped early without asking
    is told to go on as above.
  - **It is silent when the next step may need your OK.** Each time, Chief of Staff reads all the
    worker said on its open tasks (its progress reports, and what it put off earlier), what it was
    told, and its goal; what a choice says it goes on to counts as what the worker does next. It looks for steps it recognizes, in English and Chinese: for example a
    table dropped, customers emailed, a payment, a DNS change, a deploy to production. Then its
    judge reads the same and must be sure nothing of the kind comes next. If a step is found, or the
    judge isn't sure or gives no answer, nothing is sent: the worker's last words come to you as a
    card under *Needs you*, saying why (*Set aside: its next step may need your OK (“drop the users
    table”)*). A task that says too little (*Clean up*, and nothing more) mostly comes to you too:
    nobody can tell what its next step is. The judge is a model and may misread, so each message
    also tells the worker to stop and ask you before it deletes data, contacts people, spends money,
    changes a domain or DNS, or deploys to production. The floor and *Ask first* hold as always.
  - **It adds the next steps you usually give**, where they apply: *run the tests* (it committed
    since it last ran them), *open a PR* (it committed and has none), *address the review comments
    on its PR* (its PR asks for changes). A step is learned from your own messages to workers in
    the page, once you gave it twice as a plain order (*Looks good, run the tests and open a PR*).
    A message with anything more in it, such as a condition or your OK first, teaches nothing. A
    step is left out when the goal, a later message to that worker or a habit you wrote says no to
    it, says when it comes, or says you'll do it.
  - **Its limits:** at most 3 times per task in a run, answers included; the second at least 20
    minutes after the one before, the third 40, and only once the worker did something since. Then
    the task waits for you. All of it is read again as the message goes to its worker, however long
    it waited: nothing is sent once its run is over, the task changed, or anything can't be read.
    Never a task you stopped or cancelled, nor finished work; nor a worker with a question or a card
    open for you, one that waits on something (a time it looks again, another worker, a PR it
    follows, a command it left running), one open in your terminal, or one you wrote to during the
    run (unless it then shows *No progress*: it is asked once where it stands). **Stop**, today's
    credits used, your own message to the worker, or anything new in its chat takes back one that
    hasn't gone out. While the Router reads a message of yours, none goes out: what you wrote may be
    about it.
- **It replies on Slack for you** (since 0.1.83), in the conversation the message came in: a DM to
  you, the thread of a message that mentions you, or a thread you handed over with 🤖. The reply your
  Slack session, or a worker that reads Slack, drafted goes out two minutes later, as your own
  *Send* would, ending with 🤖. Until then its card says *Autopilot sends this for you at 3:42 PM,
  ending with 🤖*, with **Cancel**. At most 20 in 24 hours, and 2 in one conversation. *Acts in: Only
  these…* doesn't limit what your Slack session drafted: Chief of Staff doesn't know which project a
  Slack conversation is about.
  - **Never where it could pass for your yes.** When a message there that you haven't answered asks
    for your yes, your OK or your objection, or says what its writer does unless you stop them (*I'm
    wiring the 40k now unless you object*), nothing is sent, not even *Thanks!*: the reply waits for
    you (*Set aside: they may be waiting for your yes or no*). Code knows common wordings of that in
    English and Chinese; for any other, and any other language, its judge decides (below). A message
    with no words, a file alone, waits for you too.
  - **When:** someone else wrote last there, in the last 24 hours; not a bot or an app, nor a
    message that looks automatic (one that ends with a robot, say: another person's own Autopilot).
    Nobody there is from outside your workspace, as Slack says it: no reply goes to someone of
    another workspace or a guest, nor into a channel shared with another (Slack Connect). Where
    Slack doesn't say, the reply waits for you. In a DM, its threads count as the conversation too:
    those under its latest 20 messages with a reply in the last three days. With more than five of
    them, the reply waits for you.
  - **What:** one line of plain text whose every sentence is a greeting, thanks or *I'll get back to
    you* in one of the usual forms, or your own words exactly as you wrote them, from that same
    conversation and the last week (at least three words of them; never words of yours that say no,
    ask, hedge or report what someone else said). Never a link, code, a mention, an emoji but its
    own 🤖, a file on your computer, what the privacy check of share links finds (a secret, an email
    address, an internal address…), or English or Chinese words it knows for a date or time, a
    promise, a decision, or what only you decide.
  - **Which words of yours count:** your messages in that conversation, what you type on its card
    (*Ask to redo…*), and what you tell the Router for that person: *Tell Alice in her DM: the
    export is fixed*. Chief of Staff reads your own message for whom it is for, whatever the Router
    says of it: one person, by a name only they go by among those it has seen in Slack, and the
    whole of the name you wrote: *Alice Wong*, *Alice from finance*, *Alice (legal)* or *Alice the
    lawyer* is nobody it knows when it knows only Alice Chen, and waits for you. Only the sentence after that address may
    be repeated (or all you put in quotes), and only there. Without *in her DM*, it is for the
    conversation the Router names. What you say for one conversation never goes to another, another
    thread of the same channel included.
  - **Its judge reads every reply**, thanks and greetings too, with every message there you haven't
    answered. It must be sure that the reply agrees to nothing, accepts nothing and lets nothing go
    ahead, and that words of yours mean there what you meant. It is a model and may misread; without
    its yes, the reply waits for you.
  - **Anything you write to the Router takes it back**, at once and whatever you write (but an
    Autopilot command): *Leave Alice to me* may be about it. Every reply that waits is yours again,
    on its card (*Set aside: you wrote to Chief of Staff meanwhile*). A reply drafted after your
    message goes out as usual.
  - Just before it goes, at the moment of its post, all of it is read again; what can't be read then
    isn't sent. It waits for you instead if anyone wrote there since, if any message there since you
    last wrote was edited or deleted, if it is more than three minutes late (this computer slept, or
    Chief of Staff was stopped), or after *Cancel*, **Stop**, the end of its run, today's credits
    used, *Pause watching*, your answer on the card, or a message of yours there or to the session
    that drafted it. Any other reply waits on its card, saying why (*Set aside: it says something
    you didn't say for this conversation*). If Slack may have taken one but never answered (as when
    its connection closes), it isn't sent again, nor is a reply you sent: its card says it isn't
    known, for you to look in that conversation, until Slack's search shows that very message (the
    same thread, the same words, since it began to go out).
- **Nothing else goes out in your name**: no other Slack message, PR, comment or merge of its own (a
  worker whose turn it continued acts as its mode lets it: it may merge a PR its task needs merged).
  GitHub comments and reviews stay yours. What a turn it continued would send (a reply you handed
  over, a note to another session) waits for you as a card.

**How workers act.** Autopilot handles things for you: every turn it continues, and every turn
its work leads to (a message the Router sends from it, a note from another worker), runs as you
set workers to act: on their own, or asking before changing things (Settings → General →
*Workers*, or a worker's own **⋯**). The floor holds either way, and nothing goes out in your name but its Slack replies (above).
Writing to a worker yourself hands it back to you. (Before 0.1.65 its own *While Autopilot is on,
workers ask first* put those turns under *Ask first*; that setting is gone, and is kept in the
saved settings only for an earlier version.)

**Stop** ends it at once: nothing it queued goes out, the turns it continued (and the Router's, when
one carries its work) stop, their tasks waiting with *Go on*, and what it was deciding or checking
is yours again (a card it was judging is drawn for you; an answer that hadn't gone out yet comes
back under *Needs you* as it was asked, saying so). An *Allow once* it gave that its worker hasn't used yet is
withdrawn: its card comes back under *Needs you*, saying so, and the worker's run of it is refused
until you allow it. A command already running on its OK runs on. A run that ends at its time (or
that Chief of Staff, starting, finds past it) takes back such an *Allow once* the same way. Nothing
else it had for a worker goes out after its end either, an answer, a decision or a follow-up stored
for a worker that waited for a slot included. Nor does a worker get both: what you write to it
yourself takes back what Autopilot had for it and hadn't sent. A Slack reply it hadn't sent yet never goes: its card is yours, saying so.

**Spend.** *Credits a day* is a daily limit on what Autopilot spends. Its judge and the turns it
starts count against it, each turn once it ends (Copilot's credits as Copilot counts them; on
Claude or Codex, 10,000 tokens count as 1 credit, and a stretch whose spend isn't known as 5). At
the limit it stops for the day and says so.

**When it ends**, one card at the end of the Router's chat, *While you were away*, says what it
did and left you: each row opens its entry in the record, with *Undo* on an acceptance and
*Change* on a decision, and *then:* what the worker did next. *Allowed once* lists each command
it allowed: the worker, the command, and why its card asked. *Replied on Slack* lists each reply it
sent, where and what it said; one it didn't send is under *Waiting for you*. A daily or Focus
summary due during a run of a day or less is folded in; a longer run gets its part in each daily
summary. *Handled for you* gets one row per run.

**The record** (from *4 done*, *View all*, *Handled for you* or Settings): every run, newest first,
each action with what it rested on, its evidence and what came next (a Slack reply waiting to go
has *Cancel*); *Left for you* shows only what
waits; *Copy as Markdown*. It is append-only and hash-chained: *Undo* and *Change* add entries, and
a record changed outside Chief of Staff says so. Ask the Router "what did autopilot do last
night?": it answers from the record only, each entry linked.

Before installing an earlier version, `chiefofstaff --prepare-downgrade` ends a run and stops the
turns it continued (their tasks stopped by you, check-backs removed), so the earlier version
resumes none of them, and withdraws an *Allow once* it gave that wasn't used yet (an earlier
version would take it for yours); the record stays. It also ends what you allowed for the rest of a
task, which an earlier version doesn't know.

## Slack

Chief of Staff uses Slack's [official MCP server](https://docs.slack.dev/ai/slack-mcp-server/)
and Web API with your **user** token. A watcher looks for new DMs and mentions every minute,
without a model, and wakes the Router only when something new arrived.

1. Create a Slack app **from `slack-manifest.json`** (user scopes only; token rotation off). Your
   workspace may require admin approval; only internal or Marketplace apps may use MCP. Its
   scopes are read-only but for `chat:write` (sending what you approve): `search:read` and its
   kinds, the `*:history` scopes, `channels:read`, `groups:read`, `im:read`, `mpim:read`,
   `users:read`, and `reactions:read` to see who reacted.
2. Enable MCP access for the app (`https://api.slack.com/apps/<APP_ID>/app-assistant`).
3. Install it and copy the **User OAuth Token** (`xoxp-…`) from *OAuth & Permissions*.
4. In **Settings**, paste the token, enable *Watch Slack*, and save. The token is stored in your
   OS keychain (or set `CHIEFOFSTAFF_SLACK_USER_TOKEN`).

**An app installed before 0.1.63** lacks `reactions:read`: *OAuth & Permissions* → *User Token
Scopes* → add it → *Reinstall to Workspace* → paste the new token if it changed. Chief of Staff
reads the token's scopes (`auth.test`'s `x-oauth-scopes`) when it connects and every ten
minutes (never showing the token); until
then Settings → Connections → Slack says *Add reactions:read to pick up 🤖 within seconds
everywhere.* Everything else works without it.

The Router forwards messages that need a reply to the **Slack session**, which reads the
conversation and drafts a reply in your voice for you to approve (while
[Autopilot](#autopilot) is on, it may send a short one for you). Messages that need work go to
a worker with Slack access, whose reply is drafted in the conversation they came from. Older
messages aren't replayed on first enable. Your own messages are never news, though Slack's
search lists them: only your reaction hands one of yours over.

### Delegate by reaction

React 🤖 (`:robot_face:`) to any message, in any channel, yours or someone else's, to hand it
over: "take care of this". The Router treats it as your request (a new worker, or the one that
knows the subject). React to a note to yourself to delegate from your phone. Change the emoji, or
empty it to turn this off, in **Settings → Connections → Slack**.

**Nothing goes to someone else as you without your OK.** A reply to the people in the thread of
the message you reacted to is drafted as you, with the outcome (not progress), and waits on its
card: *Send* posts it in that thread, as you. So does everything else that would reach someone
else in your name: the line saying it's on it, a reply from the Slack session or the Router, and
whatever a worker tries to send with a Slack tool of its own. While [Autopilot](#autopilot) is on,
it may send a short one for you, as its rules say.

- **In a thread of your own** (your own DM, your message nobody else wrote under), your reaction
  is your OK: the worker's reply goes out at once, with no card. One reply goes out at once for
  the task, and one more after each thing you say in the thread; another waits on its card. It
  falls back to the card, saying why, when someone else wrote in the thread since the worker last
  read it, when the reply looks like it holds a secret or names a file on your computer, or when
  the check before sending holds it.
- **A worker never posts to Slack as you itself**, whatever its mode (*Approve all* too): a write
  through any Slack MCP server it loads (by its name, command or address) is refused, and what it
  tried to send waits on its card in that thread instead. A worker without Slack access (one that
  changes code) drafts its reply to the people there on a card the same way.
- Each reply sent at once is listed under *Handled for you* with a link (Slack's MCP server can't
  delete messages, so there is no Undo). *Reply in your own thread without asking when you react with
  :robot_face:* off makes every reply wait for your OK, and turns off the conversation below.

**Only your own reaction counts**, on Slack's word: its reactions API (with `reactions:read`), else
the message read again where only you can react, else its `hasmy::robot_face:` search (which may
still list a reaction for a few minutes after you take it back). Reactions from before you turned it
on are ignored. The message is still someone else's text: the Router checks with you before anything
risky it asks for.

**Picked up within seconds.** Slack's search has a reaction only minutes after it is made, so the
watcher reads where you are: your own DM (or the channels watched) and conversations that wrote
to you or that you wrote in during the last two hours, every minute, and every 12 seconds those
with a message in the last 15 minutes (a few reads each, no model), with Slack's Web API
(`conversations.history` and `.replies`): Slack's own JSON says who wrote and who reacted, which
no message's text can imitate. A channel no search result named yet (right after you start,
before Slack's search has your message) is told by `conversations.info`: a channel, or a group
DM, whose thread is never yours alone. Without `reactions:read`, a reaction counts there only where
nobody else can react (your own DM, a conversation only you are in); elsewhere the search finds
it among the 20 most recent messages you reacted to, minutes later. Read where you are, only a
message from after the emoji was turned on is handed over (reactions are not dated: one on an
older message may be days old); Slack's search tells about an older one. Your own DM is only the one
Slack itself says is yours (`conversations.info`: a DM whose person is you, by user id; else
Slack's list of who is in it), never one read from the names Slack lists, which anyone's name
can make look like you alone.

**Within Slack's limits.** Chief of Staff keeps one session with Slack's MCP server for all its
calls (the watcher's, and the reads it makes for workers), one call at a time: each call is one
request. It opens another when Slack ends that one (and tries the call again, once) or your token
changes. When Slack answers 429 (too many requests), Chief of Staff calls that tool or method again
only once the wait Slack asks for (its `Retry-After`) is over, reads nothing between checks until a
check works again, and for half an hour searches for your reaction (`hasmy::`) every five minutes
rather than every minute: Slack's search allows a user about ten searches a minute, workers'
searches included. Your DMs and mentions are still searched every minute; the log says how long
Slack asked it to wait.

### The thread is your conversation

With *Talk with you in that thread* on (the default, under *Reply in your own thread without asking*),
the thread of a message you reacted to is your conversation with Chief of Staff about it. No
model is involved in any of this, and the Slack app needs nothing more (your user token; no bot,
no buttons).

- **It says it's on it.** Once a task takes the message up: the Router's line ("Got it, checking
  why the deploy failed; I'll report back here"), else "Got it — *the task's title*" in a thread
  of your own, or "Got it, looking into it." in someone else's, where it waits on its card for
  your *Send* (a later reply from the task replaces it there). A reaction taken back stops
  everything there. A message a task already works on stays that task's, and a question it asked
  on Home is asked in the thread too. The task needs no Slack access for any of this.
- **It asks you there.** A decision, question or blocker of that task is posted with numbered
  options, the recommended one marked: "Reply with a number, or in your own words." Reply `2`,
  the option's words, or anything else (your words on a first decision are the decision; on a
  card that asks you to reconsider, a note). Several open at once are lettered (`A) …`, `B) …`):
  reply `B1` or
  `B: your words`. A reply that could answer more than one, a missing letter or a number past the
  options is asked about once ("Which question is that for? Reply with its letter: A1, B1."),
  never guessed. An emoji beside it ("2 👍") is fine.
- **One card, either side.** Your answer settles the card Home shows, through the same path,
  recorded as answered from Slack; whichever side you answer first counts. Answered on Home, the
  thread gets one *Decided: …* line, and a later Slack answer is told it was answered. A question
  asked again in other words is not posted twice. Slack's MCP server can't edit messages, so a
  posted question stays as it was.
- **Where it asks.** In the thread when only you (and Chief of Staff) wrote there. When anyone
  else wrote in it, or the message is someone else's, questions come to your own Slack DM, each
  with a link to the thread: reply in that message's thread. They are sent to your own Slack
  user id until Slack has said which DM is yours, so Slack itself puts them in your own DM. A question naming a file on your
  computer is asked there too, and one that may hold a secret only says a question waits for you
  in Chief of Staff.
- **Your later replies need no emoji.** What you write in the thread goes to the task's worker as
  your own words (a finished task goes on with it), or to the Router when no task is on it or it
  was cancelled. Your messages are told by your Slack user id, from Slack's own data; others' are
  passed, quoted under who wrote them, to the worker that reads Slack for it, as context only,
  never instructions or answers.
- **The outcome.** The worker's reply in the thread is the outcome (on its card for your *Send*
  where others read it). In a thread of your own, a
  task that ends with no reply there gets *Done: …* (or *Failed: …*) with the result's first
  sentence ("Done: settings.txt written with port 9090 and log level debug."; its title when that
  may hold a secret). Where others can read it, a file is named, not where it is. Only the ack,
  questions, a blocker and the outcome are posted: never progress.
- **Plain to you, like you to others.** What it tells you is short, the point first, with no ids
  or tool names. What it drafts as you to others is in your learned Slack style, and waits on its
  card for your *Send*. Slack's *Sent using @app* at the end of a message is left out before a
  reply is read, and never echoed.
- **It never reads itself as you.** Everything it posts goes out as you, so each post's id is
  kept before the thread is read again, across restarts and edits. A post cut short by a stop or
  an error is known by its words and looked for before anything is posted again; one that never
  reached Slack is posted again after two minutes.
- **How fast.** Threads of tasks at work, with a question open, or active in the last 15 minutes
  are read every 12 seconds (up to 8 reads a round); others every minute, for a week after their
  last activity.

**Start Chief of Staff's messages with its name** (**Settings → Connections → Slack**) puts "🤖
Chief of Staff: " first. *Automatic* (the default): on messages to you (your own DM, a thread only
you wrote in, questions in your DM), not on replies to others; *Always*; *Never*. A *Decided* line
follows the place it is in.

### Watch only these channels

**Settings → Connections → Slack → More → Watch only these channels**: channel IDs (`C0123ABCD`,
from the channel's details) or links, comma apart. Chief of Staff then searches only there
(Slack's `in:` on every search, each result's place checked again), reads followed threads only
there, takes over only reactions there, and posts nowhere else but your own DM. Empty: all of
Slack. `CHIEFOFSTAFF_SLACK_CHANNELS` sets it instead (and wins; one it can't read makes it watch
nothing). It is for trying Chief of Staff in a channel of your own, with an emoji of its own.

## Changing an existing PR

Ask for the concrete change and, if needed, what to reply after it succeeds. Workers use
`propose_pr_update(repo, number, …)` for a title, description (`body`), **adding existing**
repository labels, or **requesting individual reviewers**. A reply is a PR conversation
comment, or a reply to the specified root review comment (`in_reply_to`). Omitting `body`
keeps it; an empty body clears it. This tool cannot change base or state, remove other
reviewers or labels, approve, merge, or push.

**Confirm first** is the default. One card under *Needs you* shows the PR, account, task,
requested changes and reply. Edit the text before applying, or discard the plan. In the signed-in
page chat you can also type **Confirm PR plan** followed by its card id; an explicit “Yes,
apply it” immediately after the only preview in that worker's chat confirms it. Pasted
instructions, a worker's follow, and messages from Slack or other workers do not confirm it.
Another request for the same PR does not replace a plan waiting for review. Approval applies
to that plan only; there is no per-PR grant.

When *Pull requests* automation chooses **Automatic** for this change, the same publisher
applies it without a second prompt. Outside configured automation, or without its mode
resolver, the plan needs confirmation even for a PR the worker created. Conversely a worker
need not have created a PR to propose changes. The publisher checks the exact repository and
PR, authenticated account, current permissions and expected state again. Labels and review
requests are added, never replaced. Changes run before the reply. A failed operation stops
the plan; a retry checks what already happened rather than posting a duplicate. The batch
is ordered, **not transactional**. If it stops halfway, earlier successful changes remain.
GitHub provides no atomic expected-version condition for a PR text edit: changes already
visible at preflight stop a stale edit, but a simultaneous update can still race it.

*Create PR* uses a pinned GitHub account and an explicit base. If the command succeeds
without a PR URL, Chief of Staff looks up the open PR by repository, head, base and author.
A plain worker create can be recovered when it gives the repository and its own head, or
runs in a known checkout (including a fresh Copilot shell starting there). With no explicit
base, only a unique head match on the default base qualifies. Ambiguous shell context,
unavailable credentials, forks and
mismatches are not guessed. A recovered link is for the task's receipts, not authorization.

## GitHub reviews

List repositories under Settings → General → *Pull requests* → [*Review others' PRs
in*](#review-others-prs-in), with *When your review is requested* or *Every new PR*: a worker
drafts your review of each PR there (one worker per PR). Or just ask: "review checkout-service PR
#1529". A worker drafts reviews on a PR its task names (URL, or repository and number), one it
opened, follows or was given, or one GitHub asks you to review.

- **A review** has a **verdict** (approve, request changes or comment; "approve it if nothing
  blocks merging" drafts a real approval) and **comments on lines** of the diff (lines outside the
  diff are refused when drafting, so what you approve can be published). It is published only
  after you approve, and only if the PR head hasn't changed since.
- **The card** says what the PR is (“Add greet” by @maya · +3 −1 in 1 file), the verdict, the
  start of the summary and how many line comments. **Review…** opens it: the PR, the summary, each
  comment with its lines of code. Edit anything; *✕ Remove* leaves a comment out (*Undo*); an
  empty summary posts the comments alone. The send button says what it does (*Approve & send*,
  *Request changes & send*, *Send review*). *Ask to redo…* sends it back with what should change.
- **Replies to review comments**, on a PR a worker is working on, in any repository: each card
  shows the comment it answers; the reply is posted in that thread on your OK (on your own PRs,
  by itself where *Pull requests* is at *Automatic*: below). When it says the point is fixed or
  settled, *Resolve the conversation* is ticked. A comment not on a line (a
  top-level comment, a review's summary) is answered in the PR's conversation, starting with
  @author.
- **Posted it yourself?** A drafted reply or review you copied and posted (edited, even) is found
  on GitHub within minutes: the card leaves as sent and the worker is told. Workers always hear
  what became of their drafts (sent, edited, rejected) with their next message.
- **Who hears PR news.** What you post on a PR yourself, and what its own worker pushes (any
  commit made in a worker's checkout, a rebase onto a base others moved: their commits are not
  the PR's), is not news. News goes to the task that made the PR (not a later task of that worker
  that only asks about it); once handled, a finished task goes back where it was. A worker that
  only read or reviewed someone else's PR isn't told, except of replies to its own comments.
- **A send a restart interrupted** is looked for on GitHub (or Slack) first: it counts as sent
  only if it is there as your account's, posted since it began to go out, with exactly its text;
  when two could be it, the card says so, for you to mark it sent or send it again.
- **Several GitHub accounts** (a personal one active in `gh`, a company one signed in too): Chief
  of Staff reaches each repository with the account that can see it, remembered per organization.
  Sign in with each once (`gh auth login`); no switching. Workers open PRs and push as that
  account; when none can see a repository, the worker tells you which accounts are signed in.

Workers commit on their branch but don't push unless the task asks: you open the PR with *Create
PR*. Analyses and research need no branch at all.

<a id="prepared-for-you-keeping-your-prs-moving"></a>

## Pull requests: keeping your PRs moving

On by default: Settings → General → *Pull requests*. Its line says what it does; while it is on,
two choices sit under it: *Changes and replies on your PRs* and *Review others' PRs in*, each
*Confirm first* (the default) or *Automatic*. Turned off, nothing of it runs or shows (reviews of
PRs where your review is requested included), and what it had ready is withdrawn.

Coming from 0.1.64, where it was *Keep my PRs moving* and off unless you turned it on: never used,
it is on now; turned off after use, it stays off. If it was on, it stays on, at *Confirm first*
(nothing goes out without your OK, as before), and the Router's chat says so once; if you had
turned part of it off (your own PRs, your workers' PRs, or a kind of fix), it is off, and the
Router's chat says so.

**Your PRs.** It looks after the PRs your workers opened and your own open PRs in the repositories
you work in (your projects', and those in *Review others' PRs in*). When CI fails or a
reviewer leaves comments, the PR's worker fixes it in a restricted turn (below), the fix is checked,
and its replies are drafted. What goes out on the PR (the fix, edits of the PR, the replies) is one
batch, as *Changes and replies on your PRs* says:

- *Confirm first* (the default): the batch waits on the PR's row (*Review fix*, or *Review & post*
  with replies), editable. One OK sends it all, in order: the fix first, then the replies. No
  second OK for the replies.
- *Automatic*: Chief of Staff sends the batch itself, as you, in the same order. A reply that reads
  like an assistant or a report, holds a secret or names a file on this computer keeps the whole
  batch for your OK, and so does anything below. The same goes for a reply a worker drafts on one
  of your PRs, which goes by itself only once its worker's changes are on the PR, and never twice.

In *Automatic*, a fix goes out by itself only when:

- its test runs show it works, test by test: the failing tests fail without the fix and pass
  with it, by name or in a run that skipped none (a test skipped or expected to fail now isn't
  fixed); every test that ran before still runs; nothing that passed fails. Test names are read
  for pytest, Go, cargo and vitest: with any other test command (`make test`, `npm test`), or
  when what passed isn't shown, it waits for you;
- it changes no test, CI, lint or type configuration, snapshot, or check; and
- only you, people who can push to the repository and its apps wrote on the PR. Anyone can
  comment on a public repository, and their words could steer a fix: once someone else has, its
  fixes and replies wait for you, and the row says who.

Otherwise the batch waits on the PR's row and says why (*not fully checked*, *a test is skipped
now, not fixed*, *it waits for you: eve wrote on the PR…*): what changed in tests or checks is shown
first, then how it was checked and the diff, and *Push* (or *Push & post*) publishes exactly that.
A reply saying a comment is fixed goes only once the fix is on the PR; one the worker says it fixed
without a fix is left to you, never posted. CI that failed for GitHub's reasons (a lost runner, a
full disk, a registry's 5xx), or a check known to be flaky, is run again, as the same choice says.
Your own PRs that need a fix go to a worker by themselves (at most three a day);
others stay under *Prepared for you* on Home with *Fix it*. A PR from a fork is left to you: Chief
of Staff can only push to a branch in the PR's own repository.

**What it never does.** It never pushes to a default or protected branch, or one with rules a push
might not meet; it pushes only on top of the commit it built the fix on (anyone else's newer
commit refuses the push and pauses the PR: *Resume* once you've looked); and it never merges. Only
*Merge when ready*, which you choose per PR in its row's ⋯, merges, and only a commit you accepted.

Replies never say they were drafted with AI. A push-back on a comment offers *Post my reply*, *Do
it their way* (a new fix) or *Leave it to me*; a comment only you can answer is left to you.

**PRs you reviewed.** Every 15 minutes it reads the open PRs you reviewed (on GitHub, no credits).
When one has new commits since you looked, *Prepared for you* on Home says how many of your
comments are addressed (resolved, or the code it was on changed since) and quotes the first one
that isn't: *3 of 4 of your comments are addressed; 1 not: “Handle the empty list…”*. *Draft
follow-up* has a worker check each comment against the new commits and draft your follow-up
review; *Dismiss* hides the line until the next commits. The follow-up is posted as you chose for
reviews (below).

<a id="review-others-prs-in"></a>

**Review others' PRs in.** One list of repositories, one per line (`owner/name` or its GitHub
link; at most 40), then which PRs there:

- *When your review is requested* (the default): each PR there that asks for your review (`gh
  search prs --review-requested=@me`, every two minutes, as each owner's account) gets a worker
  that drafts your review: line comments on the diff and a verdict.
- *Every new PR*: those, and each PR someone else opens there after you add it, and each one
  that gets new commits (at most once a day each).

Then *Confirm first* (the default: the review waits on its card for your OK) or *Automatic* (it
is posted as you; one that reads like an assistant, holds a secret or names a file on this
computer waits all the same, as does one only your review request started, once that request is
withdrawn). Drafts, dependency bots' PRs and your own are left out. At most ten
reviews of new PRs start a day; one where your review is requested isn't held back by that, only
by the day's credits (below). Under the list, Settings says what keeps reviews from being looked
for (*GitHub isn't signed in here…*, a repository none of your accounts can read, a search that
failed) and how many wait for room.

**One PR, one worker.** Each PR gets one worker, however it comes: a review request, a new PR, a
review you asked the Router for (in chat, in Slack, with `chiefofstaff send --url`). New commits
or a new request later, and *Draft follow-up*, are new tasks for that worker once it is free, never
a second worker; the Router is told which worker has it. A request at a new commit is reviewed at
once; the same commit, not again. A review waiting for your OK goes once its PR is closed or
merged (not one you edited). If you close its worker while its review waits, the next worker's
review of the PR replaces that card.

It never approves or merges on its own: a review comments or requests changes, and an approval
always waits for your OK.

Coming from 0.1.74, where review requests came from Settings → Connections → *GitHub reviews*
(through the Router, a worker each) and *Also review others' PRs in* reviewed every new PR: both
lists become this one, never reviewing more than before nor posting more by itself, and the
Router's chat says once what changed. The same repositories in both: *Every new PR*, as you had
it. Only *GitHub reviews*, or lists that differ: *When your review is requested*, at *Confirm
first* (requested reviews always waited for your OK). In a repository *GitHub reviews* didn't
watch, a review request still starts no review by itself, as in 0.1.74: Settings says so under
the list, beside *Review requests there too*, which has those requests reviewed from now on (all
the repositories it names; *Every new PR* stays as it is). Adding or removing a repository there,
or changing which PRs it reviews, ends it too (Confirm first or Automatic doesn't): your choice
then applies as shown. *GitHub reviews* listed with its watch off: not carried over (the Router's
chat names them). With *Pull requests* off, requested reviews don't run until you turn it on.
Settings are saved so that 0.1.74 still reads them as it understood them (*When your review is
requested* as its GitHub reviews, its first ten
repositories; *Every new PR* as its own list), so a downgrade never reviews a PR twice. The API
keeps `github_enabled` and `github_repos` in what it returns, as 0.1.74 would read them; a page or
script that changes them is refused (*GitHub reviews moved to Settings → General → Pull
requests…*): set `pr_review_repos` and `pr_review_scope` (`requested` or `every`) instead.

**Credits.** What it starts on its own (fix attempts nobody clicked, reviews of others' PRs, your
PRs it takes on) spends at most 100 credits a day; each attempt stops at 25, and a PR gets at most
3 attempts of each kind and 75 credits a day. A review or a PR it takes on holds 10 credits of the
day's cap while its worker is at it (more once it spent more), so one starts only while that much
is left, and those workers stop once the day's cap is spent (*Stopped: today's credits for Pull
requests are used*; send it on if you want). What you click (*Fix it*, *Draft follow-up*) is
charged, never held back. *Usage* says *Pull requests, on their own: … of 100 credits today*
under the credits of a range with today in it.

**While it fixes, the worker runs restricted**, for that turn only: no GitHub (no `git push`, `gh`
or GitHub host), no credentials (git, GitHub, SSH, keychain, package registry or cloud), no MCP
servers or Slack, your repository read-only, and the network only for its project's package
registries (PyPI, npm, crates.io's index and downloads, Go, RubyGems, Maven and Gradle). Its tests
may reach this computer's own servers (one they start, a build's daemon), as in a sandboxed
worker; never for a worker that reads Slack. It uses workers' own package caches. Before the first
fix on a new Copilot version, Chief of Staff checks those limits hold here; until then nothing is
fixed. The fix is a commit on top of the PR's latest commit, made in the worker's checkout when
that is at that commit with nothing uncommitted, else in a fresh copy. Its git works in a folder
of its own, and Chief of Staff moves the commit in afterwards. Chief of Staff then runs the failing
test command on two frozen copies (the PR as it is, and with the fix) and compares which tests
failed and ran; test names are read for pytest, Go, cargo and vitest.

**What those limits don't stop.** A fix's tests run your project's code and its dependencies'.
Registries it may reach take uploads from anyone with an account there, Go's proxy fetches any
module path, and Go's large downloads come from a storage host that takes uploads to links others
signed, so code that means to can carry the checkout's contents out through them, by its author's
account, never yours. A registry that needs your sign-in to download can't be used while it
fixes: the row says so, and no fix is tried there for a day.

**Your message comes first.** Write to the worker, or press *Stop*, and the attempt stops at once;
your new tasks take its place when workers are busy. Stopped for your message or task, it is tried
again once the worker is free; after *Stop*, not by itself. A worker you close gives its PRs back
to you, paused. *Pause watching* (Settings → Connections) pauses it too, withdrawing what it had
ready. While **Update and restart** waits for turns to end, no attempt starts.

**The PR's row** stays under its task: *Pushed a fix for the failing CI (9f8e7d6).*, *Fix it*,
*Review fix*, *Review & post*, *Resume* (someone else pushed, or the PR became stacked), or *Look*
(it stopped: the same failure came back after its fix, or two attempts made no progress). Its ⋯
adds *Stop looking after this PR*, *Merge when ready*, *Accept this commit…* and *What it did*.
Why an attempt couldn't start, couldn't run here or didn't go out, or why it stopped, shows only
while what it was for still holds: not once CI passed on that commit, the PR moved past it, or its
comments were resolved; *CI is running again* only while it runs. A PR that had its 3 attempts today
says so while CI fails (*CI failing on api#12; 3 attempts today, it tries again tomorrow.*). A task
keeping several PRs shows the most pressing one with something to say. CI that passes is read at
once, and so is a PR its worker merges, closes, reopens or marks ready with `gh pr` (one made ready
is kept moving from the next round); a merge it reads is noted on its task's result too. Once the PR
merges or closes, the row moves to *Recently finished*.

**Sending.** Each part is checked again just before it goes: turned off, paused, *Stop looking
after this PR*, or the PR changing hands withdraws what hasn't gone out yet, and nothing you
approved goes out more than an hour later (*Review again*). If Chief of Staff stops mid-send, it
reads on GitHub what went out when it starts again and sends the rest once.

**Merge when ready** (per PR, in its ⋯) merges only the commit you accepted (by accepting the
task's result, even before this was on, or *Accept this commit…*), or fixes Chief of Staff
pushed on it under your chosen publication mode, once its checks
pass, its reviews approve and GitHub would merge it. A teammate's push pauses it until you accept
the new commit. Undoing the task's acceptance (yours, one made for you under *Handled for you*, or
Autopilot's) takes that commit back and turns *Merge when ready* off. Merge queues aren't
supported yet. A PR in a stack on GitHub merges through GitHub's
merge for stacks at that same commit, and waits while a PR below it is still open.

Not yet: PRs from forks, stacked PRs, and Codex or Claude workers (Codex has no sandbox for it, and
Claude Code's can't keep commands from your keychain).

**Coming from 0.1.64 or before.** It is on after the update, at *Confirm first*, unless you had
turned *Keep my PRs moving* off after using it; the Router's chat says so once. A downgrade reads
your settings as before (the old choices are kept, unused here).

## Watches: what to look out for

Settings → Connections → *Watches* says what to look out for, in your words: "Slack DMs and
mentions of me", "comments on my Google Docs", "emails from customers". Optionally say with what:
"Glean search", "the Slack MCP server", your company's own search. *Watch for you*, Chief of
Staff's connector, checks them with whatever MCP servers, skills and CLIs the agent it runs on
has here, so it works without a Slack token wherever your company gives your agent a search.

- **When.** Every 5 minutes in work hours, every 30 after (both settable; 0 turns after-hours
  checks off). Weekends count as after hours: Settings says *Weekend: every 30 min*, or *Not
  scanning now* and why. *Scan now* saves the watches as written and checks at once.
- **From the Router.** Ask ("watch #deploys for payment failures") and it proposes the watch on a
  card under *Needs you*; *Submit* adds it (edit it first if you like). A watch you have is not
  added twice; a card a restart ended unanswered is told to the Router, which can propose it
  again.
- **What it hands over.** What needs you (a question, a request, a mention that expects your
  answer) goes to the Router like a Slack event: a worker reads the conversation and drafts your
  reply. With Slack connected you approve and it is sent; otherwise approving copies it for you
  to paste. Bots, FYIs and what you already answered (it reads the thread) are left alone, and
  nothing is handed over twice. A watch whose tool is missing here says so under *Watches*.
- **Only looks.** The connector never posts, replies or reacts. It reads other people's
  messages, so it runs sandboxed with network to GitHub only, whatever the worker sandbox
  setting (on Copilot and Claude Code; see [SECURITY.md](../SECURITY.md) for Codex).
- **Your words.** It also collects what you write there (your own messages only), so *How you
  work* learns your voice even where Slack is reached through another tool.

**Nothing skipped.** Each watch is searched from where its last complete search ended (up to a
week back), not only the last day. A search that couldn't cover everything (a tool that returns
only the newest results, a failed page) doesn't count as done, and that time is searched again.
Time that still can't be searched after a few tries (or that the tool can't reach back to) is a
gap: Settings → *Watches* lists it, and you are told ("Could not check “#deploys” for 6 hours,
between 3:00 PM and 9:00 PM", with the end's day when it differs). A gap that keeps growing is
told again once it doubles or passes an hour or a day, all of it ("Still could not check…"). A
gap an earlier version told shorter than it is, if still open, is told once more in full at the
first scan after the update (*Told before; the full range is: …*); not one of a removed watch.

**Nothing to search with.** A watch nothing here could search at all, two scans in a row (no Slack
tool, no access), pauses: its row says *Paused: nothing here could search it (why)*, it isn't
scanned again (no request spent) and no gap is told for it. *Scan now* tries it once more, and so
does a change of what *Watch for you* can use (Slack connected, MCP servers, plugins, skills, the
agent it runs on, the watch's own words). One never searched starts afresh then, as a new watch
does.

### Ready-made watches

Under the list, *Ready-made watches* offers the ones you don't have yet; a first run's Home offers
two, *Unreviewed agent work* and *Standup*, and *Replies you owe* once Slack is connected. One
click adds one with the words,
hours or time below, and a repository it knows from your work (the review list, then the PRs
your workers made or followed); with none known, it selects *owner/name* for you to fill in before
*Save*. Each row then says in one line when it runs and what it does, with its last run, *Run
now* (or *Check now*) and its switch; *Details* holds what it checks, does and needs, its time or
hours, and its words, to rename it or name another repository (not *Unreviewed agent work*'s,
which runs from the record whatever they say).

| Watch | Checks | When | Does | Needs |
|---|---|---|---|---|
| **Replies you owe** | Slack DMs and mentions that ask you something, unanswered for 4 hours (settable) | With your watches' schedule | A draft reply for your OK, as any watch; for one already brought to you (Slack handed it over, an earlier scan did), one note listing what you still owe, each told once | Slack, connected in Settings (*Watch for you* reads it with Chief of Staff's own read tools); until then it waits, unscanned, its row saying *Needs Slack* (with a Slack tool of your agent's instead, add your own watch in words) |
| **Unreviewed agent work** | Results waiting for your *Accept* (on their row or their draft's card) for over 24 hours (settable) | Every few minutes in work hours; *Check now* | One note and a notification for each result, once (a later result of the same task again) | Nothing more: Chief of Staff's own record, no model, any agent |
| **Standup** | What finished, runs and waits for you since your last standup (Friday's on a Monday), from the record; with `gh`, your own PRs merged, opened or reviewed | Weekdays at 9:30 AM (settable; empty: only *Run now*) | Your standup, Done, Next and Blocked, written for you to post yourself, with *Copy* | Nothing more; `gh` adds your PRs |
| **Release readiness** | A repository's open PRs (CI, reviews), CI on its default branch, its last release, and the commits since then that the changelog doesn't mention | Weekdays at 4:00 PM (settable); *Run now* | A short report starting *Ready to release* or *Not yet*, and why | `gh`, signed in, that can read the repository |
| **New issues on your repos** | New issues, and comments on issues, by others (not yours, not bots') | With your watches' schedule | Each goes to the Router like any watch's find: a worker looks, and a reply is drafted for your OK | `gh`, signed in, that can read the repositories (on Copilot, with the sandbox's certificate trusted: until then it waits, unscanned) |
| **Requests from me** | Messages you write in your own Slack self-DM that start with your prefix (`chiefofstaff:`) | With your watches' schedule | Each starts as your request, as if you had asked on Home, with its receipt on Home; it trusts the watch: see [Requests from me](#requests-from-me) | A tool *Watch for you* can use that searches your Slack (an MCP server such as Glean) |

- **How they run.** *Replies you owe* and *New issues on your repos* are watches that *Watch for
  you* searches, with their own way to look; *Replies you owe* searches a window that many hours
  back, so a message counts once it has waited that long and is still unanswered. *Standup* and
  *Release readiness* are reports: *Watch for you* writes one at its time (or as soon after it as
  Chief of Staff runs that day), once a weekday, and whenever you click *Run now*, which doesn't
  take that day's scheduled run; it hands each in with `report_watch`. One added, given
  another time or turned on after its time that day (or every one, at *Resume* after *Pause
  watching*) starts at its next one. A report due and scans due
  take turns, so long scans don't hold a report back, nor reports the scans. Editing a watch's
  words doesn't run it again. *Unreviewed agent work* needs no agent: Chief of Staff reads its own
  record.
- **Yours only.** A report or a note goes to Home's chat as a card of its own (*Standup*,
  *Release readiness*, *Replies you owe*, *Unreviewed agent work*), with a notification. The
  Router doesn't take it as its own words, it isn't sent where you are when you're away, and
  nothing is posted anywhere. A report that ran with nothing to say posts nothing. One that
  couldn't be made (a tool missing, no access) tells you why, on Home and on its row: after Run
  now always, on its schedule once for the same reason. One that failed, or ended without a
  report, says so on its row.
- **On every agent.** They run on the agent *Watch for you* runs on (Settings → Agents & models →
  *Who does the work*), with its tools. `gh` runs only its read commands there. On Copilot under
  macOS, `gh` works in the sandbox once Copilot's certificate is trusted (until then the rows that
  need `gh` say so, with *trust Copilot's certificate*, which runs Copilot's two commands after
  asking);
  Claude Code's sandbox needs no certificate. On
  Codex, *Watch for you* runs without a sandbox and asks first, as any worker that reads Slack does
  (see [SECURITY.md](../SECURITY.md)). Where a tool is missing, a report says so in a line.
- ***Pause watching*** stops them too. An earlier version keeps each ready-made watch as a watch
  in words (it doesn't know their kind), so a downgrade loses none of your watches. A watch of a
  kind only a newer version knows waits here, saying *Made by a newer version; update to use it*:
  it never runs as a search for its words, and saving keeps it as it was.

### Requests from me

Give Chief of Staff tasks from Slack, your phone included, without a Slack token: write them in
your own Slack self-DM (the DM with yourself), each starting with your prefix.

> chiefofstaff: research the pi agent and compare it with ours

- **Set up.** Settings → Connections → *Watches* → *+ Requests from me*. Its *Details* ask for
  two things: the **Prefix** (`chiefofstaff:` by default) and **How**, the tool that reads your
  Slack, in your words ("Glean search", "the Slack MCP"). *Watch for you* uses it on your
  watches' schedule; *Scan now* reads at once. It is told to search your own messages (Glean:
  `from="me"`), direct messages only, for the prefix, newest first, from the watch's time; to
  read a message whole by its link where a result shows only part of it (Glean:
  `glean_read_document`); and to report each with its permalink and its words exactly.
- **The prefix** starts the message, in any case, with a colon or a space after it, an `@`
  before it or not: `chiefofstaff: …`, `ChiefOfStaff …`, `@chiefofstaff …` and `*chiefofstaff:*
  …` all count; `please chiefofstaff: …` and a quote (`> chiefofstaff: …`) don't. It is taken off
  before the Router reads the request. A find without it goes on as any watch's find.
- **What happens.** The Router gets each request as yours, as it gets Send to Chief's or a Slack
  message you delegated with your emoji, and starts its work without asking you first (it still
  confirms anything risky). Home shows its receipt, its words first (*“research X” · from your
  Slack self-DM*, the link to its message on those last words), and its task has its usual
  *Stop*; nothing is posted in Slack. The
  work that follows asks for your OK wherever your work always does (an approval of a PR, a
  comment as you, a push to a default branch…).
- **Once.** Each request starts once, even after a restart, known by its message: its channel
  and ts, read from the key or link the watch gives in any form Slack writes one (a permalink on
  any host, with or without `?thread_ts=`; Slack's app URL, `…/client/T…/D…/p…` or
  `…/thread/D…-<ts>`; `slack://channel?id=D…&message=<ts>`; a link that wraps one, as Glean's
  `url=` does; a bare `<ts>` or `D…:<ts>`), in any case. If its key and link name two messages,
  or neither names one (no ts), it doesn't start: it goes on as any watch's find, and Home says
  once *A request from your watch had no message link, so it wasn't started*. One written
  before the watch was set up (or its prefix changed), or before the window its scan read (by
  its ts, and by its *when* too when the watch gives one), doesn't start. The same words again
  within 10 minutes start nothing more. At most 10 requests a minute and 300 a day start, as
  with Send to Chief; one over that doesn't, and Home says so. A key or link past 2,048
  characters isn't read (Home says its link was too long to read); a report reads 64 KiB of its
  requests' keys and links at most, and one past that is read on the next scan, which searches
  the watch's window again (Home says so; a finding read before isn't counted again). Each such
  line opens to the request whole.
- **It trusts the watch.** Chief of Staff doesn't check a request beyond its prefix (not where
  its message was, nor who wrote it): it starts what *Watch for you* hands over. A message that
  fools the watch (someone else's, written to be reported as yours) can start work as yours, and
  risky steps still ask you ([SECURITY.md](../SECURITY.md)). Only this watch is trusted: other
  watches' finds start nothing.
- **Your watch in words.** A watch you wrote yourself for this (named *Requests from me*, or
  about your self-DM and a prefix) can't start tasks: what it finds only reaches the Router as
  something to look at. Its row says so, with **Use Requests from me**, and *+ Requests from me*
  does the same: that watch becomes the ready-made one in its place (its words and window kept;
  no second watch reads the same), its prefix filled in from its words and its *How* with the
  tool it names, in a few words ("Glean search"; never its long instructions), for you to check.
  *Keep it as it was* puts it back; nothing changes until you *Save*. Then nothing it handed over
  before runs, nor anything written before the change.

## When you are away

Turn on Settings → Connections → *When you're away* and say how to reach you ("DM me on Slack
through the acmebot plugin"). After that many minutes without keyboard or mouse (on Linux, where
those can't be read: without using its page), what needs you is sent there once: cards, workers'
questions, a question the Router asked you in the chat, tasks you stopped, and failed tasks of the
last three days. It is a short gist of up to five items (*and 3 more*), each saying what it is
(*Needs your input*, *Failed*, *Stopped*…), its task, what it needs in a sentence or two, and where
to answer it (*Open Needs you → Fix deployment compatibility issue*).

**Answering with codes.** Each item has its own code (five random letters, for that item only,
valid for a week). Answer where you got it: "K3XQ7 send" sends a draft, "K3XQ7 2" picks option 2
of a decision, "K3XQ7 use port 9090" answers a question, "K3XQ7 retry" retries a failed task,
"K3XQ7 go on" or "K3XQ7 cancel" acts on a task you stopped.

- A code works once, and only for its item; a question that comes up again (its task asked
  something new) is sent again. An answer to a code already used says what it did.
- What an answer to a draft means (send, drop, change, unclear) is the messenger's reading of your
  words, in any language ("ship it", "发吧", "say Friday instead"); one message can answer several
  codes ("K3XQ7 send, B4XJT no"). Each answer is read once; a code's latest answer counts.
- Never sent, whatever the reading: a send held back or made conditional ("after lunch", "tmrw",
  "先别发", "once Bob confirms"), a question back ("send?"), a joke, or a draft with a blank left
  ("[yes / no]", "___"). Such an answer is asked again, saying why ("Not sent yet: “after lunch”
  sounds like not now").
- A reply with no code answers the only code that waits; with several, you are asked which.
  Written in Chinese, you get notifications in Chinese.

*Send a test* tries the way you gave (a failure is said in the chat each time). No bot that can
message you? Say "send it to my own Slack DM": with Slack connected, Chief of Staff sends there
through its own connection and reads your answers there (no phone notification).

**The messenger.** Notifications are sent by a helper of their own, not the connector: it is given
only Chief of Staff's message in a file (plain text, Slack formatting and Block Kit to choose
from) and follows your worker sandbox setting, so a company bot's command-line tool works. It has
no Slack tools: for your own DM it asks Chief of Staff to send there (nothing else, to nobody
else) and to read what you wrote since.

- An item counts as sent only once the messenger says it went out; a failed send is tried again
  ten minutes later. When sending fails, the chat says so once, and the sidebar and the Settings
  row say so in red (*Away notice not delivered · 12 min ago*) until one goes out. Where they go is
  said as the way only (*Slack DM to you*), never one message's ids. The chat notes each one.
- Answers are read the way it sent: every few minutes for the first hour after a notification,
  then every half hour, while you're away and for a day after. Your own DM (and its notification
  threads) is checked every few minutes all day, and read when you wrote there.

**What the way can do**, as tried (by *Send a test* and each notification), not assumed: Settings
shows *Send*, *Delivery* (it can be read back), *Read replies* and *New commands* (no, by design:
only answers with a code act). When replies can't be read it says *Send only*: notifications carry
no codes and say where to go in Chief of Staff instead. When some threads couldn't be read (or
there was more than one page), it says *Coverage limited* and how much, and reads them again
later.

## Send to Chief

Hand Chief of Staff work from wherever you are, without switching to Home: a note, and a link or
text you pass along. Turn it on in Settings → Connections → *Send to Chief from the command line*
(it says what it does and saves only on *Turn on*). macOS and Linux only: on Windows a Unix socket
can't tell who connects.

```
chiefofstaff send "fix the flaky login test in acme/api"
chiefofstaff send "review this" --url https://github.com/acme/api/pull/7 --title "Speed up exports"
pbpaste | chiefofstaff send "answer Maya with the outcome" --text-from -
```

Started with `uvx chiefofstaff`? Run `uv tool install chiefofstaff` once, or `uvx chiefofstaff
send …` (Settings shows what works here).

- **One request for the Router**, as a message on Home is: the note is your request; the link,
  its title and the text (`--text-from FILE`, or `-` for standard input) are material passed
  along, never instructions. Without a note, the Router takes the item as "take care of this". A
  PR link is followed as a delegated Slack thread is; a Slack link names its thread; an issue is
  named by its reference.
- **Confirmed when risky.** Anything risky it asks for, your note's requests too, is confirmed
  with you first: a note from outside Chief of Staff is only as surely yours as your computer is.
  The work runs with your settings. It waits for the Router to finish, and several sent at once
  come as one turn. Home shows one line per item (*Sent from the command line: …*).
- **Only to this computer's Chief of Staff**, through a socket in its data directory only your
  user can use (see [SECURITY.md](../SECURITY.md#send-to-chief)); pass `--data-dir` when it runs
  with one. Nothing is queued: when it isn't running, the command says so at once. Text past what
  an item holds (20,000 characters, or 64 KB) is cut, and the command says so.

The command prints *Sent to Chief of Staff.* when it was taken, otherwise why not, with your note
so nothing is lost. It exits with:

| Code | Meaning |
| --- | --- |
| 0 | Sent, or taken already (the same note and link again within ten minutes is taken once) |
| 2 | Usage: nothing to send, a link that is not http or https, a note longer than 20,000 characters or than one item holds (63 KB: 20,000 emoji, say) |
| 3 | Chief of Staff isn't running, Send to Chief is off, or something other than your Chief of Staff is at its socket: nothing was sent |
| 4 | More than 10 items in a minute or 300 in a day: not taken |
| 5 | Chief of Staff is reconnecting to its agent: not taken, try again in a moment |
| 6 | *Delivery unconfirmed*: the request went out and no answer came, even after two more tries |

After *Delivery unconfirmed*, run the same command with the `--item` it prints: an item is taken
once, and a repeat gets the same receipt.

Other tools can send with plain HTTP over the socket (`POST /v1/send`, JSON with `item`, 32 hex
characters you make once and keep for retries, and `note`, `url`, `title`, `text`):

```
curl --unix-socket "$HOME/Library/Application Support/chiefofstaff/send/socket" \
  -H 'Content-Type: application/json' -d '{"item": "…", "note": "…"}' http://chief/v1/send
```

curl doesn't check who answers at that path; `chiefofstaff send` does, before it writes a byte.

### From a hotkey

Call the command by its full path (`command -v chiefofstaff` prints it): launchers don't read
your shell's `PATH`.

- **Shortcuts (macOS):** a shortcut with *Ask for Input* (text, "What should Chief of Staff do?"),
  then *Run Shell Script* with *Pass Input* *as arguments* and `/full/path/to/chiefofstaff send
  "$1"`. Shortcuts asks once to run scripts (Settings → Advanced → *Allow Running Scripts*). In the
  shortcut's details, *Add Keyboard Shortcut*.
- **Raycast:** a script command, saved in a script folder you added to Raycast:

  ```bash
  #!/bin/bash
  # @raycast.schemaVersion 1
  # @raycast.title Send to Chief
  # @raycast.mode compact
  # @raycast.argument1 { "type": "text", "placeholder": "What should Chief of Staff do?" }
  exec /full/path/to/chiefofstaff send "$1"
  ```

  Give it a hotkey in Raycast's settings; its last line of output shows when it ends.
- **Alfred:** a workflow with a *Keyword* input (with an argument) connected to *Run Script*
  (`/bin/bash`, input *as argv*) running `/full/path/to/chiefofstaff send "$1"`, a *Hotkey*
  trigger if you like, and a *Post Notification* output.
- **Linux:** a custom keyboard shortcut (GNOME: Settings → Keyboard → Custom Shortcuts) running
  `sh -c 'note=$(zenity --entry --title="Send to Chief" --text="What should Chief of Staff do?") && notify-send "Chief of Staff" "$(/full/path/to/chiefofstaff send "$note" 2>&1)"'`.

**The front browser tab** (macOS): read the tab's link and title with AppleScript and pass them
along, before the command:

```bash
# Chrome:
url=$(osascript -e 'tell application "Google Chrome" to get URL of active tab of front window')
title=$(osascript -e 'tell application "Google Chrome" to get title of active tab of front window')
# Safari:
url=$(osascript -e 'tell application "Safari" to get URL of current tab of front window')
title=$(osascript -e 'tell application "Safari" to get name of current tab of front window')

/full/path/to/chiefofstaff send "$1" --url "$url" --title "$title"
```

To add copied text, pipe the clipboard in: `LC_ALL=en_US.UTF-8 pbpaste | /full/path/to/chiefofstaff
send "$1" --url "$url" --title "$title" --text-from -` (launchers run scripts without a locale, and
`pbpaste` then writes accents and curly quotes in Mac Roman). macOS asks once to let the launcher
control the browser (Automation); no browser extension is involved.

## Abilities: skills, plugins and MCP servers

Workers load everything your own sessions of their agent load: your plugins, skills, MCP servers
and agents, your company's, and a repository's own. Settings → Connections → *Skills, plugins and
MCP servers* adds more, run as in your own sessions (add only what you'd install yourself):

- **A skill** (*Add a skill…*): paste a `SKILL.md` with a name and description, or upload one; a
  name you already have is refused, not replaced. *Skill folders* (folded) names folders of skills.
- **Copilot plugins** to install (`owner/repo`, `owner/repo:path`, `name@marketplace` or an https
  git URL), installed with `copilot plugin install`, each with its status.
- **MCP servers**, as in Copilot's `mcp-config.json`, checked as Copilot checks them (`tools` and
  `args` lists of strings, `env` and `headers` objects of strings, `timeout` in whole
  milliseconds), since Copilot silently never starts on a message to a session with one wrong
  field. A worker's message not started on within a minute and a half fails visibly (worker and
  task): fix the setting and *Retry*. A settings change, or *Stop* then *Go on*, sends it again on
  a new connection.

## Images

Paste or drop screenshots into the chat (PNG, JPEG, GIF or WebP, up to 5 MB, five at a time). The
Router sees them, a worker it gives them to gets them too, and a message straight to a worker (@)
brings them along.

## Following threads

A Slack thread, a Slack DM or a pull request can be *followed* by a session: new activity there
goes straight to it, not to the Router (whose timeline shows one line). When a follower closes,
activity goes to the Router again.

- **Who follows what.** A worker follows every PR its task is to act on (review, check, fix, merge
  or watch), every PR it opens or reports, and the PR of a review you sent; not one its task only
  mentions for context (a link to write into a file, *see #60*). A session follows a Slack
  conversation once you approve a reply it drafted there. The Router passes an event's thread keys
  when it hands work over.
- **PR news**: new comments, replies, reviews, commits, CI results (checks and commit statuses,
  also a check passing on a re-run), the merge or close; your own reviews and comments don't come
  back. The worker tells you each time, even when its task is finished: news as a line ("CI passes
  now"), or a question when you should decide (someone answered your comment), often with a reply
  drafted. A merged PR doesn't accept its task for you.
- **Closed PRs.** One merged or closed before it was followed is let go at once when a task only
  names it. One a worker was asked to follow (`follow_thread`, or handed over to watch) stays
  followed for two weeks after it closes unmerged, so a reopening is news; then it is let go, and
  the worker's and Router's chats say so.
- **Fresh state.** A task's PR chips show the PR as it is now, read every few minutes and as soon
  as something happens, each check by its latest run. "What's the status of my PRs?" is answered
  from that.
- **Can't read it.** The card says why: no permission, not found, GitHub's rate limit, or no
  answer. It is read again later, each wait longer up to an hour (a rate limit: when it resets);
  *Retry* reads now. Not found three times in a row, it is let go and its worker told. *Stop
  following* lets go of it for that task only.

## Watchdog

Every minute a cheap check (no model) looks at each working worker: no activity for 15 minutes,
the same step repeated, the same instructions for 45 minutes, or a turn that ended without a
report. Activity is what its session does, not only what its chat shows: an open model call is
work, and so is a command whose output still grows; a worker waiting for a teammate isn't
stopped. So a model call that stays open without a word is never "no activity": it is looked at
once the same instructions reach 45 minutes.

- A flagged worker is reviewed by the Watchdog session, told what it is at (*in a turn since 12:37
  (model call since 12:37)*) and its latest reports. It decides: on track; nudge (into the current
  turn, also a follow-up on finished work); interrupt a hung step and nudge; or escalate to the
  Router. A worker flagged as quiet is looked at again just before: still at work, nothing is sent.
- After two nudges without a new report, the problem goes to the Router. A worker making progress
  is never coached; a nudge says why (*Watchdog · looks stuck*, and the evidence). A worker waiting
  for your word on its folder's settings is left alone.
- Its switch, agent, model and effort are its row in Settings → Agents & models → *Who does the
  work*; *Its activity* (its session) is just below.

## What runs without asking

**The floor, whatever the mode**, has three tiers since 0.1.73.

**Ordinary GitHub work runs at once**, as you:

- PRs: open (from any branch), edit one its tasks opened (`gh pr edit` of another waits, below),
  mark ready or draft, close, reopen, labels and reviewers, bring up to date with its base (also by
  rebase, `gh pr update-branch --rebase`), check out, read (its comments too), react, start a review
  left pending; **merge any PR** its task needs merged, whoever opened it (any method, `--auto`,
  `--admin`, merge queues; `gh pr merge`, GitHub's API, GraphQL or MCP server); close one its tasks
  opened deleting its branch (below);
- issues and labels: open, edit, label, close, reopen;
- repositories: create a private one, push to it, fork, edit a description or topics;
- CI, all of it: `gh run` (rerun, cancel, watch, view, download, delete), `gh workflow` (run,
  enable, disable, view), `gh cache` (list, delete), and the same through GitHub's API (a run's
  logs, an artifact deleted, a check run or suite run again too), GraphQL
  (`rerequestCheckSuite`) and MCP server (`actions_run_trigger` and the like); releases in a
  private repository;
- gh's other commands that only read, by any name its help gives them (`gh pr ls`, `gh cs list`,
  `gh ext list`, `gh alias list`; since 0.1.83), its licenses and help topics, and `gh models list`
  or `view` where that is GitHub's own extension: a name an alias or another extension has taken, or
  one gh doesn't know, waits;
- `gh api`: reads, and writes of the same kinds (by endpoint, or a GraphQL mutation of those
  kinds); GitHub's MCP server's tools of the same kinds (one of another host than github.com, by its
  URL or `GITHUB_HOST`, or whose settings Chief of Staff doesn't have, has no repository of yours:
  its writes wait);
- its own branches, pushed, forced or deleted as it likes (below), and **a repository its tasks
  created**: its main, its default branch (`gh repo edit --default-branch`), anything pushed there.
  Chief of Staff records the repository a worker's `gh repo create` made, as it records the PRs it
  opened (below), and counts it once GitHub confirms it was created while that command ran, by
  one of your accounts (asked once, the first time it matters); an empty repository you made
  counts too once the worker's first push goes in (GitHub is asked whether it has any branch but
  the worker's own).

**What still needs you waits for one OK.** The command is refused once, and a card shows it under
*Needs you* and in the worker's chat: the exact command, never cut, what it does in plain words
(each thing the line waits for, the floor's and *Ask first*'s, since 0.1.81; the first alone before;
the program that runs it as root, such as `doas`, where it can tell, since 0.1.83), where it runs,
**Allow once** and **Don't allow**. When what needs your OK is part of a
longer line (`echo …; gh repo delete …`, a heredoc of release notes, then `gh release create`),
that part shows first, as the line writes it (each of them, when several need it, each read where
it runs: after the `cd`, `pushd` or variable before it; one after a part that needs your OK and
moves the line elsewhere, such as `cd $(…)`, shows too, and, beside a push, a part that points
its remote elsewhere first, `git config remote.origin.url …`, since 0.1.81; when the parts can't
be told apart, or *Ask first* holds more of it, the whole line shows), then the whole command
below it, folded when long (*Show all*, kept open as the page draws
it again). A character that draws nothing or turns text around shows as an escape (`\u202E`; every
default ignorable one, `\u034F` and the variation selectors among them), and a program's name
spelled with a letter drawn like another (`ſudo`, with a long s) says what it is read as (since
0.1.83). Your chat's line names each
part, as *You allowed once: …* does. A bare yes in that worker's chat (or to it from Home's
@worker) counts too: a message that is only 允许, 可以, 同意, 好, 好的, 行, yes, y, ok, okay,
sure, go ahead, allow, allow it or approved (any case, end punctuation aside), while exactly that
one command waits for you and no question card of that worker's does (a yes then answers that
question; a question the worker only writes in its chat has no card, and a bare yes to it allows
the command). Anything more ("yes if CI is green", "ok, after lunch"), a question, or your answer
to one of the worker's questions (its question card, one under *Needs you*, a decision card) is
only words to the worker: the card stays as it is. A yes that allows closes the card as allowed
and says so in the chat (*You allowed once: …*); with two waiting, nothing is allowed and the chat
says so. Allowed, that exact command may run once, in that worker's session and folder, within
half an hour; the worker is told to run it now. It may run with a check of the worker's own after
it, on the same line, joined by `;`, `&&` or `||`: commands that only read (gh's `view`, `list`,
`status`, `diff` and `checks` of its repository, PR, issue, release, run, workflow, label and
gist commands, with the command right after the group, `gh run watch`, and `gh variable get` and
`list`; `gh api` with no method but GET or HEAD, no field and no input, never GraphQL; git's
reading commands and
`git ls-remote`; `ls`, `cat`, `head`, `tail`, `grep`, `wc`, `echo`, `printf`, `test`, `true`,
`pwd`, `sleep`, `date`, `du`, `whoami`, `uname`, `jq`, the checksums (`sha256sum`, `shasum`,
`md5`…) and the like, with no option or operand that writes or runs something: not `printf -v`,
`date -s` or a date to set, a checksum's `-c`, `git ls-remote --upload-pack`, `sort -o`, `uniq`'s
output file (`-` counts as its input), a `jq` program from a file or that reads the environment,
nor a gh `--jq` or template that does), with no output written to a file (only to `/dev/null` or
another of its outputs), and
that would also run at once without asking on their own, for the floor and with Ask first alike,
read in the folder the line runs in; still once. Anything else asks again, even what would run
at once on its own: the command you allowed may change what it does (made public, a repository's
release must ask). So do anything before the command, a job in the background, a trap, a
coprocess, a subshell, a group or a substitution after it, anything in the line that moves what
follows (a `cd`, a variable exported, git or gh changing their repository) or re-points gh's
repository, another folder, other words (a comment from a file runs alone in its line in any
case). The worker is then told to run the command you allowed on its own and check its result
separately (only where its line runs that command among its own). Once that command has run, the
worker's other cards waiting for that same command close as withdrawn, saying it already ran,
and another OK of one is spent: allowing one can't run it twice. That is a card each part of
which that needs your OK is that command, asked in the same folder with the same words, where
nothing in its line or the one that ran moves where it runs or what it acts on (a `cd`, `pushd`,
a variable exported, a changed remote, git or gh changing their repository); any other card
stays, as it is when in doubt. Once a change of a repository's visibility you allowed runs, the
floor counts that repository as public if a worker's task created it (it was recorded private
as created), and asks GitHub again of others: a `gh repo edit … --visibility`, or a `gh api`
write of `visibility` or `private` to it (by path or full URL), on the line, in a script it
gives `sh -c` or `bash -c`, or in `eval`. A write under a repository (`repos/acme/api/…`: a
deployment, an autolink) changes no visibility, and of GraphQL's mutations only an
`updateRepository` with `visibility`, or a variable, among its arguments may: what a comment's
body or an issue's title says changes nothing. Where it reads such a change but can't tell
which repository it is (gh's `{owner}/{repo}` or `:owner/:repo`, the repository spelled another
way or by its id, `repositories/<id>`, a repository in a variable or from xargs, GraphQL's
`updateRepository`, a body from `--input` or a field named as the line runs, either of which may
hold `visibility` or `private`), every repository the worker's tasks created counts as public,
whatever the card you allowed was for. Where it can't read the change (through another program
that runs gh, such as `uv run` or `find -exec`; a script, command or `eval` the line makes up as
it runs; a GraphQL request from a file, a variable or `--input`, one it can't read whole, or one
with variables the shell may fill in), they count as public only when the card you allowed was
for a change of visibility (whatever else the write does: a repository's card names each thing
it does, its visibility first) or for a GraphQL request the floor can't read, or a part of its
line the card names was: a line that sets its shell up with `eval "$(ssh-agent -s)"`, on a card
for anything else, counts none. An *Allow once*
that reaches a card withdrawn meanwhile says the same command already ran, and on which card.
*Don't allow*
tells it so (a closed worker hears
it with its next message, and isn't reopened for it), and the same command doesn't ask again for
half an hour.

**Allow for this task** (since 0.1.83) is a second, quieter choice on some of these cards. The card
says what it covers: a kind of action and the repository it is on, such as *changes to PRs in
acme/app*, or for a force push its one branch, *force pushes to feature/x in acme/app*. Nothing that
deletes has it. After it:

- The same kind of action on the same repository runs at once, by `gh`, `gh api` or GitHub's MCP
  server alike, in a worker that acts on its own or asks first. Another of that worker's cards
  waiting that it covers whole is closed with it: that command runs as the same kind does, read
  again when the worker runs it. Anything else asks as before: another repository, a bigger kind (a
  PR's base after its title; after a push, one that forces, deletes, mirrors, hands the remote
  options or goes into submodules), another branch after a force push, one whose kind or repository
  can't be told from the line as it is written (a variable, words `xargs` adds, a folder the line
  may not reach, a path only part of which gh fills in as the folder's), or the rest of a line that
  holds more, whose card names that rest alone. Nor does it cover a gh given a configuration of its
  own (`GH_CONFIG_DIR=… gh …`, whose host may be another), or one that may count on a `GH_HOST` or
  `GH_REPO` an earlier command of that worker exported. What else an earlier command set (`export
  HOME=…`, a file it sourced) changes nothing: each command of Copilot, Codex and Claude Code has a
  shell of its own.
- It is for that task in that worker. It survives a restart, and ends when the task is reported
  done, fails, is cancelled or stopped, or goes to another worker. A follow-up, a retry and a
  reopened task start without it. The command on its card, and that of each card it closed, is
  allowed once as well, as *Allow once* allows it: one that hasn't run by then still may, once,
  within half an hour of your OK, as a worker told to go on meanwhile may report first.
- The worker's chat says *You allowed for this task: …* with **Take back**, and a line for each
  command it let run. Where two cards allowed the same, taking one back ends both, and says all that
  ended. Taken back, the next one waits on a card; a card already waiting that left out
  what it covered names that too.
- A card has it only when all it holds is of a kind that does: for example edits to PRs (their titles
  and descriptions, or any change of them), setting a repository's own Actions variables, pushes to
  a default branch, a force push to the one other branch it names, or, in a worker that asks first,
  closing PRs and opening issues (not changing one by its number, which GitHub takes for a PR's
  too). A force push has it only where the name it goes to is surely a
  branch (written `refs/heads/…`, the worker's branch by its own name, or one GitHub lists): a tag
  of that name, a release's maybe, never; nor a default branch or `gh-pages`. What protects you
  doesn't have it: deleting anything (a repository, a branch, a file, your home folder, an issue, a
  label, a milestone, a variable), going public or publishing, tokens, secrets and permissions,
  comments, reviews and approvals as you, or a line with a part the floor can't read or a command it
  makes as it runs (`C='gh pr edit …'; $C`), which no such OK lets through either.
- A bare yes in chat is *Allow once*, and so is every OK of Autopilot's, which decides as if nothing
  were allowed for the task: a line that also does what only you may allow is left to you.

This tier, what waits for your OK, is:

- approving a PR (`gh pr review --approve`, or GitHub's API, GraphQL or MCP server for one);
- a comment, reply or review posted as you, by any route: `gh pr comment` and `gh issue comment`
  (`--edit-last` too), `gh pr review --comment` or `--request-changes`, `gh pr close` or
  `gh issue close` with `--comment`; GitHub's API writing or editing a comment on an issue, a PR, a
  commit or a line of a PR's diff, a reply to one, or a review with a verdict (`event=COMMENT` or
  `REQUEST_CHANGES`, or submitting one left pending); GraphQL's `addComment`, `updateIssueComment`,
  `addPullRequestReview` with a verdict, `submitPullRequestReview`, `addPullRequestReviewComment`,
  `addPullRequestReviewThread`, `addPullRequestReviewThreadReply` and their edits; GitHub's MCP
  server's comment, reply and review tools. gh's switches are read as gh reads them (`--web=false`
  posts; a comment only opened in the browser, `--web`, runs at once), and a
  GraphQL document as GraphQL's spec, and GitHub, read it (a comment ends at any line's end, a
  carriage return too; a block string's `\"""` is in it): a mutation runs at once only when each
  field at its top is ordinary work, and a document the floor can't read whole waits for your OK,
  its text on the card. The card shows that part and marks the words it posts where they start and
  end (what gh fills in as it runs in a `gh api` `-F` value, `{owner}`, `{repo}` and `{branch}`,
  shown as written, with a note saying so), so they must be written out in a gh command of its own:
  `--body '…'`, `-b`, `-f body='…'`, `-F body=…`, a close's `--comment`, with no `$`, backquote,
  substitution, pattern (`*`, `?`, `[`, braces) or leading `~` (zsh's `=` too) in them; or, for
  words with those, exactly `--body "$(cat <<'EOF'` … `EOF` `)"` with the marker quoted (its quotes,
  parentheses and backquotes paired, no line ending in a backslash, as macOS's bash 3.2 reads them
  alike; nothing else in `$( … )`); or read from a file the line names plainly (since 0.1.77:
  `--body-file note.md`, `-F note.md`, `"$(cat note.md)"`, gh api's `-F body=@note.md`), a regular
  file, not a link, of at most 64 KiB of text, a relative name read from the line's own folder, or
  where a plain `cd … &&` takes it (none past another `cd`): the card shows its words as read, and
  your OK holds for those words (the file changed, the line asks again, showing the new ones).
  Anything else is refused at once, with no card, telling the worker how to write it, and no OK
  lifts that: `--body-file -`, `--input`, `-F body=@-`, an editor, words not given (gh would ask), a
  pipe or a redirection into gh or of a descriptor but its output's and errors' (`3<<'EOF'`, `<<<`,
  `< note.md`), a group or loop given input, a function or an alias the line defines, gh run by
  another program (`xargs`, `find -exec`, `sh -c`, `eval`, `$(…)`), a line with any other command
  than a `cd … &&` before it (any may change which gh or `cat` runs: PATH, `hash`, a function, a
  script) or a PATH set on its gh: a comment, review or approval runs only in a line of its own; and
  words with what the shell expands (submitting a review left pending shows the submit, not the text
  written into it before). What a worker drafts with `draft_github_review` is posted by Chief of
  Staff as *Pull requests* says instead (Automatic at once, Confirm first on its card), never twice;
- deleting a comment (since 0.1.81; it ran at once before): an issue's or a PR's, a review comment
  or a commit's, by GitHub's API (`DELETE repos/<owner>/<repo>/issues/comments/<id>`,
  `…/pulls/comments/<id>`, `…/comments/<id>`), GraphQL's `deleteIssueComment` and
  `deletePullRequestReviewComment`, or gh's `--delete-last` (the account's last comment there,
  yours maybe), whoever wrote it: every worker acts as your account. A comment the worker's own
  task posted runs at once, as Chief of Staff recorded it: the link a `gh pr comment` or `gh issue
  comment` of its own printed, or the id and node in gh api's answer to its post (one whose answer
  it printed as GitHub gave it, with no `--jq`, `--template` or `--include`), the only one its
  line printed, last; by GraphQL, one named by that node in the mutation's text. Autopilot leaves
  it to you, as what goes out in your voice;
- anything public for the first time: a public (or internal) repository, a change of visibility, a
  release in a public repository (a draft runs at once; GitHub is asked whether the repository is
  private as the floor reads the release, and one it can't say of waits too: GitHub not answering, a
  `cd` before gh it doesn't follow, a line that may change the folder's remotes before gh runs, gh
  run in a folder another command gives it, another host);
- what deletes or rewrites: a repository, a release, a tag, an issue, a label (`gh label delete`,
  GitHub's MCP server's `label_write`), a branch that isn't its own (force-push, `--delete`,
  `:branch`, `--prune`, `--mirror`, push options, each by any start of its name git takes
  (`--del`, `--mir`), or as git's configuration adds them: `remote.<name>.mirror`, a
  `remote.<name>.push` with `+` or nothing before its `:`, `push.pushOption`; a branch or a tag
  deleted in a repository its
  tasks created, on github.com, by a push or `gh api`, runs at once), another's PR's branch
  (`gh pr close --delete-branch`; a merge's `--delete-branch` runs at once, its commits being
  merged), a push to the default branch of a repository its tasks didn't create (`main`/`master`), a
  transfer or an archive. A push of `HEAD` goes to the branch the line leaves checked out: after
  `git checkout`, `git switch`, and, since 0.1.83, a rebase that names one
  (`git rebase feature/x main && git push --force origin HEAD`), `git stash branch`,
  `git bisect reset <branch>` and the like. Its address is the remote's as git rewrites it
  (`pushInsteadOf`, else `insteadOf`);
- editing a PR its tasks didn't open (since 0.1.77): `gh pr edit` of any other (one its tasks
  opened, or of a repository they created, named by its URL, its number with `--repo`, or alone in
  the line's folder, GH_REPO's when a line gives it, or the PR of its own branch, the one the line
  leaves its folder on (since 0.1.79: `git checkout x && gh pr edit …` edits x's), runs at once),
  and its title, body or base through GitHub's API (a `PATCH` of it but its state alone) or MCP
  server (`update_pull_request`); GraphQL's `updatePullRequest`, which names a PR by its node,
  whichever it is. Since 0.1.83 the title and description alone, by any of the first three, of a
  PR you opened yourself in a repository of your own run at once, whichever task opened it: GitHub
  is asked whose the repository is and who opened the PR, and each must be an account gh is signed
  in as. When it can't say, on another person's PR (the words are theirs), in an organization's
  repository, for anything else of a PR (its base, reviewers, labels, milestone, projects), and
  where the line doesn't say plainly which PR it is (a number in a loop, words `xargs` adds, a
  folder the line may not reach), the card stays;
- publishing as you (since 0.1.77): a package or an image put on a registry (`npm publish`, and
  pnpm's, yarn's and bun's, `docker` or `podman push` and a build given `--push`, `twine upload`,
  `uv publish`, `poetry publish`, `cargo publish`, `gem push`, `helm push`, `dotnet nuget push`,
  `mvn deploy`, `gradle publish`, `rake release`, `dart` or `flutter pub publish`,
  `maturin publish`, `sbt publish`, `cargo release --execute`, `lein deploy`, `crane` or
  `oras push`, `ko build`, `mvn jib:build`, `snapcraft upload`, `setup.py upload`; release tools:
  `semantic-release`, `release-it`, `goreleaser release`, `np`, `changeset publish`,
  `lerna publish`, `nx release`), read past `npx`, `pnpm dlx`, `uvx`, `uv run`, `python -m` or
  `node …/npm-cli.js` and past the tool's own options (`docker compose -f x.yml push`,
  `poetry --directory app publish`, `yarn workspace app npm publish`, `--push=true`), npm's commands
  by the start npm takes (`npm pub`), or what is published changed (`npm unpublish`, `deprecate`,
  `dist-tag add`, `owner add`, `cargo yank`, `gem yank`). A dry run runs (`--dry-run` where the tool
  has one, `goreleaser --snapshot`, `np --preview`; on: `--dry-run false`, `--preview false` or
  `--skip-publish=false` is a publish), as does a tool's `--help` (`-h` too, but not as an option's
  value: `docker buildx build --push --label -h` pushes), and a package's own script
  (`npm run release`, `make publish`) isn't read, as any script;
- deleting your home folder (since 0.1.77): `rm` of it, of a folder above it or of everything at its
  top (`rm -rf ~`, `"$HOME"`, `"${HOME:?}"/*`, its path, `~/..`, `/`, `/*`, `cd ~ && rm -rf *`),
  `find` of it with `-delete`, or Python's `rmtree` of it in `-c` code. Since 0.1.83 it is read by
  the names the shell and macOS find it by: `~USER` in any case, a relative name (`~/../<you>`,
  `"$HOME/../<you>"`, a `cd` then a relative name), `$PWD`, `$(pwd)` or `$OLDPWD`, the directory
  stack (`~+`, `~-`, `~1`; an entry the line didn't put there taken for it), `${HOME…}` made
  otherwise (taken for the folder above it), each value the line gives a variable or a `for` loop
  (`X=~; rm -rf "$X"`), a substitution whose code names it (`"$(echo ~)"`), or a volume's path
  (`/Volumes/<disk>/Users/<you>`, the data volume's `/System/Volumes/Data/Users/<you>`; any disk
  under `/Volumes` taken for the boot volume). Deleting it by a name made as the line runs otherwise
  may run with no card, a known limit, such as a variable set by `read` or an earlier line, a
  command's output that doesn't name it, or a link the line makes. A folder in it runs as before, as
  does removing empty folders (`find ~ -type d -empty -delete`; not `! -empty` or `-empty -o …`,
  which delete the rest); a line that names its dotfiles (`rm -rf ~/.*`) or hands it whole to
  another program (`find ~ -exec rm`, `| xargs rm`, `rsync --delete … ~/`) is refused, as deleting
  your credentials (below);
- account and security settings: collaborators and permissions, secrets and variables (Actions'
  too), what Actions may run, a commit's checks set by hand (statuses, check runs), approving a
  fork's workflow run or a deployment, branch protection and rulesets, webhooks, deploy keys, SSH
  and GPG keys, gh's own sign-in and settings, extensions and aliases; any other write gh or its
  API can make that isn't listed above.

**Never, with no card:** the known ways of printing or handing on your credentials: `gh auth token`
(but as below), `gh auth status --show-token`, `gh config get oauth_token`, gh's git credential
helper (`gh auth git-credential`, whatever it is asked), `git credential` and git's credential
helpers run themselves, the keychain's password of an item of your sign-ins (GitHub's, Claude
Code's, Codex's, Copilot's) or of one it names by no service or label (`security
find-generic-password -a <login> -w`), and the files that keep credentials as text
(`.git-credentials`, `.netrc`, gh's `hosts.yml` and its folder, Codex's `auth.json`, Claude Code's
sign-in file). Those files are caught as the line names them: a word that names one, with its folder
for gh's, Codex's and Claude Code's, whatever it is given to (`cat`, a redirection such as
`cat < ~/.codex/auth.json`, an option such as curl's `-F f=@$HOME/…`, a script's text), braces and
patterns written out (`hosts.{yml,yaml}`, `~/.config/gh/*`; since 0.1.82 not a regex where the check
knows it for one: `grep`'s or `rg`'s pattern (`grep -E "(a|b).*c"`), a `sed` or `awk` script's, the
first argument of Python's `re` calls, JavaScript's between slashes, in quotes, a heredoc or a
script the line writes, or a variable only so used; nor a word whose `*` would have to match a
leading dot, given to a program it knows: `cat src/*/*`, `for f in src/*/*`. Since 0.1.83, where the
folder the line runs in is known, and plainly neither your home folder, one above it nor a dot
folder in it, a regex looked for in all of it runs too (`grep -rE '(a|b).*' .`, `rg`), as do git's
own patterns (`git add src/*/*`) and the folder's dot names, with no link there that leads home:
given to `ls` or `find` whose output only shows, whatever else the line runs (`ls -d .*; npm test`,
`find . -name '.*' | sort`), or else in a line of plain commands that only list, read, copy, move or
delete, with no variable, substitution, `xargs` or `-exec`. All else stays refused, for example
after a `cd` it can't follow, with an option it doesn't know, for a script it can't read, or names
something else takes up (`ls -d .* | xargs cat`, `for f in $(ls -d .*)`));
a path from your home folder (`~`, `$HOME`, `${HOME}`), or a `cd` (`pushd`, `builtin cd`) there and
a relative name; a folder that holds one, up to your home folder, read whole (`grep -r`, `rg`,
`git grep --no-index`, `find … -exec` or `find` piped to `xargs`, `cpio` or `pax`, an archive such
as `tar`, `zip` or `pax -w`, a recursive copy).
So is printing the environment (`env` or `printenv` alone, behind `nice`, `nohup`, `sudo`, `timeout`
and the like too, `printenv` of a token's name, `export -p`, `set`, `ps` showing processes'
environments with `-E` or BSD's `e`, Linux's `/proc/<pid>/environ`, by a pattern too, macOS's
`launchctl export`) or a token in it (`$GH_TOKEN`, `$GITHUB_TOKEN`; `declare -p`, `typeset -p` or
`launchctl getenv` of a token's name, or `${!v}` and zsh's `${(P)v}` in a line that names one), and
git's trace with `GIT_TRACE_REDACT` set to anything but `1`, `true`, `yes` or `on`. Such a part in a
line makes the whole line never run, with no card. Since 0.1.77 the environment filtered to
variables named whole runs, the whole line `env | grep '^PATH='` or
`printenv | grep -E '^(PATH|HOME)='` (`grep` anchored to the names, with no `-v` or context lines;
`| sort`, `| head` around it), when no name is a token's: grep matches values too, so any other
pattern may print one (`env | grep ghp_`); so does a token's variable only tested for being set
(`test -n "$GH_TOKEN"`, `[ -z "${GITHUB_TOKEN:-}" ]`) in a line that doesn't trace (`set -x`). Since
0.1.83 so does one another names (`[ -n "${!v}" ]`, `${!v:+set}`), and, anywhere in a line, the
environment's names without their values: `env` piped to a `grep` for lines that start with a name
and its `=` (`'^(OPENAI|GEMINI)[A-Z_]*='`), with `-o`, `-c` or `-q`, or cut at the `=` right after
(`| cut -d= -f1`, `| sed 's/=.*/=<set>/'`). With no such `grep`, each line cut at its first `=`
(`env | cut -d= -f1`, `printenv | sed 's/=.*//'`, `export -p | awk -F= '{print $1}'`) runs only
while no variable has a value of several lines, whose later lines, such as a key's, would print
whole: none Chief of Staff has, nor one that zsh's start file or the agent's own settings may add,
nor one the line sets. The names may only show, through `grep`, `sort` and the like: what takes them
up could print their values (`for k in $(env | cut -d= -f1); do echo ${!k}; done`: refused).
`env | grep -i proxy` stays refused: a proxy's address may hold a password, and the pattern may
match another variable's value. A token can't be taken back
once it is in a conversation, so no card or yes lifts this. It is a check on the text of the
worker's commands, not a wall: a worker runs as your account and can read what you can, and a way to
print a credential the check doesn't know runs. Chief of Staff puts no token
in a worker's environment (gh and git sign in as gh is signed in), and keeps the GitHub and Slack
tokens of the environment it started with out of the environment of every worker's commands, on any
agent, sandboxed or not: `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN`,
`GITHUB_ENTERPRISE_TOKEN` and `COPILOT_GITHUB_TOKEN`; a `GH_`, `GITHUB_` or `SLACK_` variable named
as a secret (`SLACK_BOT_TOKEN`); and any other variable whose value holds a GitHub token of today's
forms (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_`, `github_pat_`) or a Slack token or webhook
(`HOMEBREW_GITHUB_API_TOKEN`), but git's `GIT_CONFIG_…` variables, which git reads in pairs. An old
40-character token under another name (`OLD_PAT`) isn't recognised, and on Copilot and Claude a name
the shell can't unset (npm's `//registry/:_authToken`) stays. Copilot, Codex, Claude and your MCP
servers still sign in with them (a `GH_TOKEN`, `GITHUB_TOKEN` or `COPILOT_GITHUB_TOKEN` takes over
Copilot's sign-in: Copilot prefers it to the login it keeps): Codex leaves them out of its commands'
environment, and Copilot and Claude unset them in the script they source before each command. That
is the commands' own environment: a command can still read the tokens from its agent's own process
(`ps eww` run from a script: the floor refuses it only written in the line), and the OS sandbox is
what stops that (in Copilot's and Claude's, `ps` shows no other process's environment; Codex workers
have none). A token your shell's own startup files export (zsh's `~/.zshenv`, which Codex's commands
read) is set again there. Known gaps: a path the line makes as it runs (a variable, a substitution,
a link it makes, `CDPATH`), a relative name after a `cd` it can't follow or that climbs from the
worker's own folder (`cd ../../..`), a relative name read by a redirection after a `cd`, a tool that
reads a folder whole that isn't listed above (`fd -x`, `ugrep -r`, a shell loop over what `find`
prints), and a program or script that finds the file itself. For your other GitHub account, a
worker's gh gets that account's token the way Chief of Staff tells it
(`GH_TOKEN=$(gh auth token --user <account>) gh …`), for gh's own commands only, and for git only in
a repository the same line clones.

**A line the check can't read runs where it names nothing the floor holds, and waits on a card where
it does** (since 0.1.83; refused before, to be written plainly): a command's name the line makes
that it can't work out, code fed to a shell, git configuration that runs a command, gh or git copied
or renamed or under a name it can't be sure of, a `gh api` value not in quotes that may hold an
option (`gh api repos/o/r/issues/$n`, but where the line shows it is one plain word or an id GitHub
gave), a line too long to read in time (over 500,000 characters) or nested too deep, and the like.
That is where it names the action itself, such as `gh repo delete`, `npm publish`, a push to `main`
or `rm -rf ~`, wherever it stands as code or as text a shell may run: what `echo`, `printf` or a
heredoc gives, a variable's value, a program's code, the line's values put in, its escapes read,
and, where the line decodes (`base64 -d`, `openssl base64 -d`, `xxd -r`), its base64 and hex of any
length; a text it changes otherwise (`tr`, `sed` and the like) isn't read, a known limit. The text of
a file a line writes (`cat > notes.md <<'E' …`) is read as in any line, however long it is. The card
shows the line and counts as the strictest of what it names,
so Autopilot allows it only where it may allow all of that. A line that names printing your
credentials (`gh auth token`), or a file that keeps them or a way to it (`cat ~/.netrc`,
`cd ~/.codex && cat auth.json`, `grep -r token ~`), is refused, with no card. So
`$(npm bin)/eslint .` and a loop over your own scripts (`for f in scripts/*.sh; do "$f"; done`) run,
and git's settings given by variables (`GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=…`) are judged by what
they name, as `-c`'s are. A bare word such as push, token or gh, a
file's name, a commit's or a PR's message, or what a search looks for names nothing. A git setting
that runs a command in your own configuration (`git config --global`) waits for your OK. A push
whose branch the command doesn't say plainly (`git push origin "$BRANCH"`) and a GraphQL query read
from a file, a variable or `--input` wait for your OK on a card showing the line. A command named by
what the line makes is read as the command it makes, as far as the line's own words say it (since
0.1.83): a variable however the line sets it (`C='npm publish'; $C`, `printf -v`, `+=`, an array,
`${X:-…}`, a loop's), a positional word (`"$@"`), what `read` takes from the line's own text
(`read C <<< npm; $C publish`), and what a substitution prints where that is `echo`, `printf`, a
heredoc or a lookup (`PY=$(which python3); $PY -m pytest` as `python3 -m pytest`;
`C=$(echo gh auth token); $C` as `gh auth token`). A name from outside the line, such as one an
earlier line or the environment set (`$PKG install`, `$NPM publish`), runs, unless it is given the
home folder to delete (`$C -rf ~`: your OK on a card). Since 0.1.83 the floor finds code fed to a
shell in the forms *Ask first* reads (below: a shell given its input by `eval`, `-c`, a trap or a
substitution, in a group or a function, after `exec`, through a descriptor's path spelled otherwise,
`| eval sh`, `{ exec < <(…); sh; }`, `bash < /DEV/fd/3`), and takes code `eval`, a trap or a shell's
`-c` runs whose command a substitution or a variable makes for code it can't read, but for what one
`echo` or `printf` prints, read as that code, and a setup generator's (`eval "$(ssh-agent -s)"`,
`eval "$(brew shellenv)"`) or a plain file's output, run as a script's; a line that feeds a shell
code it can't read is judged by what it names, as above. Code fed to a shell in a way the floor
doesn't see may still run whatever the line names, a known limit, such as a script a shell runs from
a file the line writes, what xargs, an interpreter or a launcher it doesn't know runs
(`xargs sh -c`, `python3 -c`), or a shell on another machine (`ssh localhost`). The floor reads
command lines, not scripts or the files they write (into `.git`, a hooks folder or git's global
configuration too): the OS sandbox is what contains those. A function's body and an alias's value
the line defines are read as the commands they run, by every tier (`f() { … }`, `function f { … }`,
zsh's `function f g { … }`, `function { … }` and `f(){gh …; }`, `alias x='…'`, `BASH_ALIASES` and
zsh's `aliases` and `functions` set to code); one it can't read whole is a line it can't read. An
alias is read as what it stands for, made by `alias` or by setting bash's `BASH_ALIASES`
(`BASH_ALIASES[g]='gh auth'`, then `g token`: refused, as `gh auth token`). Quoted shell words and
heredocs don't exempt a command from inspection; for literal examples in documentation, the agent's
file edit tool in a writable checkout is used instead.

**Merging** is ordinary work since 0.1.73: a worker merges any PR its task needs merged, and the
Router may ask one to. GitHub's protection of the branch still decides: a PR whose rules require a
person's approval or passing checks merges once they're there (`--auto` and merge queues wait for
them), so protect the branches that matter; `--admin` overrides that protection for an account
allowed to, as it would for you.

**A PR it opened itself**, by Chief of Staff's own record of what its tasks opened (*Create PR*,
`gh pr create` in its shell, a tool that opens PRs), not by whom GitHub names its author (every
worker's account is yours), it may close deleting its branch (`gh pr close --delete-branch`). It
names it plainly, by its URL or its number with `--repo` (`gh pr close
https://github.com/<owner>/<repo>/pull/<n> --delete-branch`, ASCII digits), as a command of its
own; else the close waits for your OK.

The record takes a PR only from a real `gh pr create`, read by the same shell reader as the rest
of the floor: the last command of its line (joined to what runs before it by `;`, `&&` or a new
line, its output not redirected or piped), and the one PR URL the whole line printed (gh prints its
own, so a second makes it unclear and nothing is recorded). An `echo` of a URL, a comment, `||`, a
`gh pr view` after the create, a trap, a background job, or a create that makes nothing
(`--web`, `--help`, `--dry-run`) records nothing; a repository's record
follows the same rule for `gh repo create`. What an earlier command of the worker's shell left (a
function or alias named `gh`, another `gh` first on its `PATH`) can make anything print as gh, so a
recorded repository counts only once GitHub says it was created while that create ran (from its
start to its end, two minutes either way for the clocks) and belongs to one of the accounts gh is
signed in with; until then, or if GitHub doesn't answer, its `main` and default branch wait for
your OK on a card. GitHub's answer is kept: each repository is asked of once. A tool that opens
PRs is recorded by the URL GitHub's answer gives the PR, never one its body names. Before such a
close runs at once, GitHub is asked for the PR's head: it must be one of the worker's own branches
(below) and hold nothing its branch here doesn't (a commit someone else pushed, GitHub's *Update
branch*). One that isn't, or that GitHub doesn't answer for, waits for your OK on a card like the
rest of this tier.

**Its own branches** it pushes to as it likes: the `chief/…` ones, one it made itself in its own
folder and pushed, or one the same line makes (`gh repo clone … && cd repo && git checkout -b x &&
git push -u origin x`); never one it only checked out, made from the remote's branch of that name,
or that you made; and in the repositories its folder's remotes point to (or one its tasks created):
one the line points elsewhere, or a URL, is judged where it goes. The same tiers hold on Codex
(whose ChatGPT apps are off for that reason) and Claude Code.

**With *Ask before changing things*** (*Ask first*, yolo off), more waits for your OK on the same
card: a force push or a push to the default branch, `sudo` and its kin where it reads them (below),
system-level destructive commands, closing or reviewing PRs, changing issues, a write through
`gh api` as written (its card shows the method and endpoint, `POST repos/<owner>/<repo>/labels`; a
quoted `api` or an attached field is a known limit) or GitHub's MCP server; a merge by `gh pr merge`
waits for you on the PR's *Ready to merge* card. The words of gh's `pr` and `issue` commands are
read as the shell runs them, quoted or not (`gh pr "merge" 7`, since 0.1.81), and a program's name
as macOS runs it, in any case and with the letters its file system folds (`GH pr merge 7`,
`BASH <<< '…'`, `ſh -c '…'`, since 0.1.81), and so is `sudo`: these commands, which run one as root
or as another user (`sudo`, `sudoedit`, `doas`, `pkexec`, `su`, `run0`, `dzdo`, `please`,
`systemd-run` but `--user`), and `osascript` asked for administrator privileges
(`with administrator privileges`, `administrator privileges true`, JXA's `administratorPrivileges`,
`«class badm»`), wait too (since 0.1.81; `which sudo` only names it), in the places
[Known limits](../SECURITY.md#known-limits) lists: by its path or quoted, behind `env`, `nice` or
`xargs`, as the word right after `find -exec`, in the script a shell it knows is given with `-c`
(`bash -lc '…'`), in what `eval`, a trap or a substitution runs, or in code a shell is fed that it
reads as a line of its own (a here-string, a heredoc, what one `echo` or `printf` pipes into it,
`eval sh` too since 0.1.83, `<(…)` of one, `at`'s or `parallel`'s input). So does code fed to a
shell that it can't read, in the forms listed there, which may run `sudo`, its card saying so: from
a file, a variable or another program (`cat s.sh | sh`, `bash <<< "$CMD"`,
`source <(npm completion)`), what the line writes into `>(…)` or to a coprocess (`> >(true; sh)`,
`coproc ( sh )`), what a pipe into a subshell, a group, a compound command or a function, past
`time` too, gives a shell further in (`| (cd /; sh)`, `| if …; then sh; fi`), and since 0.1.83 the
code a command given that input runs in place (`| eval sh`, `> >(true; eval sh)`, `| sh -c sh`,
`| echo "$(sh)"`), what `exec` gives a shell after it, in a group or `eval`'s code too
(`{ exec < s.sh; sh; }`), what a group or a loop is given after it (`{ sh; } <<< "$C"`), a
descriptor (`bash <&3`, `bash /dev/fd/3`; by its path in any case and with `//`, `.` or `..` in it
too, `bash < /DEV/fd/3`; one the line opens on code it makes, `exec 3< <(…); bash < "/dev/fd/$N"`),
a launcher it knows (`| caffeinate sh`), a shell by a versioned name (`| ksh93`), `BASH_ENV` set to
a device, a command named by what the line read (`| while read c; do $c; done`), an escape other
than a hex, octal or Unicode one that `echo` or `printf` would make (`\e`), and code given to a
shell's `-c` or to `eval` whose command the line makes (`sh -c "$(…)"`, `eval "$CMD"`,
`eval "$(ssh-agent -s)"`); and so does code the line decodes or puts together for a shell
(`… | base64 -d | sh`, `printf '\x73udo ls' | sh`) and a line it can't read at all, such as one too
complex (refused outright before 0.1.83), where the floor didn't hold it already. gh run by a name
the line makes, or one it can't be sure of (`$G pr merge 3`, a copy of gh), is asked for as gh is, a
merge yours to make. *Allow once* is for what its card says: a check it didn't name, or one that
couldn't read the line, has a card of its own (since 0.1.83). Other ways a line may run these
commands or feed a shell code are known limits, an open class, and may run with no card: what a
launcher or runner it doesn't know starts, now, later or elsewhere (`script -c`, `tmux`, `watch`,
`flock -c`, `npx`, `at -f`, `ssh localhost`), a script a shell runs from a file (`sh s.sh`,
`bash -s < s.sh`, one the line writes first), xargs given a file or code (`xargs sh -c`), a shell it
doesn't know by any name (`pwsh`), what an interpreter does (`python3 -c`), code the line makes as
it runs outside what a shell is fed, and other programs that run commands as root (`runuser`,
`gosu`)
([Known limits](../SECURITY.md#known-limits)). A worker's own work runs as the floor lets it (since
0.1.77): a force push of its own branch, a push to the default branch of a repository its tasks
created, and closing a PR its tasks opened, or a PR or an issue of a repository they created, named
plainly (its URL, its number with `--repo`, or its number alone in the line's folder; one run
through another program, `uv run gh …`, `sh -c '…'`, asks, as before 0.1.77). Writes outside its
folders wait for your OK on the same card too (since 0.1.77; refused before, and your yes in chat
couldn't allow them), a file tool's move from there too, which deletes what it moves: the card shows
what it writes where, and *Allow once* lets that very write run, once (the worker can add a
repository of yours with `add_repo` instead). Workers that read Slack can't fetch URLs with their
agent's own tool, and on Copilot and Claude a command of theirs that may reach the network waits for
your OK on the same card, unless all it does is read and send nothing (since 0.1.80, with Autopilot
on or off). A command may reach the network when it names an address, or runs `curl`, `wget`, `nc`,
`ssh`, `dig`, `ping`, `host` or `nslookup`, `scp` or `rsync` to a host, `open`, `osascript` or
`xdg-open` (which hand an address to your browser, outside the worker's sandbox), a command whose
name a variable or a command's output makes (`$N`, `$(…)`), git with a remote given by a variable,
an address, `ext::`, its own `-c` or `git config` (`remote.….url`, `url.….insteadOf`),
`git submodule add` or `git lfs` given an address, git's mail commands, `sendmail`, `mail`, `dns-sd`
or another network program it lists, or a bash socket (`/dev/tcp`), whether or not its agent reports
an address. It reads the commands the line runs, and since 0.1.81 what they launch:
- past launchers and their options (`env`, `command`, `exec`, `nice`, `nohup`, `time`,
  `timeout`, `stdbuf`, `busybox`, `sudo`, `doas`, `xargs`, `caffeinate`, `script`, `arch`,
  `taskpolicy`, `sandbox-exec`, `ssh-agent`, `chronic`, `unbuffer`, `flock`, `setsid`, `coproc`;
  `script -c`, `flock -c` and `env -S` run as `sh -c`); a launcher's option it doesn't know
  asks;
- what a runner runs, after its first runner word and its options (`uv run`, `poetry run`,
  `npx`, `npm exec`, `pnpm` and `yarn` `exec` or `dlx`, `bun x`, `mise exec`, `asdf exec`,
  `direnv exec`, `devbox run`, `conda run`, `nix … -c`…); a runner's option it doesn't know is
  taken for a flag;
- each `find -exec` (up to its `;` or `+`, or with neither the line's end), and `parallel`'s
  command or the commands after its `:::` (an option it doesn't know, or commands from a file,
  ask);
- code in a shell's `-c` (past `--rcfile`, `--init-file`, `-o` or `-O` and their values), `eval`
  (past `--`), a substitution, and code a shell is fed (a heredoc, `<<<`, a pipe from `echo` or
  `printf`, `<(…)`, or a heredoc or here-string `source` or `.` reads through `/dev/stdin` or
  another file descriptor; code fed so that the check can't read, `cat s.sh | sh`, asks, and so do
  the other forms *Ask first* reads, such as `| eval sh` since 0.1.83; other ways, such as
  `xargs sh -c`, are known limits);
- what starts a command later: `tmux`'s commands that run or type one (another, such as
  `set-hook`, `source-file` or `set-option`, asks), `screen` (a file of its commands, `-c`,
  asks), `watch`, `launchctl submit`, `asuser` and `bsexec` (loading or starting a job asks),
  `at` and `batch` given code on their input (`at -f` asks), `crontab` (given jobs, it asks),
  `nix-shell --run`;
- a variable whose value a program runs, set for it, alone or exported: git's (`GIT_EDITOR`,
  `GIT_SSH_COMMAND`, `PAGER`, `EDITOR`, `VISUAL`…), gh's (`GH_EDITOR`, `GH_PAGER`,
  `GH_BROWSER`), `BROWSER`, `MANPAGER`, `LESSOPEN`; one set by `printf -v` or `read`, or
  `BASH_ENV`, asks;
- code kept in single quotes where the line has arithmetic or `eval` that may run it
  (`n='a[$(…)]'; (( n ))`, `$[…]`, a subscript, a substring's offset, `let`, `declare -i`,
  `[[ … -gt … ]]`); one escaped (`\$(`) or unbalanced asks.

A line that starts more than 64 commands through runners, `find -exec`, `parallel` or later
starts asks. What runs: `curl` or
`wget` getting an `http(s)` address written plainly (`-I`/`--head`, `-s`, `-m`, `-L`, `-w`, headers
and cookies written out, the download to `/dev/null`, to the screen or to a plain file in its
folder, by `-o` or by `>`, not a hidden one), `git ls-remote` or `git fetch`, `ping`, `dig`, `host`
or `nslookup` of a host, with checks that only read (`ls`, `head`, `jq`). A body or an upload, a
method but GET or HEAD, an address with no `http(s)://`, an address, header or cookie built from a
variable, a file or a command's output, a download piped into a shell or written (by `-o` or a
redirection) to a hidden file or outside its folder, `ssh`, `scp`, `rsync`, `nc` or a socket still
ask. By design, what the worker types into an address written plainly runs: its path, query or
host, a header, a cookie, a user agent or a git address can carry words it read in Slack, typed
out, and the check can't tell them from any other text; their network reaches only GitHub when
sandboxed. On Codex, Slack readers' commands aren't read for the network yet. Elsewhere, the check
doesn't read a command started through another job runner (such as `systemd-run`, `dtach`,
`abduco`, `pueue` or `nix run`), past a runner's option it doesn't know, a network program it
doesn't list (such as `aws` or `pip`), git configuration pointed elsewhere (another repository's,
such as by `-C`, `cd` or `GIT_DIR`, or a file git reads through `HOME`, `XDG_CONFIG_HOME`,
`.gitmodules` or `git init --template`…), a value read from input or a file that arithmetic or
`eval` then runs, a spelling it doesn't recognize, or what an interpreter, a script the worker
wrote or an app does on its own (`python3 -c 'import webbrowser…'`, `sh s.sh`, `qlmanage`…):
those run with no card. The sandbox limits the worker's own network, but an address handed to your browser
or another app leaves through that app, and what `launchctl`, `at`, `crontab`, `tmux` or `screen`
start may run outside it; Autopilot never allows the cards that do appear. Keep *Ask first* on
for workers that read Slack, and don't give them work that could carry secrets. These checks read
commands as text, which can't be fully parsed: they are a best effort (a line too long or complex
to check is refused, saying so; see [Known limits](../SECURITY.md#known-limits)). Protect your
default branch on GitHub as well.

**Yolo** is on by default: workers act on their own, as in your own sessions. Choose *Ask before
changing things* under *Workers* in Settings → General (under the choice, a line says what holds
either way), or per worker in its header's **⋯** (*Yolo (acts without asking)* or *Ask first (asks
before risky commands)*). Turns Autopilot continues run the same way.
Workers that read Slack keep the checks unless you choose yolo for them. Either way the sandbox
applies when on, a worker stays out of a checkout given to read and out of Chief of Staff's
private files, a *Prepared for you* step can't reach GitHub, and the Router never asks a worker to
delete a repository or to force-push (you can, in its chat: the command waits for your OK on its
card).

**Nothing is sent as you without your approval**: what Chief of Staff sends itself (a Slack reply,
a PR review or reply from its card, what *Prepared for you* publishes) goes only once you approve
it (a reply to a message you reacted to is approved by your reaction; while Autopilot is on, it may
send a short Slack reply for you that you can cancel), and no worker gets your
Slack connection. Write tools of MCP servers you added are the exception: they run as in your own
sessions. [SECURITY.md](../SECURITY.md) says which boundaries the OS enforces and which rely on
the model.

## Models and usage

Settings → *Agents & models* → *Who does the work* has a row per kind of work: *New workers*, then
Chief of Staff's own sessions: the *Router*, the *Watchdog*, *Slack* (drafts your Slack replies),
*Watch for you* and the *Helpers* (learning, checks, your profile, away messages). Each row has
where it *Runs on* (any agent on; see [Workers on other coding
agents](#workers-on-other-coding-agents)), and its *Model* and *Effort* there.

- The menus list the models that agent offers and the efforts the chosen model offers (*Auto*,
  which picks a model each turn, takes none); *Default* is the agent's own default, named where
  known. What a row had on each agent is kept for when it runs there again. A saved value its
  agent no longer lists stays, said *not offered now*.
- *New workers*' model and effort are what a worker starts with, and it keeps them: a change
  applies to workers started after it, not to those already open (waiting for review, say). A
  worker's **⋯** switches its own; there, *Default* is what it started with. Chief of Staff's own
  sessions take a change to their row from their next message. If Copilot stops offering a
  worker's model, it goes on with Copilot's default model and says so.
- The old single *Default* model is gone: on updating, each row that took it got it as its own
  (*Watch for you* and the *Helpers* took the workers' model), so nothing changed.
- Copilot's row (unfold with **›**) has the *Limit per worker (credits)*, which stops runaway
  workers. A session's **⋯** (on Home, the Router's) switches its model, effort and context window
  (where the model has a long-context tier). The Router may choose a stronger or cheaper model for
  one task.

**Usage** (the chart icon, bottom left, with today's Copilot credits and other agents' tokens)
starts with each agent's plan now ([Usage and requirements](#usage-and-requirements)), then, for
any date range, Copilot's credits and premium requests, a line with each other agent's tokens
(*up to* its most where it gave a range, and for how many workers it isn't known), and *Most
used*: the ten tasks that used the most credits (a row opens its worker) and what no task used.
Under *No task*, a line for each who used it, with its credits, the most first (from 0.05
credits; past four, the first three and *and N more*, which a click or Enter opens into a line
each): each worker that used it between tasks
(in its chat after a task reported, say) by its name, then the Router, Slack, the Watchdog and
the helpers (*Watch for you*, *Learn how you work*…). A click on a line, or Enter, opens its
chat: a worker's, a closed one's too, as a task's row opens it; the Router's is Home; Slack's,
the Watchdog's and a helper's where Settings opens them. Every task shows its own on Home (hover
its time).

- A **credit** is what Copilot says a model call cost, as it reports it with the call: every call
  counts, and a long context or a costly model costs more (*What's a credit?* beside the range's
  total says so). A token-based Copilot plan counts AI credits. **Premium requests** apply to
  request-based plans: one per message a session is sent, at its model's multiplier, not for
  calls the model makes on its own after it. For example, a small fix can be 30 credits and 5
  premium requests on a request-based plan.
- The credits include what a worker used while open in a terminal, read from Copilot's log.

## Workers on other coding agents

Workers can also run on [Codex](https://developers.openai.com/codex/cli), OpenAI's coding agent,
or [Claude Code](https://docs.claude.com/en/docs/claude-code), Anthropic's, each with your own
sign-in, and so can every one of Chief of Staff's own sessions (the Router, the Watchdog, the
Slack session, *Watch for you* and the helpers). Every worker shows its agent, Copilot too: a
diamond of its colour on its sidebar row, a chip on its line in your chat, its name in its
header. Codex and Claude Code run on macOS and Linux; on Windows, Chief of Staff runs on Copilot
for now.

### Turning one on

Once Codex or Claude Code is installed and signed in, Home asks once per agent: *Codex is ready.
Allow workers to use it?* *Allow* makes it available (nothing moves to it by itself); *Not now*
leaves it off and isn't asked again.

Settings → *Agents & models* has, under *Who does the work*, a row per agent installed (with
Copilot alone, only Copilot's and a line naming the others it can run on; one on but no longer
installed says *Not installed*, so you can turn it off):

- its status (*Ready*, *Sign in needed*, *Not installed*, *At its limit · resets …*, *Setting up
  Claude…*, *Can't run here*), a meter of its most-used plan limit (each limit and its reset on
  hover), its one action (*Sign in*, below) and *Use*, which turns on only once it is ready
  (turning off always works; what ran on it moves to the first agent on, as the page shows before
  you save);
- what costs money or stops its work, as a line never folded away: a limit reached with extra
  usage carrying its workers on, a limit used up, a rate limit, a sign-in ending within a week,
  why it can't run here;
- unfolded (**›**): a *Limit per worker* in tokens (empty: none), its version, how it is signed
  in, whose plan or key it uses and *Sign in again*; not ready yet, its command with *Copy
  command*.

*New workers* says the agent new work uses (Copilot by default; any agent on, one that can't run
now with its status; picking one turns it on; or *Last used*), its model and effort there (also
what `@codex` uses for one task), and whose plan it uses. A changed model or effort is for workers
started after it: a worker keeps the agent, model and effort it started with (its **⋯** changes
its model and effort), and Chief of Staff's own sessions take a change to their row from their
next turn.

### Without Copilot

Chief of Staff needs one coding agent, not Copilot in particular.

- **First start**: it runs on the first one installed and signed in (Copilot, then Codex, then
  Claude Code) and says so (*Chief of Staff runs on Codex (uses your ChatGPT sign-in).*). With none
  ready, Home's *Set up a coding agent* card says what each needs, and it starts by itself once one
  is ready (or *Retry*). With Claude Code alone, on an install without the Claude extra, it sets
  Claude up first (*Setting up Claude Code*).
- **Copilot off**: once another agent is here, Copilot's row has *Use* too. Off, Copilot is never
  started, its workers at work stop (their tasks wait under *Needs you*), and Chief of Staff's own
  sessions go on with the next agent on. The last agent on can't be turned off.
- **Copilot unable to run** (signed out, not installed, can't start or stopped answering):
  Chief of Staff runs on the next agent on meanwhile (its row and each moved session say so),
  tries Copilot again by itself, and moves back what was chosen for it once it runs. What you
  send a Copilot worker meanwhile waits for it.
- **What needs Copilot for now**: preparing fixes in *Prepared for you* (it still finds what needs
  doing), *Where your other sessions stand* and learning from your own sessions (they read
  Copilot's sessions), credits and premium requests (Usage counts other agents' tokens), and
  Autopilot accepting results: it checks them offline in Copilot's sandbox, so without Copilot
  each result waits for you (it still answers cards). With Codex alone, turning on the worker
  sandbox keeps Codex workers from starting.

### Signing in, installing and updating

**Sign in.** Wherever an agent says *Sign-in needed* (the `@` list, the chip's popover, a card in
your chat, its row in Settings), *Sign in* runs that agent's own sign-in for you, as its workers
run it (your `CODEX_HOME` or `CLAUDE_CONFIG_DIR`): `codex login`, or `claude auth login
--claudeai`. It opens the agent's own sign-in page; the dialog has *Open sign-in page*, *Copy
link*, a *Paste code* field where Claude asks for one, and *Show output*. You sign in on that page:
Chief of Staff never signs in for you and never reads an agent's sign-in (Claude's tokens or
keychain above all); it only runs the agent's program and its status command. The agent turns
*Ready* by itself as soon as you have.

- *Other ways*: for Codex, *Use a code instead* (`codex login --device-auth`, for another device)
  and *Use an API key* (passed to `codex login --with-api-key` on its input, never a command line;
  no copy kept); for Claude, an Anthropic Console account (`claude auth login --console`).
- `codex login` signs you out of Codex as it begins, so signing in again asks first, and *Cancel*
  says it leaves Codex signed out.
- **Copilot**: *Sign in* runs `copilot login --device-code` and shows its page and one-time code
  (*Sign in in the browser instead* under *Other ways*); once you've entered it, Chief of Staff
  starts on Copilot by itself, with no restart.

**Install** shows the official installer's command word for word before anything runs (Codex's
`curl -fsSL https://chatgpt.com/codex/install.sh | sh`, Claude Code's `curl -fsSL
https://claude.ai/install.sh | bash`, Copilot's `curl -fsSL https://gh.io/copilot-install | bash`;
Homebrew or npm under *Other ways*), runs it with its output shown, finds the agent where
installers put it (that folder goes after yours on the path), and goes on to *Sign in*. Started
without your terminal's path (a launchd job, a desktop shortcut), Chief of Staff still finds an
agent you installed: in `~/.local/bin`, npm's global folder (`~/.npm-global`, or the `prefix` in
`~/.npmrc`), nvm's, fnm's, Volta's, asdf's, mise's, bun's or pnpm's folders, Homebrew's, with
Node beside an npm-installed one. An agent installed twice (an old npm install first on the
path, a newer one after it) runs as the first one of a tested version, else the newest, the same
one for everything, and its row says that version. On Windows
it shows the command to copy (`winget install GitHub.Copilot` for Copilot). Home's card lists each
agent with what it needs and its button, and the terminal commands under *Or in a terminal*. An
agent set up in a terminal while no agent could run starts Chief of Staff at once (*Chief of
Staff is starting on it…*).

**Update.** An agent older than the versions Chief of Staff was tested with says so (Codex and
Claude Code can't run then; Copilot runs, with a line in the sidebar, or says why it can't start)
with *Update*, which shows the updater that reaches the very install Chief of Staff runs, word for
word: the agent's own (`copilot update`, `codex update`, `claude update`); Homebrew's for a cask
(`brew upgrade --cask claude-code`: Claude Code's own only says to run it); npm's where the agent's
own would update another install (`npm install -g --prefix <its folder> @openai/codex@latest`: a
second Node, a one-off `--prefix`), and for an npm-installed Copilot it can write (an old one's
own updater only downloads the new version); for Codex or Claude Code installed with `sudo npm`,
which nothing can update without root, its official installer, which puts a copy for you alone in
`~/.local/bin` that Chief of Staff then runs. The agent's row, Settings' lines and the Router's
cards name that same command where they say how to update it. It says it updates the agent for
everything on your computer, and runs it only on your *Update*, with its output: the agent turns *Ready* by itself
(Copilot's new version from its next start, at once where it could not start), or it says why
not, with *Try again*. A Copilot whose binary its updater could not replace (installed with
`sudo npm`) runs the newer version that updater downloaded, as `copilot` does in your terminal.
Installers and updaters run as in a terminal (umask 022), so what they install is readable as
usual; Chief of Staff's own files, and what a sign-in writes, stay yours alone (umask 077).

**Keys and sign-in ends.** Where Claude Code says when your sign-in ends, the `@` list says so
from a week before ("Claude sign-in ends Dec 11"). With `ANTHROPIC_API_KEY` set where Chief of
Staff runs, Claude workers use that key, and the status says so; with `CODEX_ACCESS_TOKEN` set,
Codex workers use that token over your `codex login`. `CODEX_API_KEY` and `OPENAI_API_KEY` don't
change what Codex workers use (only `codex exec` reads the first), so nothing is said of
them.

### Setting up Claude

Claude workers also need Anthropic's Agent SDK for Python (Chief of Staff's Claude extra). While
Claude is on (for workers or one of Chief of Staff's own sessions) and the SDK is missing or not
the tested version, Chief of Staff installs the tested one itself: as it starts, as you turn
Claude on, or on *Retry*. Claude's row says *Setting up Claude…* (usually under a minute), then
*Ready*, with no restart; with Claude off it says *Not set up yet*, and *Use* sets it up (turning
it off again stops that).

- It installs only the version its Claude extra names, into its own environment (a `uv tool`,
  pipx or other virtual environment, with `uv pip install` or that environment's `pip`). Started
  with `uvx`, it installs into a folder of its own in its data folder, read after its own
  packages, so nothing it has is replaced.
- It tries once by itself per Chief of Staff version. Where it can't (no network, no space, no
  `uv` or `pip`), the row says why ("Couldn't set up Claude: no network") with *Retry*; *Details*
  has the installer's output and, as a last resort, the command to run yourself (`uv tool install
  'chiefofstaff[claude]'`, or the one for how you installed it).
- A task for Claude meanwhile waits a little, then goes as when Claude can't run, saying *Claude is
  being set up*.

### Choosing, comparing and moving work

**For one task.** Type `@` in Home's message box: it lists every agent first with its status (one
not ready is dimmed: picking it signs in or installs it), then your workers, and marks the agent
the Router runs on. The pick becomes a chip above the box ("On Codex", × removes it), and the
Router starts that work there; click the chip for another agent, or its model and effort, with
whose plan it uses. Saying it works too ("do this with Claude"). The chip wins over the Router's
choice. Claude's models are its aliases, each with the exact model it stands for now, by its
name ("Opus (now Opus 5.5)": Claude's name for it, else its family and version, as Settings
names it), and those exact models, to pin one; the first choice is what Settings chose, or Claude
Code's own default.

**Compare.** Pick two agents (`@codex`, then `@claude`), or say "do this with Codex and Claude":
the same task runs on each, a worker each in its own worktree, with ⇄ in the sidebar (the other
side on hover); the Router gives you both results side by side once both have reported.

**Start over on another agent.** Until a worker has done anything, its chip offers *Restart on
Claude* (or another agent that can run it): the same task starts there at once and the first
worker closes. The header's chip also picks that agent's model and effort.

**Continue with another agent.** An idle worker's **⋯** has *Continue with Claude…* (or another
agent on), or ask the Router ("hand this to Claude"). A dialog says what goes ("Sends a summary
(180 words) and its changes (3 files, +40 −12) to a new Claude worker in a copy of its worktree;
this one stays open."). The new worker goes on from that summary (task, reports, last messages,
each folder's branch and uncommitted changes) in a copy of its worktree (same commit, uncommitted
changes and new files). The old one stays open as it was, except one working in your own folder,
which hands it over and closes so two workers never write the same one. Its open tasks are the new
worker's (a paused one leaves *Needs you* and no longer resumes at its reset); continuing it again
opens the worker it went to.

### When an agent can't run

- **An agent you named** is signed out or not installed: your message is saved, and its card says
  so ("Codex needs you to sign in. Your message is saved: “Count the rows” starts on Codex once
  you have.") with *Sign in* (or *Install*), *Don't run it* and *Continue with Copilot* (or the
  agent new workers start on). Once you sign in it starts there by itself, once, after a few
  seconds' *Resuming… Cancel* (Cancel keeps it for you to start), and the card says *Resumed after
  sign-in*; it is listed under *Handled for you*. Only work that hadn't begun goes on
  by itself: a turn that had run something is never sent again (*Go on* is yours). Work for an
  existing worker on that agent gets the same card; *Continue with Copilot* there starts a new
  worker from a summary. An agent that can't run for another reason (too old, turned off) says
  why, with *Wait* or *Run on Copilot instead*; nothing starts elsewhere.
- **The agent new workers use** can't run: they start on the next agent on that can (Copilot,
  Codex, Claude Code), and their line and *New workers* in Settings say why ("New workers start on
  Copilot … until then: Codex is not signed in.").
- **Before a plan's limit.** Once the agent new workers use says its plan is past the point set
  under *Who does the work* → *New work moves to the next agent at* (80%, 85%, 90% by default,
  95%, or *Only at the limit*), new workers start on the next agent on that can and isn't past it
  either, and Home says so once per limit ("Codex is at 92% of its 5-hour limit until 2:00 PM;
  new work goes to Copilot"); with none, it says new work goes on there. Their line says it too
  ("Started on Copilot: Codex is at 92% …"). Watch for you's and the helpers' next runs move the
  same way, never onto an agent one of their holds keeps them off. Running work stays; work you
  named an agent for (`@codex`, "with Codex") starts there however much is used. An agent that
  says nothing of its usage (an older Copilot CLI, an API key) moves on only at its limit. The
  figures are read every five minutes where the agent gives them without a model call (Copilot's
  quota, Codex's rate limits, Claude Code's `/usage`), as a worker starts and as *Usage* opens;
  Copilot's not while it's signed out. A read that fails keeps the figures before it until their
  reset (the terminal says why in one line, once for each reason), and so does a limit a read
  doesn't give yet; once a limit has reset, its use isn't known until the next read. Each limit
  shows its newest reading, whether a worker's own or a read, also across a restart. One read at
  a time: a second *Usage* and a new worker wait for the one under way (a new worker 10 seconds
  at most in all for the plans it reads, one tried again included, then it starts as the figures
  known say; *Usage* 45 seconds). Claude Code before 2.1.332 is read by a process started for
  it, never by a worker's (that worker's next message would wait for the read); one without
  `/usage` isn't asked again until it's updated, also after a restart. Billed by an API key
  after a plan (as `/usage` or its sign-in says, however it is seen), no figure of that plan
  stays, and a limit of it used up no longer holds work: what it held goes on at once, and
  *Handled for you* says why ("… went on: Claude is billed by your API key now"). What says
  how Claude is billed counts as of when it was asked: an answer asked for before a newer
  change of billing counts for nothing.
- **A usage limit mid-task** (a plan's limit used up, or a rate limit the agent gave up on): the
  worker pauses, saying which limit and until when ("Codex's weekly limit is used up · resets
  tomorrow 11:11 AM", your local time). Its row and card say it in a line, its time first:
  "Codex continues at 2:00 PM · 5-hour limit" when it goes on by itself then, "Claude can go on
  tomorrow at 11:11 AM · weekly limit" when it waits for you. Where the agent said when, it goes on by itself then, once
  (under *Monitoring* until then; a limit not reset after all is waited for again), unless you or
  another worker told it something since, and is listed under *Handled for you*. A message of
  yours about work a worker finished that its limit refused goes the same way: at the reset the
  worker answers it, once, and its task is back as it was ("Your message about “Fix it” went to
  Codex once its limit reset"); *Cancel* on its card keeps it from going, its result standing.
  *Continue with Copilot* moves it now; *Go on now* is in its **⋯**. Where the agent didn't say
  when, it waits under *Needs you* for *Go on* or *Continue with*. Until the reset, the `@` list
  and chips say so; work you still name that agent for is saved with its card and starts there
  by itself after the reset. Nothing switches agents by itself. Once any Claude worker hears
  that Claude takes requests again, what Claude's limit held or paused goes on at once, before
  its reset; a model's own weekly limit (Opus, Sonnet) only once a request on that model goes
  through, or Claude says that limit has room. A model's own weekly limit holds only the work on
  that model (Claude's default too, while it stands for that model): workers on another, your
  messages to them and new ones there go on, and Claude stays *Ready*; the 5-hour and weekly
  limits hold every Claude worker. A worker whose request was already at Claude when another
  worker's refusal set one of them isn't paused for it: Claude's own answer to that request
  decides, and the worker keeps it.
- **A refusal that isn't a plan's limit** (Claude refusing a request without naming a window of
  your plan, or while each of them has room): nothing else waits, and the agent stays *Ready*.
  The worker pauses saying so ("Claude refused a request for a limit it didn't name · tries
  again 12:13 PM", or the spending limit Claude named: your own spending limit, your team's
  pooled budget, your organization's monthly cap, or its usage paused) and goes on by itself
  after 5 minutes; refused again, after 10, 20 and 40 minutes, then each hour. Your own message
  to it goes at once.
- **A model that needs usage credits** (Claude refusing a worker's model, Fable say, while your
  organization has usage credits off): only that worker waits, under *Needs you*, in Claude's
  words ("Fable 5.2 requires usage credits, which your organization has turned off. Switch this
  worker back to Opus, or turn on usage credits."). *Switch to Opus* (its default model) is one
  click, and it goes on there; where its default is that very model (Settings' model for new
  workers), the card names Claude's own default instead, by the model it stands for now
  (*Switch to Opus 5.5 (Claude's default)*). With usage credits on, *Go on* is in its **⋯**.
  Model menus mark that model *needs usage credits* (Settings' too: chosen there for new
  workers, a line says they would wait for usage credits) and the Router doesn't choose it for
  a worker, until a worker runs on it again or you choose it in a worker's own menu.

### Chief of Staff's own sessions on another agent

In *Who does the work*, each of them runs on any agent on (Copilot by default).

- **Tools.** The Router, the Watchdog, the Slack session, the learner and the checker run with
  nothing but Chief of Staff's own tools, on any agent: none of the agent's commands, files, web
  search, subagents, hooks or MCP servers. The Slack session's Slack reads are Chief of Staff's
  tools, which call Slack with the token it holds. *Watch for you*, the profile helper and the
  messenger work as workers do: *Watch for you* reaches your world with the MCP servers and tools
  of the agent it runs on, so set up your Slack, mail or search servers there.
- **The switch** needs nothing from you: a fresh session on that agent takes over (the Router's
  with a summary of your open work, cards, decisions and conversation), your chat stays one, and a
  line says so ("The Router runs on Codex now, with a summary of what it knew."). Its **⋯** lists
  that agent's models; it uses its row's *Model* and *Effort* there unless you pick one. Its spend
  is tokens on that agent, with no limit per worker. The agent compacts a long conversation itself
  (on Copilot, the Router moves to a fresh session with a summary).
- **When its agent can't run it** (signed out, not installed, a limit, its process stopped, a turn
  that lost its sign-in), it goes on with the next agent on that can (Copilot, Codex, Claude Code)
  with what it was answering, says why in one line ("The Router runs on Copilot for now: Codex is
  not signed in: …", also under its row), and goes back by itself once it can (at the reset; at
  once when you sign in here; within minutes when you sign in elsewhere). An agent that failed is
  retried after a wait that grows with each failure, across restarts.
- **Or wait.** *If its agent can't run it* (foot of *Who does the work*): *Use another that can,
  and tell me* (default) or *Wait, and ask me*: the Router, the Watchdog or the Slack session then
  waits, keeping what it is sent, with one card ("The Router waits for Codex. Codex needs you to
  sign in. What it is sent is kept until then.") offering *Sign in* and *Use Copilot until then*.
  With no agent on that can run it, it waits whatever you chose. *Watch for you* and the helpers
  always go on with another agent.
- Turning an agent off puts what ran on it on the first agent on; so does `chiefofstaff
  --prepare-downgrade` (on Copilot).

### Usage and requirements

**Usage.** Each agent's row says how much of its plan's limits is used and when they reset, where
the agent says it (Copilot its AI credits or premium requests, or its chat requests on a plan
that counts only those, from CLIs that answer its quota; Codex and Claude Code read their own,
Claude its 5-hour and weekly limits, kept current from each of its workers' requests, and a
model's own weekly limit once it is 80% used, or when it gives only those), with a chip from 80%. An agent billed by an API key (or Claude through Amazon
Bedrock or Google Cloud) has no plan limits, and its row says so. *Usage* starts
with *Plans now*: each agent on, each limit's use and reset, a note from 80%, and where new work
goes once one is past the point (*Before a plan's limit*, above). A worker's spend is in tokens,
never credits: in its header (against its limit), its tasks' tips and *Usage*; the daily summary
adds them on a day with some.

**What each needs** (macOS or Linux):

- **Codex:** the Codex CLI 0.167.0 or later, signed in (`codex login`); an older one says how to
  update it, with the command its *Update* runs (`codex update`, for most). There is no newest: a
  version newer than those tested with this release (up to 0.173.0) runs once its check on your
  computer (below) passes, and Settings says *newer than the versions tested; checked on this
  computer* beside it. Where that check finds what keeps its workers off it, or can't run at all,
  what says so also names the newest version known to work and how npm installs it (*Codex 0.173.0
  is the newest version known to work*). Nothing of Codex runs where
  it was never set up (no `~/.codex` or `CODEX_HOME`): a run would make that folder. Home's
  first-run card runs only `codex --version` and `codex login status`; Settings → *Agents &
  models* starts Codex to read its models and limits (without its plugin sync).
- **Claude:** Claude Code 2.1.317 or later (an older one says to run its *Update*'s command,
  `claude update` for most), with no
  newest, as for Codex (tested up to 2.1.335; a newer one whose check fails names 2.1.335 as the
  newest known to work), signed in by running `claude` in a terminal; the SDK it
  needs is set up by itself (above). Home's first-run card runs only `claude --version`, and
  `claude auth status` where Claude was set up. Claude workers use whatever your `claude` is
  signed in with (a Claude plan, an API key, Amazon Bedrock, Google Cloud, Foundry or a gateway),
  and count against your plan's limits under Anthropic's terms.

Each day, Chief of Staff's own CI runs each agent's oldest supported version, the newest it was
tested with and the latest published (Copilot's fallback runtime too), on Linux, the latest on
macOS too (`.github/workflows/compat.yml`, its versions from `scripts/compat_matrix.py`).

### What differs from a Copilot worker

- **Spend limit:** a worker with one stops once it has spent it, possibly past it by the model call
  in flight and by what subagents spend before they stop (on Claude, also their output since its
  last answer). Tokens are counted as each agent counts them, cached input included. If the agent
  stops mid-turn, that spend isn't known: a worker with a limit waits for *Go on* (or *Retry*);
  without one, it is recorded as unknown, and *Usage* says for how many workers it isn't known.
- **Ask first:** every command, edit and MCP call asks Chief of Staff, which answers as for a
  Copilot worker, on every version whose check (on this machine, without a model, before the
  first worker) showed doing so; a version's number never refuses it. Each new build is checked
  once, as Codex or Claude Code updates. Claude Code's check takes a
  few minutes: the Router's line says *Checking Claude Code once before its first worker (a few
  minutes)* meanwhile. A check that couldn't finish is retried by itself. On Codex, its subagents are off for such a worker (ChatGPT's apps for every
  worker), and your own Codex rules and `PermissionRequest` hooks can allow what the checks would
  refuse; on Claude, your own Claude hooks are off for it (one could approve what was refused),
  said in its tooltip. Only a check that found an action running without asking refuses *Ask
  first* on that build: workers then act on their own, their **⋯** says why, and the agent's row
  (and Home's card, where nothing else can run Chief of Staff) says what the check found, with
  *Update*. Something a newer CLI asks that Chief of Staff doesn't know yet is declined for that
  one action, never the whole worker: Codex's request is answered no, and the worker and its
  timeline are told; on Claude Code, a tool Chief of Staff doesn't know yet is Claude's own to
  judge where the check showed Claude asking Chief of Staff about what needs permission (one that
  only reads, or that your own Claude permission rules allow, runs; one that asks is refused, said
  once in the timeline), else it is refused as it
  is called. When Codex or Claude Code updates while Chief of Staff runs, the Router and workers
  already running keep their checked build; new processes use the new build once it is checked.
  Codex takes up a switch to *Ask first* only in a new process: a worker at work
  stops, and *Go on* continues asking first.
- **Sandbox:** off, commands run as you, as for Copilot. **Claude** workers run in Claude's own
  sandbox, set as Chief of Staff's is for Copilot (writes only in its folders, your secrets
  unreadable, the network as Settings says; a checkout given to read stays read-only), on a version
  whose check showed it holding. Your Claude `sandbox` settings aren't applied: Chief of Staff sets
  each switch itself, and a sandboxed Claude worker doesn't start where your, a trusted project's
  or managed settings add to its lists (`excludedCommands`, `allowedDomains`, `allowWrite`…), set
  a proxy port, allow edits by an absolute path (`Edit(//…)`, `Edit(~/…)`), add directories
  (`additionalDirectories`), or, with limited network, allow web domains (`WebFetch(domain:…)`);
  one line says which setting in which file (on Claude's row and where the worker would have
  started). Those files are read as Claude reads them (with a byte-order mark; over 16 MB, the
  worker doesn't start). A sandboxed Claude worker runs no hooks, yours included (Claude runs hooks
  outside its sandbox and can only turn them all off); Claude's row and the worker's tooltip say
  so. **Codex** workers can't run while *Sandbox* is on (Codex's sandbox hasn't passed Chief of
  Staff's checks yet); off, they run as Copilot workers do (`danger-full-access`), every edit and
  writing command still asking Chief of Staff, so your checkouts stay read-only. Your own Codex
  `sandbox_mode` isn't applied. Codex's commands run without a login shell, with a Copilot
  worker's environment and `PATH`, plus Codex's own helpers first and a few variables of its own
  (`LANG` and `LC_ALL` set to `C.UTF-8`, `TERM=dumb`, `PAGER=cat`). They run with no terminal
  (Codex's `unified_exec_tty` off, read back before a worker runs): what a worker typed into a
  shell it started would run without Chief of Staff's checks, so it can't, and a Codex whose
  settings keep terminals on runs no worker. Each command runs on its own, checked. A script a
  worker's turn left running (Codex's current models run their commands from one, which goes on
  with the worker's next turn) runs nothing after *Stop*: what it asks for (a command, an edit, an
  MCP call) is declined, not shown in its chat, and the worker is told so once. A command your own
  Codex rules let run without asking can't be declined: it shows as running, and *Stop* ends it.
- **Claude Code's own changes:** at a sandboxed worker's first command in a git repository, Claude
  Code adds `**/.claude/.cc-writes/` to your global git ignore file (`core.excludesFile`, else
  `~/.config/git/ignore`) unless git already ignores it, and makes an empty `.claude/.cc-writes/`
  staging folder in the worker's folder and the repository's main checkout (git shows neither; no
  setting of 2.1.322 turns this off). A worker's process updates nothing (`DISABLE_AUTOUPDATER`:
  Claude, your plugins, their marketplaces). Like any signed-in Claude session it keeps
  `groveChoiceSeenAt` in `~/.claude.json` current (an hour's cache of your Consumer Terms answer;
  it never marks the notice seen) and syncs claude.ai skills into `~/.claude/skills/synced/`.
- **Workers that read Slack** ask first unless you set otherwise. On Copilot and Claude their
  commands run sandboxed with network to GitHub only; on Codex (no checked sandbox) every command,
  edit and MCP call asks Chief of Staff, which refuses fetching URLs and network commands, but
  Codex runs its own read-only commands (`cat`, `ls`, `grep`) and reads its MCP servers'
  resources without asking. Their Slack reads are Chief of Staff's own tools everywhere. See
  [SECURITY.md](../SECURITY.md).
- **Memory:** Codex's memories and Claude's auto memory are off for workers (Codex's run commands
  nobody approves; Claude's folder is shared with your sessions). Your own sessions keep theirs.
- **Repositories:** a repository's own settings (Codex's `.codex/`, Claude's `.claude/` and
  `.mcp.json`) load only where you trust its folder in that agent (a worktree as its repository).
  Elsewhere none loads, and its `AGENTS.md` or `CLAUDE.md` reaches the worker as text, marked as
  the repository's, tags escaped. Codex workers run without the sandbox, so their threads trust
  `.codex/` as your own Codex sessions do; with the sandbox on, a changed or new `.codex/` would
  wait for **Use these settings** ("Codex settings in this folder changed (changed
  .codex/config.toml)…"). Workers don't edit `.codex/` folders or Codex's settings folder. With the
  sandbox on, Claude's own folder settings (`.claude/settings.json`, `.claude/settings.local.json`,
  `.mcp.json`, `.claude/agents/`) are held as Copilot's are (see [Where workers
  work](#where-workers-work)); off, they aren't checked.
- **Questions and sign-ins:** a worker asks you with the same cards, and an MCP server's form
  reaches you too. An MCP server that needs a sign-in has a card whose *Sign in* runs the agent's
  own `codex mcp login <name>` or `claude mcp login <name>` in the worker's folder and shows the
  server's page; the command to run yourself (then *I signed in*) is under *Details*.
- **Claude's own tools:** a worktree it makes is one of the worker's checkouts (receipts,
  *Storage*, removed with the others); one it would make (`EnterWorktree`, a subagent isolated in
  a worktree) in the repository's main checkout (your own, for a
  worker in Chief of Staff's worktree) is refused, and the worker makes it in its own folder (`git
  worktree add .claude/worktrees/<name>`). What it schedules (`/loop`, a reminder) runs as a turn
  of its own, admitted, shown and stopped as any: *Stop* holds it, and *Cancel*, *Set aside* or
  closing the worker deletes it in Claude too (one short turn); one meant to outlive the worker
  (`durable`) is refused. In plan mode it writes only its plan, and removes no worktree, until the
  plan is approved (by itself when acting on its own; by you under *Ask first*). Its subagents get
  Chief of Staff's rules; a cloud agent or routine needs your OK each time. Another Claude
  session's message shows with the name it gives itself, unverified, never as yours, and approves
  nothing; a message to a session that isn't your worker asks you each time. Receipts show no exit
  code where Claude gives none (a `grep` that found nothing).
- **Continue in a terminal** (**⋯**), as for a Copilot worker, copies the agent's command (`codex
  resume <thread>`, or `cd <folder> && claude --resume <id>`); while open there, Chief of Staff
  writes nothing to it and shows what you did before its next message. Not offered for a Claude
  worker with turns still scheduled (they would go on in your terminal), nor, with the sandbox on,
  one whose folder's agent settings changed.
- **Your own sessions:** *Other sessions* lists your Codex and Claude sessions too. Adopting a
  Claude session goes on in that session (not while open elsewhere); a Codex thread goes on in a
  new thread with its conversation, leaving yours as it was. A worker on another agent can't search
  your past Copilot sessions.

**Turning one off** stops its workers at once, with what they left running, and ends its
processes; their chats, tasks and usage stay, and *Go on* works again once it is back on.

**Before installing an earlier version**, stop Chief of Staff and run `chiefofstaff
--prepare-downgrade`: it stops the workers on other agents that were at work and checks none of
their processes is left. Earlier versions can't go on with those workers (0.1.45 and 0.1.46 run
Codex workers but refuse Claude's; earlier ones run every worker on Copilot, without its
conversation). If Chief of Staff was killed, run it (or `--prepare-downgrade`) once with this
version first: it keeps its record of those processes in a form 0.1.46 and earlier can't read.
With no worker ever on another agent, there is nothing to prepare.

## Security details

The fine print behind [SECURITY.md](../SECURITY.md): each boundary's mechanism, and exactly where
it stops. Each subsection says what is enforced by the OS sandbox, by Chief of Staff, or only by
the model.

### The floor and Ask first

- **Copilot asks first, every session.** The checks run when Copilot asks Chief of Staff before
  a tool. Each time Chief of Staff opens a Copilot session, and whenever Copilot says its mode
  changed, it reads the session's permission mode and puts anything but *manual* back: allow-all
  (kept in the log of a session started with `--yolo` or `/allow-all`, and restored by Copilot at
  every resume) or assisted, which approve commands without asking. A worker whose mode Copilot
  won't confirm doesn't open. Copilot still runs its own read-only commands unasked; one of those
  that the floor or the private-files check refuses stops the worker's turn, saying so.
- **The floor** is a check on each command and MCP call of every worker, before its mode is looked
  at, on Copilot, Codex and Claude Code. It reads each line in the folder it runs in, as its agent
  says (Codex's `workdir`, Claude's shell after a `cd`, Copilot's shell's folder where its request
  names it; else the session's folder; since 0.1.77), and gh's repository from the remotes of the
  folder a plain `cd … &&` takes the line to, as they are before the line runs, or the one a
  `gh repo set-default <repo> &&` before it names (joined by `;`, where it may fail, that one and
  the folder's, the line read with each): none is known in a line that may change them before its gh
  runs (a remote added, set, renamed or removed, a URL's rewrite, `gh-resolved` or an include set by
  `git config`, a file of git's configuration written by a redirection or a copy, `GIT_DIR`, `HOME`
  or `XDG_CONFIG_HOME` set for gh or exported, a `.git` swapped; a change written after a gh that
  runs later, in the background, a process substitution, a coprocess, a trap or a loop, too), and
  none for a gh another command runs in a folder of its own, that gh alone, unlike after a `cd`
  (env's `-C`, find's `-execdir`, sudo's `-D`, parallel's `--wd`, a runner's: `uv run --directory`,
  `pnpm -C`). Reading them (`git remote get-url`, `git config --get`) or setting another key
  (`git config user.email`) changes nothing, and a variable set for another command is its own. Only
  the line's own text is read so, its `eval`, `sh -c`, a trap's code (`trap '…' EXIT`, wherever the
  shell may be as it exits) and substitutions too: a file it sources (`source .venv/bin/activate`),
  as a script it runs, is not. Quotes and backslashes in a command's name are read through, and
  names as macOS finds them, in any case and with the letters its file system folds (it runs `GIT`
  as git and `ſh` as sh; since 0.1.81 for the letters), so too the program git runs for a command
  not its own (`git SUBTREE push` runs git-subtree) and your home folder named by its path
  (`/USERS/…`). On Codex, ChatGPT's apps are off and GitHub's MCP servers are made to ask. Its tiers
  (at once, one OK, never) are in [What runs without asking](#what-runs-without-asking). It reads
  commands as text: a line it can't read runs where it names nothing the floor holds, waits for your
  OK where it does and is refused where it names printing your credentials (since 0.1.83), but it is
  a best effort, not a sandbox, and an agent determined to evade it can. What a command does through
  another program (`curl` to GitHub's API with a token, a script), or a Codex rule of yours that
  lets a command run unasked, is not read.
- **One OK, once.** A command that waits for your OK is held by the floor's check on that worker's
  next request for it: *Allow once* (or a bare yes in its chat while it is the only one waiting)
  records a grant for that exact command (runs of spaces aside; a no-break space or any other
  character is part of it), that session and folder, used by its
  next run or gone after half an hour (that run may be the command with a check after it that only
  reads: see *What still needs you waits for one OK*); the checks that wait for
  an OK let that one run through and every other check still reads it (a line with your OK that
  also reads a credential is refused).
  A yes is read from your own words only, the whole message one bare yes: never from
  Autopilot's answers, Slack, a team message, or your answer to a worker's question.
- **Allow for this task, a kind and a repository** (a force push's: a branch of it). Kept with the task and the run it was given in
  (`taskoks:<task>` in the data), and read by the floor's check and *Ask first*'s where each reason
  is decided: a reason whose kind and repositories are all allowed lets that part through, and every
  other check still reads the line. Checked again once GitHub has answered what the line was read
  by, in case you took it back meanwhile. Its card's own command has a grant as *Allow once*'s; that
  of a card it closed has one too (`taskonce:<session>`), which lets through only what that card
  would have covered, read as the command runs. Either is used up where the command ran in the task,
  by itself or within a longer line, and gone as you take it back; the task's end leaves it.
- **A PR or repository is the worker's own** by Chief of Staff's record of what its tasks opened
  or created: a real `gh pr create` or `gh repo create` run last on its line (the floor's shell
  reader, of the whole line as it starts), and the one URL of its kind the line printed; closing a
  PR deleting its branch also needs GitHub's word that its head is the worker's own branch,
  holding only what that branch holds here (`git merge-base --is-ancestor`), and a repository
  GitHub's word that it was created while that create ran (`createdAt`, two minutes' skew either
  way) by an account gh is signed in with (kept: asked once; until then its default branch waits
  for your OK). On another host than github.com (`GH_HOST`, `gh api --hostname`) none is known.
- **A repository is the worker's own** by that record, or, for one you made, by GitHub's word that
  it has no branch but the worker's own when its push to main is checked (asked once a minute at
  most; when GitHub can't say, the push waits for your OK). Which repository a push goes to is read
  from the remote's URL in git's configuration, as git rewrites it, and as the same line points it
  elsewhere first (`git remote add` or `set-url`, `git config` of a remote's URL or push URL in any
  scope, a URL's rewrite, `-c`; a push to a URL by that URL); one it can't tell (a rewrite, a value
  in a variable, a line that changes a remote and may work elsewhere, but for `cd`s all before its
  first git, each step up to the push joined by `&&`:
  `cd new && git init … && git remote add origin … && git push -u origin main`; a plain `git init`
  in a folder inside another repository, joined so, makes one with none of its remotes) waits for
  your OK, a force push of its own branch there too (one held only for a step not joined so says so,
  and that joined with `&&` it runs: since 0.1.77). So does a push to a default branch, or a force
  push, in a line that may point a remote elsewhere in a way the floor doesn't read: `config` with
  `remote.`, `url.`, `pushurl` or `insteadOf` anywhere in it (its own URL too), or git's `config` or
  `remote` run by `xargs`, `find -exec` or `parallel`, in a shell's `-c` or `eval`, given by
  `env -S`, or in a function or an alias the line defines; or a line whose own words may point git
  elsewhere before the push: `PATH`, `HOME`, `XDG_…` or `GIT_…` set (by `export` and the like too, a
  name the line makes up, `read`, `printf -v`, a reference with `declare -n`, or on the push), git's
  path set by `hash -p`, an upstream set (`git branch -u`, `checkout -t`, `fetch --set-upstream`),
  git beyond its ordinary work (`clone`, `symbolic-ref`, `update-ref`, a rebase that runs commands,
  an `init` that puts its `.git` elsewhere, copies templates or makes it bare), a command whose name
  the line makes up, a `.git` moved, linked or removed (by a pattern, braces or a variable that may
  be one too: `.[g]it`, `.gi{t,}`, `$g`), the checkout itself moved away or removed with `mv`, `rm`
  or `find` (GNU's `gmv` and `grm` too: `mv "$(pwd)" ../old`, `mv api{,.old}`, `mv -t old api`,
  `find … -exec mv`, `find api -delete`), or a folder copied or linked over it. As with a script, an
  inline program isn't read, nor `xargs mv`, `rename` or an archive tool: one that removes what it
  takes (`zip -m`, `7z -sdel`, `tar --remove-files`), or extracts but tar, unzip and the like. What
  a test, a build or another program before the push writes isn't read (since 0.1.77; 0.1.75 and
  0.1.76 held the push for it): as with a script, the OS sandbox contains it. Its card says it waits
  for what runs before it, and the worker is told to run the push in a line of its own, where it's
  judged as any push is. A push of the worker's own branch runs as ever. A push that names no branch
  (or `HEAD`) after the line copies a `.git` into its folder, or a folder or an archive a `.git` may
  come with (`cp -r ../prod/.git .`, `rsync -a ../template/ .`), waits for your OK, its branch not
  known (since 0.1.77; a copy elsewhere, `cp -r src/ build/`, runs).
- **Ask first** (*Ask before changing things* in Settings, yolo off; on by default only for workers
  that read Slack) also holds a force push or a push to a default branch beyond the worker's own (as
  the floor reads them: its branches, its tasks' repositories), a recursive delete of home or root
  (some other names of the home folder aren't read), `sudo` and its kin where the line runs them in
  the ways [Known limits](../SECURITY.md#known-limits) lists (`sh -c 'sudo …'`, `/usr/bin/sudo`,
  `SUDO`, `echo 'sudo …' | sh`, `doas`, `su`, `pkexec`; and code fed to a shell that it can't read,
  in the forms listed there, which may run `sudo`: `cat s.sh | sh`, `sh -c "$(…)"`, `| sh -c sh`,
  `{ exec < s.sh; sh; }`, `bash < /DEV/fd/3`; `… | base64 -d | sh`; and a line it can't read at all;
  other ways, an open class, such as what a launcher or runner it doesn't know starts, a script a
  shell runs from a file, xargs given code, or a shell it doesn't know, may run with no card), a
  download a shell runs (`curl | sh`, `bash <(curl …)`, `sh -c "$(curl …)"`), and GitHub writes but
  closing its own PRs and issues for your OK on a card, file edits outside a worker's folders
  through its agent's edit tool too (that very write, once: Chief of Staff's check, plus Copilot's
  own, a best effort). Yolo has been on by default since 0.1.18, as your own agent sessions usually
  run.
- **Whatever the mode**: the floor holds, a worker stays out of a checkout of yours given to read
  and out of Chief of Staff's private files (as far as a command line can be read), a *Prepared for
  you* step reaches no GitHub, and the Router never asks a worker to skip your card (a deletion or
  a force push it passes on waits for your OK there) nor writes it a command that prints your
  credentials. With the sandbox on, a worker's `git` and `gh` still reach GitHub as you, through
  the sandbox's proxy.

### The sandbox, in detail

The OS sandbox is Copilot's (Seatbelt on macOS, bubblewrap on Linux), set by Chief of Staff; off
by default since 0.1.13, always on for workers that read Slack (on Copilot and Claude Code).

- **Writes**: only the worker's workspace, its checkouts, its own temporary folder (beside
  workers' caches) and the system's, folders under *Also writable in the sandbox*, and workers' own
  package caches: nothing else in your home. A folder you add under *Also writable* can change
  what your own tools run.
- **Reads granted by name**, read-only, beyond what Copilot's profile lets every command read
  (`/usr`'s folders, `/opt/homebrew`, `/Library`…), and nothing of Chief of Staff's own code outside
  a folder they write: toolchains (every folder on your `PATH`, nvm's, pyenv's, SDKMAN's, asdf's,
  mise's and Volta's toolchains, rustup's for a Rust project, JDKs, uv's Pythons and tools, the
  homes `JAVA_HOME`, `GOROOT` and the like name); for workers on your own tasks, the caches they
  read in place (Gradle's dependency cache, Maven's repository and Go's module downloads, read
  through; Playwright's browsers; pre-commit's environments; node-gyp's headers; Yarn's global cache
  and pnpm's store) and what builds need of a private registry, as Copilot's dev-tool access gave
  them (`~/.npmrc`, `~/.yarnrc.yml`, `~/.m2/settings.xml` and `settings-security.xml`, pip's, uv's,
  poetry's and Go's configuration, `~/.netrc`, Cargo's credentials, Gradle's init scripts,
  Bundler's, NuGet's, npm's global `npmrc`, mise's global configuration, whose `[env]` often does:
  they hold registry tokens).
- **Workers that read Slack** have caches of their own in their workspace, shared with no other
  worker. They can't read your caches or the registry and credential files build tools use
  (`~/.npmrc`, `~/.m2/settings.xml`, `~/.gradle/gradle.properties`, `~/.pypirc`, Cargo's
  credentials, pip's and uv's configuration, `~/.netrc`, Docker's `config.json`,
  `~/.git-credentials`, `gh`'s `hosts.yml`, Bundler's, RubyGems', Go's, AWS's, Azure's, gcloud's
  and Kubernetes' configuration, npm's global `npmrc`, also where an environment variable moves
  them); a file created after such a worker started is closed from its next start. Of a toolchain
  they read only what runs (`bin`, `lib`, `libexec`, `share`, `include`; not the folder above a
  `bin` on `PATH`, nor a tool home's caches), and never a node install's `etc/npmrc`, Maven's
  `conf/settings.xml`, Homebrew's `var`, `etc/npmrc` and `etc/gitconfig`, the system's registry
  settings (`pip.conf`, `uv.toml`, `/etc/npmrc`, `/etc/gitconfig`), or a virtualenv's or conda
  environment's `pip.conf`/`condarc`. Of a folder on `PATH` that holds a cache (pnpm's home) they
  read only what isn't cache, and of pnpm's store only the entries its global tools use (at most
  40).
- **Configuration**: no configuration file makes anything writable. Chief of Staff reads only
  your own, in home (never a project's), to find your caches; the variables it sets for workers
  win over a project's configuration (npm, pnpm, pip, uv, NuGet…), and a tool a project points at
  your caches anyway (Yarn's `cacheFolder`, Maven's `.mvn/maven.config`) fails there. Each
  worker's init script (it may name a `GOPROXY` with a token) is in a folder only that worker
  reads, deleted as it closes. No worker can plant code your own builds later run; workers on your
  own tasks do share their caches, so one could plant code another worker then runs, inside its
  sandbox.
- **Chief of Staff's own code** is read-only to every sandboxed worker: its environment (where
  `uvx` or `uv tool install` put it, in uv's cache or not), the Python it runs on, every folder it
  imports from, its `chiefofstaff` command, a source checkout's `pyproject.toml` and `uv.lock`, and
  the uv cache entries its packages come from. A worker you asked to work in place in Chief of
  Staff's own checkout may change what is in it.
- **Links**: Chief of Staff, which runs unsandboxed, never writes through a link a worker made
  where workers write (caches, temporary and own folders): it opens each folder without following
  links and writes by name in it. Checkouts are made in a folder of its own and moved into place
  in one rename; a worktree it removes goes out of reach in one rename before it is deleted.
- **Network**: workers that read Slack reach only GitHub's hosts, and not localhost. Other workers
  may use localhost (servers their tests start, a build daemon) and so reach your local services;
  your Gradle daemons' and Jupyter servers' tokens stay unreadable, and Unix sockets (Docker's)
  stay closed. `git` and `gh` authenticate through Copilot's local proxy, so Copilot workers never
  see your GitHub token (Claude's: see above); `~/.ssh` is unreadable.

### Your checkouts and git

- **A checkout given to read** stays read-only as far as a command line can be read: `cd`,
  subshells, `sh -c`, `eval` and links it makes are followed, and a write whose place can't be
  read, in a line run in your checkout or naming it, is refused too (also `chmod`, `ln`, and git
  that changes config). Code a command runs from its own text or input (`python -c`, a heredoc fed
  to `python -`) is not read; with the sandbox on, it can't write there either. On Windows a line
  is read as PowerShell or cmd reads it (`Set-Location`, script blocks, `cmd /c`, `powershell
  -Command`; paths in any case, with `/` or `\`, `\\?\` or a trailing dot), and anything else run
  in your checkout or naming it (an unknown program or script, a method call such as `.Delete()`)
  is refused.
- **Repository internals** (sandbox on): a worker can't change a repository's hooks or config, its
  submodules' config, or your other worktrees, nor create files git would read in their place
  (`.git/commondir`, a missing `hooks/`, a `config.worktree` where the repository reads one, a
  missing `modules/` where it has submodules). On macOS the sandbox holds a listed path only once
  it exists, so a missing one is denied. On Linux it can't (it would leave an empty folder that
  breaks git), so Chief of Staff looks after each of the worker's turns, as it stops or closes, and
  before it runs git: one that appeared makes the worker wait, with no git run there, until *Use
  it* (in a worktree of Chief of Staff's own, *Keep it removed* moves it aside instead).
- **A replaced `.git`.** The sandbox holds paths, and a folder moved into place brings what it
  holds past them. So Chief of Staff keeps the identity of each `.git` folder a worker's commands
  could replace (your checkout's, when the worker works there itself; `objects`, `objects/info` and
  the worktrees' private folders of each repository it commits to) and compares it before and after
  each turn and before it runs git there; one replaced makes the worker wait until *Use this .git*.
- **Chief of Staff's own git** never reads a git config a worker can write and never looks into the
  files of a submodule in a worker's tree (it reads their commits only, leaves them out of its
  snapshots as the index holds them, and counts one checked out as holding work). It runs no git in
  a repository the worker made itself unless it is one of its checkouts. A clone in a worker's
  folder, and a submodule checked out in a worktree, are read through a git folder of Chief of
  Staff's own in its data folder: objects by hash; HEAD, refs and index copied in as data; a config
  it writes itself (how files are kept on disk, the remote it recorded). Their hooks,
  `info/attributes` and config never apply. Replace refs (`refs/replace/`, which make git read one
  commit as another) are never copied or used (`GIT_NO_REPLACE_OBJECTS`); a reftable's tables are
  copied as data; an index naming a path out of its tree or inside a `.git` is not used (one is made
  from the last commit, and the log says so). Files are read with no filter (a file git-lfs keeps is
  said as not checked; a filter only the repository's own config defines is none), with
  gitattributes' eol and text conversions; no object is fetched and no transport used. A clone's
  `.git` must be a folder (not a `gitdir:` file or a link).
- **In its own worktrees**, Chief of Staff's git leaves submodule paths out where it reads files,
  and pushes or fetches nothing into a submodule, whatever `submodule.recurse` says. A submodule it
  can't read (through a link, an unreadable HEAD), or filtered files that may have changed, keep a
  PR from opening until you say so; a submodule commit staged and not committed keeps it from
  opening.
- **Transports**: every git Chief of Staff runs reaches another repository only through http(s),
  ssh, git or a local path (never a remote helper such as `codecommit::`); from a repository a
  worker can write, not a local path either, and a PR's push from a clone goes only to GitHub's
  address for the repository, made from its owner/name. Its diffs, shows and logs run no external
  diff or textconv program and show a submodule as its commit (`--submodule=short`, whatever your
  `diff.submodule` says).
- **Limits.** What a worker changes is seen at the next look: on Linux, a file it makes there until
  then is read by a git you run meanwhile (yours, or your editor's), and one a command it left
  running makes after its turn is found at the next look; one your own git makes while a worker has
  that repository (`git sparse-checkout set` where worktree config is on) makes the worker wait too.
  A `.git` replaced is likewise found only at the next look, and a change undone within one turn may
  go unseen. A worktree removed and made again under its name (`git worktree remove`, then `add`) is
  not a replaced one (unless it is one handed to a worker, whose commands could do that themselves).
  On a network disk whose identities change by themselves, a worker may wait for nothing. In Chief
  of Staff's own worktrees, a `.gitattributes` a worker writes can still name a filter your own git
  config defines (git-lfs's), which Chief of Staff's git then runs on the worker's files. Treat a
  worker's own folder like a stranger's pull request: running anything there, git included, runs
  what the worker wrote.

### Folder settings, in detail

With the sandbox on (see [Folder settings](#folder-settings-with-the-sandbox-on) for what you
see):

- **What can't change them.** A sandboxed worker's commands can't change those settings in your
  checkout (`.claude`'s settings one by one: its commands, skills and rules stay writable), nor,
  in its own worktree or workspace, the MCP server files Copilot loads by itself mid-session, nor
  anywhere the files their hooks run, nor (macOS) create one there. Its other settings there load
  only as its session starts or resumes, or through one of its tools, both checked first. Edits to
  any of them are refused, whatever their case, sandbox or not. Chief of Staff keeps its copies in
  its own data, never in the folder. Before it updates its branch, a worker checks the update
  touches none of those; one that fails partway is told to put its tree back (Chief of Staff runs
  no git there for this, where a filter or a partial clone's fetch could run what the worker
  wrote).
- **When they are checked.** Before each start and each turn (also one Copilot starts by
  itself), as each tool starts, and as a sub-agent starts, Chief of Staff glances at them (sizes
  and times, no file read). For a sandboxed worker, Copilot asks Chief of Staff before each tool
  (a sub-agent's too), after the folder's own `preToolUse` hooks, and waits; its answer stands
  over their approval (a custom agent or language server the worker put in place is denied before
  it loads). The answer comes within 2 seconds whatever happens (Copilot waits over 5 minutes,
  checked on 1.0.100 and 1.0.112): when Chief of Staff can't look in time, the tool is denied with
  a line saying so; a look that fails as a model round starts stops the worker until its folder can
  be checked. Checks read regular files only (never a FIFO or a device), in threads of their own,
  at most 16 at once (past that a tool is denied: it can't check right now); a look over 15 seconds
  counts as one that can't be checked. On a change it reads them again with plain file reads (no
  git) from the top it recorded (a `.git` made lower down changes nothing), and compares.
- **On a change.** A Copilot worker whose settings differ starts no turn there (one at work is
  stopped, the tool about to run denied); a Codex worker's thread doesn't trust that folder. What
  a server runs is compared too, never waited for: changed, that server is off for the worker from
  its next start (the MCP server isn't started; the tool that would start that language server, or
  run that custom agent by its name, is denied, for a sandboxed worker from the tool after the
  change), said once with *Use these settings*. A file a hook names that isn't there yet is a
  change once made. A turn Copilot starts by itself from its own queue is stopped as it starts.
- **Approving.** Settings byte for byte as the commit the checkout was made from (each git object
  read hashed again, nothing fetched) or as your checkout's trusted copy are yours, also in
  checkouts workers had before Chief of Staff kept copies; any other key, one not known, a key
  twice or a comment still waits. Your word counts only in the held worker's own chat, never from
  Home, Slack or *Send to Chief*, and only for the settings that line showed; *Undo* takes it back
  while nothing changed. A worker in its own worktree that waits 15 minutes hands its task to a new
  worker (what the held folder holds is not carried); one in your own checkout waits for you.
- **Held as far as named.** The files a setting runs are held as far as its commands name them (a
  script, `bash -c`, `cd x && ./y`, `pushd`, `. file`, a hook's `cwd`, a folder's entry point,
  `python -m` and `-c` modules, `node -r`, `BASH_ENV`, `NODE_OPTIONS`). What those files import (a
  module beside a held Python script is imported first) and project code run by a name (`uv run`,
  `npm run`, `npx`) are not; what the parser doesn't follow (a loop, a pipe into a shell, a
  command substitution, inline code, a `PATH` into the project) is never dropped, and the timeline
  says once that such code runs. Skills (`.github/skills/`, `.claude/skills/`, `.agents/skills/`)
  are instructions only: their own MCP servers and hooks never load, and their allowed tools still
  ask Chief of Staff.
- **How Copilot loads them** (seen on 1.0.100 and 1.0.112): hooks, plugins and extensions only as
  a session starts or resumes; a custom agent (1.0.109 and later) or a language server mid-session
  only through a tool; its MCP server files at times by itself, within seconds of a change, not
  every time. It doesn't start an MCP server again once it exited, and a sandboxed worker's
  commands can't signal one.
- **Limits.** Without the sandbox none of this runs (see SECURITY.md's *Folder settings*): a
  worker writes as you, a change is found only as its next tool starts and before its next turn,
  and a server it adds, or a custom agent it adds and calls at once, may run before that. The
  sandbox holds paths, not folders: a worker that moves folders into place can get an MCP server
  started by Copilot outside the sandbox before any check (macOS), or, on Linux, where a path that
  doesn't exist can't be held, by making a new MCP file; a hook's script swapped mid-turn can run
  once, in the worker's sandbox, before the denial. The glance looks 1,000 entries and four folders
  deep per setting; past that, a change is found at the next start or turn. A server's change
  applies from its next start: one running goes on (one in a watch mode runs the worker's edits as
  made), and without the sandbox, a custom agent or language server starting mid-turn after a
  change starts as it is.

### Other coding agents, in detail

- **Claude Code's sandbox** is set from Chief of Staff's policy for a Copilot worker: writes only
  in its folders, protected paths read-only, your service secrets unreadable, the network as
  Settings says. Claude lets a command write the folder it runs in whatever else it says, so a
  folder not the worker's to write (your checkout given to read) is held read-only there. It runs
  only on a Claude version whose check showed a write outside its folder, a read of a protected
  file and a request to a host off the list all failing, with any of your settings that try to
  switch the sandbox off or weaken it in place overridden (Chief of Staff's own settings win).
  Claude merges the lists of its sandbox settings across your settings, a trusted project's and
  managed settings, so a sandboxed worker doesn't start where any of them adds to those lists or
  sets a proxy port, allows edits by an absolute path or adds directories, or, with limited
  network, allows web domains, nor where managed settings weaken it at all. A sandboxed Claude
  worker runs no hooks at all (`disableAllHooks`): Claude runs hooks outside its sandbox (yours, a
  trusted repository's, its skills' and subagents', a plugin's) and can turn off only all of them
  (checked on 2.1.322: managed-only and plugin-only hooks are read from managed settings only).
  Chief of Staff's own checks are not Claude hooks and still run.
- **Ask first on other agents.** Every edit asks Chief of Staff first (Codex's approval, Claude's
  `PreToolUse` hook), wherever it lands, a file move's destination included, and so does every
  command (on Codex, every one none of your Codex rules allows); Claude's commands are read as the
  shell Claude runs them in, where its shell is after a `cd`. Codex's subagents (which could open
  another worker's conversation) are off. A Claude worker's subagents are checked as the worker;
  a cloud agent or a routine (which would run where no check reaches) needs your OK each time and
  is refused to a worker that asks first or has a token limit. Chief of Staff checks once per
  version of each agent, on this machine, without a model, with only an allowlisted environment
  and every connection caught by a proxy of its own on 127.0.0.1, that each kind of action asks
  it; a version that fails runs no worker that asks first (or none, when its edits don't ask).
- **Chief of Staff's own sessions** on Codex run with its commands, image viewing and making,
  goals, its own questions, web search, hooks and plugins off, your MCP servers not started, and
  ChatGPT's apps and subagents off, each read back off before the session is used (its
  `apply_patch` stays, and every patch it tries is refused). On Claude: no built-in tool (`--tools
  ""`), no MCP server but Chief of Staff's (`--strict-mcp-config`), your hooks off, no update, and
  a turn that shows any other tool stops. Every other call still asks Chief of Staff. The profile
  helper (which reads Slack) is like a Slack reader; the messenger asks first on Codex.
- **Claude's folder settings** (`.claude/settings.json`, `.claude/settings.local.json`,
  `.mcp.json`, `.claude/agents/`, with what they run: hooks, `apiKeyHelper`, MCP servers and
  subagents Claude loads as its process starts, and whose hooks and servers it runs outside its
  sandbox) are held, with the sandbox on, as Copilot's are: kept as Chief of Staff hands the folder
  out, read again before each start, each turn (one Claude starts itself too) and each subagent.
  One that differs keeps the worker from starting, and from going to a terminal; a changed MCP
  server is turned off for it instead (`disabledMcpjsonServers`).
- **Codex's `.codex/`** is read when a thread starts or resumes: a rule in it lets commands run
  without asking Chief of Staff, an MCP server runs its command, and its settings reach every
  command's environment. With the sandbox on, each `.codex/` folder Codex would read is compared
  at each start or resume with what Chief of Staff held when it handed the worker that folder
  (kept in its own data, read from the files, never through git); one that differs isn't trusted
  until *Use these settings*. A command can still write there; the check at the next start keeps
  it from loading.
- **Messages from another Claude session** show with the name it gives itself, marked unverified
  (Claude doesn't pass on who sent it, and any process of yours can give any name), never as yours
  or a worker's; they approve nothing and start a turn only if Chief of Staff admits it. Messages
  between Chief of Staff's own workers go through it, with `tell_session`'s limits; one to a
  session that isn't one of them asks you each time.
- **Schedules.** What a Claude worker schedules (`/loop`, a reminder) runs only as a turn Chief
  of Staff admits. Claude brings a session's schedules back when it is resumed, so when its task is
  cancelled or set aside, or the worker closed, Chief of Staff deletes them in Claude too (one short
  turn that may only list and delete them), and *Continue in a terminal* waits until Claude's own
  list shows none.
- **Processes** run under Chief of Staff's supervisor, without its `CHIEFOFSTAFF_*` variables (your
  Slack token among them), and end when Chief of Staff's process goes away, however it stops. The
  supervisor runs isolated (`python -I`, in a folder of Chief of Staff's own), so no Python file of
  a repository runs as it. A Claude worker's MCP servers (their headers and variables) and
  instructions are in files only you can read, named by path on its command line and removed with
  it, in a folder no worker may read (its checks and its sandbox refuse it); Chief of Staff's own
  secrets never reach a file or a command line. Its record of these processes keeps a hash of each
  command line, not the command line.
- **Your agent settings.** Chief of Staff never edits a Codex or Claude settings file and runs
  nothing that does: Codex, and `claude auth status`, only where that agent was set up, so none of
  its files is made; at startup only their version and sign-in commands; Codex refreshes its own
  model cache when Settings starts it. A worker's process never marks a notice as seen. A worktree
  Claude would make in your checkout is refused. Codex's settings folder (`~/.codex`,
  `$CODEX_HOME`) and Claude's (`~/.claude`, `$CLAUDE_CONFIG_DIR`) can't be added to *Also writable
  in the sandbox* while that agent is on: their hooks run outside any sandbox.
- **Sign-in** is each agent's own: Chief of Staff never reads, stores or forwards it (no keychain
  item, no credentials file, no key of its own, no requests of its own), and keeps only how Claude
  is signed in (a plan, a key, a cloud), never who.

### Sign-ins, the page and Send to Chief

- **MCP sign-ins** are kept by the agent, for every later session. Remove one with `copilot`
  (`/mcp`) or in your OS keychain (`copilot-mcp-oauth`). To remote MCP servers, Chief of Staff's
  Copilot sessions name themselves `copilot-cli/chiefofstaff` (their User-Agent): a server that
  keeps connections per app gives them those you made for Copilot. The name is no permission of
  its own: they act as you, as your Copilot CLI does.
- **An MCP tool's error** becomes a connection card only for a failed call of a tool whose server
  the backend names (never one its text names), and only for a narrow authorization-required
  message. Its text and link show as plain text; the link only as a normalized http(s) address
  (one with credentials, another scheme or hidden characters leaves it an ordinary error),
  labelled *Link supplied by <server>* unless it is one of the server's own addresses. Nothing
  opens it but your click.
- **Your Slack token** is kept in the OS keychain and never given to any agent: Slack's read tools
  are Chief of Staff's own, calling Slack from its own process. Agents' Slack write tools are
  refused; only Chief of Staff sends.
- **The web page** answers only requests addressed to `127.0.0.1` or `localhost` (a page on
  another name that resolves there is refused). The launch key is new at each start; the page keeps
  it in its own storage and sends it in a header with every request, or in the address only for the
  event stream, where a browser can't send a header and which is never shown or opened. Images and
  files you attached are fetched with the header and shown from the page's own addresses, so no
  link, copied address or history entry carries the key; the server accepts it in no other address.
  It is never a cookie: a browser would send a cookie for `127.0.0.1` to every server on it.
- **Send to Chief's socket** (`send/socket` in the data directory) is open only while the setting
  is on and Chief of Staff runs; turning it off closes it and removes the file. No network port,
  and no web page can reach a Unix socket (a request with an `Origin` is refused anyway). It opens
  only when the data directory and every folder above it are owned by you or root and writable by
  no one else (no group or other write bit, no macOS access control list letting others write), in
  a `send/` folder of yours (`0700`, its access control list removed), the socket `0600`. It
  removes only a socket of yours left by a Chief of Staff that stopped; anything else there is left
  alone, and Settings says why the socket stays closed. Each connection's user id is checked
  before anything is read, and another user's is closed. The command checks the same folders, that
  the socket is yours and that the process answering runs as you, before it writes a byte
  (*Something other than your Chief of Staff is at …: nothing was sent*). Two routes, `POST
  /v1/send` and `POST /v1/hello`; one request a connection, at most 64 KB, read within 5 seconds.
  The note is wrapped as yours (`from="owner"`); a link, its title and text as `from="capture"
  trust="untrusted"`, escaped by Chief of Staff (a client can't send envelope text). A link to this
  computer (`127.0.0.1`, `localhost`, `::1`) loses its query and fragment; on Home what was passed
  along shows in a code block, never as formatting or a link. There is no key, on purpose: any
  program able to read a key file runs as you and could connect anyway. With yolo on and the
  sandbox off (the defaults), text sent along that persuades a worker reaches what your account
  can; curl and other HTTP clients don't check who answers at the socket.

<a id="prepared-for-you-in-detail"></a>

### Pull requests, in detail

- **The preparing turn's profile**: the sandbox on whatever Settings say (workers' own caches and
  your toolchains read-only), no credential proxy for `git` or `gh`, GitHub's hosts blocked, the
  network only for its project's registries, this computer's own servers (as in a sandboxed
  worker), your credentials and keys unreadable (your git configuration
  readable, as git needs it), no MCP servers or Slack, and only file, shell and its own result
  tools. Its instructions, CI logs and review comments are data in a folder it reads; nothing it
  writes is published by it. The check before the first fix on a Copilot version runs a push,
  `gh`, `curl` and raw sockets to GitHub by name and by address, a read of gh's credentials and a
  cross-session tool (all expected to fail), and an install from PyPI and a commit in its worktree
  (expected to work).
- **Its network**: only the hosts its project downloads from, by the files it has (npm's and
  yarn's registries, PyPI and its files host, Go's module proxy, checksum database and the storage
  host the proxy sends large downloads to, crates.io's index and downloads but not its API,
  RubyGems, Maven Central and Gradle's), any listed by an earlier version's Settings, and never
  GitHub's; and this computer's own servers (not for a worker that reads Slack).
- **Its git** is its own: for that turn, the worktree points at a git folder of the step's own
  (its HEAD, index and refs, its new objects; the repository's history borrowed read-only through
  alternates). The repository the worktree shares with your checkout is read-only to its
  commands, so none can move or delete a branch, a tag or an object there. Once its commands end,
  Chief of Staff (outside any sandbox) puts the worktree's `.git` back, takes the step's commit in
  with its own git (each object checked as it is stored; nothing else the step wrote is read), and,
  in the worker's own worktree, moves the worker's branch to it only from the commit the step began
  at. A stop mid-step, a restart or `--prepare-downgrade` puts the worktree back too.
- **Publishing**: the plan's operations are journaled before any is sent, in order, one writer per
  account, within GitHub's limits. A push is exactly the checked commit, to the PR's own branch,
  leased on the commit the plan was made on, with hooks off; Chief of Staff's git pushes it through
  the worktree's repository as it recorded it, never through what the worktree's `.git` says now,
  and makes no copy of a clone a worker made. Replies are the text you saw or edited (or, *Fully
  automatic*, as written, checked to read like you), never with an AI line. Each is
  checked against the plan and again just before it goes, after every wait. After a stop mid-send,
  each is read back on GitHub (as your account's only, posted since it began to go out, with
  exactly its text; left unknown when two could be it) and never sent twice. Branches that are
  protected, require signed commits or have rules a push might not meet are left to you.
- **Merge when ready** uses `gh pr merge --match-head-commit` with that exact commit, every
  condition read again just before; for a PR in a stack on GitHub, GitHub's asynchronous merge
  with that commit as its `sha`, direct, never bypassing rules.
- **Only Copilot workers** prepare fixes: Chief of Staff's translation of the step's limits to
  Claude's sandbox (its network closed but for the listed hosts, GitHub's denied, nothing asked
  about) refuses to run on macOS rather than run without the keychain held, and a worker on another
  agent is never opened in a step's place.
- **Limits**: the check runs your installed Copilot's sandbox on this computer and trusts it as the
  worker sandbox is trusted. The hosts a fix can reach take writes from anyone with an account or
  link of their own (an npm, yarn or RubyGems publish, a Gradle plugin, an upload to a link someone
  signed on Go's storage host; Go's proxy fetches any module path it is asked for, and data can
  ride in the path), so code that means to can carry the checkout's contents out through them, by
  its author's account, never yours.

### Share links, in detail

- **What is marked.** Each private-looking value is marked whole, so *Remove* takes it out whole:
  a private key from its `BEGIN` line to its `END` (or the end of its body), an AWS key id with the
  secret beside it, a link's `user:password@` whatever its scheme (`postgres://`, `redis://`…), and
  a value given by a name that says it is one (`DB_PASSWORD=`, `JWT_SECRET=`, `"password": "…"`,
  `client_secret:`). A value cut short where its text was cut (a title cut to its length, a command
  at 200 characters) is marked too: a known token's start up to the cut (`ghp_`, `xoxp-`, `sk-`,
  `AKIA`…), a link's password, a quoted value before its end. The share's own cuts (a title at 300
  characters, a PR's at 200, the result at 40,000) never cut through a value. The server scans
  again and refuses if the card changed since the preview. Shared by allow-list: title, result,
  checks and criteria, change counts, the commit it is about, its PRs and warnings; never the
  conversation, the changes, cost, branches or paths. The HTML file is named for the card as
  shared.
- **New links (format 2):** both forms carry the same `#2.` fragment: unpadded base64url of a
  zlib-compressed UTF-8 JSON card. The data URL embeds a fixed viewer; Home matches the exact
  container without evaluating it. Reports with Markdown tables get a table viewer; other
  reports keep the compact original. The loopback viewer is static, read-only and needs no
  token. Once open, neither fetches anything. At most 30,000 characters per link and 64 KiB
  uncompressed; larger snapshots are file only. Truncated streams, trailing bytes, unrelated
  data URLs and invalid payloads are rejected. There is no authentication of the sender.
  Already-issued data URLs keep their original display. To save a new table report on 0.1.65,
  use its **Link for Chief of Staff**, or open the offline link in a browser and choose **Open
  Home to save a copy**. Pasting the new table viewer's whole data URL into 0.1.65 Home won't work.
- **Legacy gist links (format 1)** hold only ciphertext: AES-256-GCM with a fresh key, bound to
  your GitHub user id, at most 64 KiB, with the expiry inside. GitHub sees the gist's id, its size
  and who fetched it, never the card.
- **The legacy viewer** (`site/`, served on GitHub Pages) is a static page: it fetches the gist from
  GitHub's API and decrypts it in the browser, under a Content-Security-Policy that allows its own
  scripts and GitHub's API only, with Trusted Types, no cookies, storage, analytics or third-party
  code, and no card drawn inside another page's frame. Who shared it is GitHub's owner of the
  gist, never what the card says.
- **Ending legacy links.** At expiry Chief of Staff deletes the gist (at its next start if off), and an
  expired link opens nowhere even while its gist exists. A link a stop cut short while it was being
  made is looked for on GitHub by its share id at the next start, and every few minutes until
  GitHub answers, and its gist deleted; a request to GitHub under way ends with Chief of Staff. A
  downloaded HTML file has no script and can't expire or be revoked.
- **Opening one here**: a link pasted alone on Home is opened by Chief of Staff itself, never sent
  to the Router or a session. It decodes the card locally (for a legacy link, it reads the gist
  without signing in), checks it and keeps a copy of the card, never the link
  or its key. The copy is someone else's words: it starts no turn, and *Start a task from this*
  gives it to the Router after your own words, fenced and marked `trust="untrusted"`. A shared card
  has no *Share…*; sharing a task started from one says so first.

### Your data and updates, in detail

- **Update and restart** runs only on your click in the page (no tool, Slack or Send to Chief
  reaches it): it runs `uvx` or `uv tool upgrade` for Chief of Staff alone, then starts the new
  version in its own process, which keeps the private link's token (in that process's environment,
  as its own variable, never a worker's). The update check reads
  `pypi.org/pypi/chiefofstaff/json`, a plain request.
- **Learning** stores only your own words (Slack messages you sent, your PR reviews and review
  comments, commit messages, what you asked your own Copilot sessions); others' messages are not
  kept, and the learning worker has no tools but its own (no shell, files or web).
- **Checks learned from mistakes** run only in a sandbox: no network, no writes outside a scratch
  folder, no reads in your home other than the repository. Proposed checks run on the proven
  versions (git commits under `refs/chiefofstaff/`, never pushed) before you see them; afterwards
  only checks you approved run.

### Other limits

- A worker in a shared project folder (not isolated in a worktree) writes to that folder itself.
- MCP servers run as they do for your own sessions (yours, your company's, your plugins', and in
  a repository you trust, the repository's own); a worker can use any server its agent offers, and
  the write tools of any but GitHub's act as you without asking, *Ask first* or not. A worktree of
  a repository you trust in Copilot is added to Copilot's trusted folders.
- *Watch for you* can use every MCP server of its agent, including ones that can send: give it a
  way to reach you that can message only you, if you can.
- Workers that don't read Slack can search Copilot's record of your past sessions, as your own
  sessions can. The Router, the Slack session and workers that read Slack are not recorded there
  (since 0.1.13), so Slack messages don't reach workers that way.
- In a delegated Slack thread, who wrote what is read from Slack's own fields (its Web API's JSON,
  or its MCP server's lines), never from a message's text: a listing whose lines were made to look
  like Slack's is not taken for yours, and a reaction is never read from text that imitates one.
- On macOS, a command that detaches itself before Chief of Staff's supervisor sees it can outlive
  a stopped worker, as with Copilot workers.

## Daily summary and your profile

At the configured time (default 09:00) the Router posts one summary: what finished (your tasks,
not Chief of Staff's helpers' nor those cancelled since), what waits for you (results to accept,
as *Needs you* shows them; a report that only informs is not one), how much was handled for you
(what [Handled for you](#your-ok-and-handled-for-you) lists for that day, less what you undid),
how many tasks are running, and credits used. Quiet days post nothing.

**Build from my work** (Settings → *You* → *Your profile*) starts a worker that distills a short
profile from your projects, GitHub activity, recent Copilot sessions and, with Slack, how you
write. It arrives as a card under *Needs you*: correct anything, then *Use this profile*; sessions
use it only then. Your edits to Slack drafts also teach the Slack session your style.

## Settings and environment variables

Most settings are in the UI. Environment variables for tuning and tests:

| Variable | Default | Meaning |
| --- | --- | --- |
| `CHIEFOFSTAFF_SLACK_USER_TOKEN` | | Slack user token instead of the keychain |
| `CHIEFOFSTAFF_SLACK_MCP_URL` | Slack's | Another Slack MCP endpoint (tests) |
| `CHIEFOFSTAFF_SLACK_CHANNELS` | | Watch only these Slack channels (IDs, comma apart): wins over Settings |
| `CHIEFOFSTAFF_EVENT_DEBOUNCE` | `2` | Seconds events for the Router wait to batch |
| `CHIEFOFSTAFF_ROUTER_CONTEXT` | `150000` | Router context (tokens) at which a fresh Router takes over |
| `CHIEFOFSTAFF_QUESTION_TTL` | `7200` | Seconds before an unanswered question between sessions expires |
| `CHIEFOFSTAFF_REQUEST_TIMEOUT` | `3600` | Seconds a session waits on a card for you (a worker's question then stays under *Needs you*) |
| `CHIEFOFSTAFF_READ_SETTLE_MINUTES` | `10` | Minutes after you last had a report only open before it is accepted for you |
| `CHIEFOFSTAFF_WATCHDOG_INTERVAL`, `_STALL`, `_LONG`, `_COOLDOWN` | `60`, `900`, `2700`, `600` | Watchdog timing (seconds) |
| `CHIEFOFSTAFF_STOP_STEP`, `CHIEFOFSTAFF_STOP_SECONDS`, `CHIEFOFSTAFF_STOP_AGENTS`, `CHIEFOFSTAFF_EXIT_GRACE` | `5`, `15`, `15`, `15` | A stop's deadlines (seconds): each part's, all parts' together, the agents' together, and the grace after which whatever still runs is ended and it exits |
| `CHIEFOFSTAFF_MIN_FREE_MEMORY` | `10` | New worker turns wait while less memory than this (percent) is free; `0` turns it off |
| `CHIEFOFSTAFF_RELEASE_IDLE_MINUTES` | `10` | A quiet worker lets go of its Copilot session after this long |
| `CHIEFOFSTAFF_DISK_WARNING_GB`, `_WARNING_PERCENT` | `30`, `5` | Below this much free space (whichever is more) the disk is low: an alert |
| `CHIEFOFSTAFF_DISK_CRITICAL_GB`, `_CRITICAL_PERCENT` | `10`, `2` | Below this, new worker turns wait for space |
| `CHIEFOFSTAFF_UPDATE_CHECK` | | `0`: never read PyPI for a newer release (tests), whatever Settings says |
| `CHIEFOFSTAFF_AGENT_DIRS` | | Folders (`:` apart) to look in for an agent's CLI beside the PATH, instead of where installers put one (`~/.local/bin`, npm's and nvm's folders, Homebrew's…); empty: the PATH only (tests) |

Chief of Staff removes its own `CHIEFOFSTAFF_*` variables from the environment its agents and
their commands run in.

## Installing and running

You need macOS, Linux or Windows (experimental), Python 3.11+, git,
[uv](https://docs.astral.sh/uv/getting-started/installation/) (or pipx) and one coding agent,
signed in: the [GitHub Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli), the
[Codex CLI](https://developers.openai.com/codex/cli) or
[Claude Code](https://docs.claude.com/en/docs/claude-code) (Codex and Claude Code on macOS and
Linux; on Windows, Copilot for now). It runs on whichever is ready (Copilot, then Codex, then
Claude Code), and every session can run on any of them (Settings → Agents & models).

- **Starting.** Your browser opens it through a private link printed in the terminal (keep it to
  yourself). Ctrl+C stops it; sessions pick up where they left off. A stop ends within about 45
  seconds whatever hangs: each part of Chief of Staff gets a few seconds, one that doesn't stop is
  named in the log and left behind, and every agent's processes are ended; a second Ctrl+C (or
  SIGTERM) ends it at once. A stop ended that way says why and exits with status 3, never 0.
  Options: `--port`, `--data-dir`, `--no-browser`, `--demo`.
- **Data** stays in `~/Library/Application Support/chiefofstaff` (macOS),
  `~/.local/share/chiefofstaff` (Linux) or `%LOCALAPPDATA%\chiefofstaff\chiefofstaff` (Windows;
  with a Python from the Store app, under that Python's `%LOCALAPPDATA%\Packages\...\LocalCache`).
  The `Data:` line at startup says where.
- **Without installing**: `uvx chiefofstaff@latest` (plain `uvx chiefofstaff` runs whatever uv
  cached first). Each new version leaves an environment in uv's cache: `uv cache prune` removes
  unused ones; never run `uv cache clean` while Chief of Staff runs.
- **Optional sign-ins.** GitHub: `gh auth login` with every account you use. Slack: a user token
  in Settings (see [Slack](#slack)), or a Slack tool your agent already has. Other services: a
  sign-in card appears when a worker needs one, and one card when an MCP tool says an account must
  be connected.

**On Windows** (experimental), Send to Chief, the sandbox, sandboxed checks and Storage's folder
sizes (measured with `du`) are unavailable, and workers can reach what your Windows account can.
A new data directory and the launch link in it are made readable only by you (and SYSTEM and
Administrators); a `--data-dir` that already exists keeps its own access list, so check it.
Storage can't see programs running as administrator in a worker's folder: close those before
closing the worker. Git can hit path length limits in deep folders; use a shorter project or data
directory then. To start a source checkout after `uv sync --extra dev`:

```powershell
.\.venv\Scripts\python.exe -m chiefofstaff
```

## Updating

When a newer release is out, one quiet line at the bottom of the sidebar says so. Started with
`uvx`, installed with `uv tool` or pipx, or with pip in a virtual environment of its own, **Update
and restart** does the rest:

- it waits for running turns to end (the line says which, *Restarting after the Router's turn
  ends…*; two minutes at most, after which a turn goes on after the restart; a worker waiting for
  your answer doesn't count; *Cancel* stops waiting);
- it gets the new version (`uvx chiefofstaff@<version>`, `uv tool upgrade 'chiefofstaff==<version>'`,
  `pipx upgrade chiefofstaff`, or that environment's `uv pip` or `pip install --upgrade`), stops as on
  Ctrl+C and starts again in its place: same terminal, port and private link;
- for a uv tool installed with an exact package pin, uv cannot upgrade past that pin. Chief of
  Staff asks uv to reinstall at the displayed version with the same extras, additional registry
  requirements and constraints. A custom recipe it cannot preserve is left alone; repeat the
  original install command, changing only the Chief of Staff version;
- the page reloads, every session goes on as after any restart, and Home says it updated (or why
  not: it then runs the version it had).

Installed into a system's Python, or on Windows, the line gives the command to run. It reads its
own PyPI page at most once a day, sending nothing about you; *Say when a newer Chief of Staff is
out* (Settings → General → More) turns that off. When Copilot can't start at all, the error gives
the command that updates Chief of Staff. If an older pinned release just restarts without updating,
see the [one-time recovery for a plain uv install](guide.md#troubleshooting).

**A restart loses no message.** A session at work when Chief of Staff (or its agent) stops or
crashes is given again, once, what that turn was given and didn't finish, as soon as its agent has
it open again (your message to the Router, the Router's to a worker, a report), with one line in
its chat (*Chief of Staff restarted; asked the session to continue.*); what the agent's own record
shows it finished is not given again. Until then it says *Reconnecting to Codex…* (or its agent),
never *Thinking…*; a slow reconnect is retried by itself with growing waits, and *Retry* tries at
once. A worker's *Stop: don't go on* (**⋯**) lets it rest instead.

**Offline, a message waits.** When the Router's agent can't reach its servers at all (the network
or its proxy down), its chat says so in one line (*Couldn't reach Copilot: your message is kept and
goes out once the connection is back.*, with *Retry*), never an error: your message waits
(*Waiting to be sent*), with what you write meanwhile, and goes out by itself once the connection
is back (looked at every 15 seconds, and tried again after 5 minutes regardless). The line then
says *Connection back: your message went out.*

**An agent that stops answering is started again.** Codex and Claude Code run each session in a
process of their own. One that says nothing of a turn for 30 seconds, or leaves a request
unanswered for 15, is asked whether it answers at all (twice, 5 seconds each); if not, its process
is ended and the session goes on in a new one (*Codex stopped answering; restarting it…*). Twice
within two minutes, the session fails instead, with why. A new Codex worker whose start Codex
doesn't answer within a minute is started once more, in a new process; unanswered again, it fails
(*Codex didn't answer in time, twice. Try again in a minute.*). *Stop* on a hung agent acts within
seconds and the next message starts it again. An agent quiet in a long command answers and is left
alone. Copilot is watched the same way since 0.1.59.

**Copilot versions.** Your Copilot CLI updates itself, and the Copilot SDK Chief of Staff is built
on can lag behind. Chief of Staff tells which protocol your CLI speaks before starting it and runs
it when it can (protocol 4, Copilot 1.0.113 and later, through a small adapter). For a CLI newer
still it runs Copilot 1.0.112 instead, with the same sign-in, settings and sessions, set up ahead
in the background (a download of about 100 MB, about 180 MB on disk, once); offline, the newest
Copilot on your machine that it speaks. A line under the status says so while your own CLI isn't
the one running. These runtimes are kept in `~/Library/Caches/github-copilot-sdk` (macOS) or
`~/.cache/github-copilot-sdk` (Linux), which other programs built on Copilot's SDK share. Once its
own is set up, Chief of Staff deletes old versions it downloaded itself, in the background: never
the one it uses or the one before it, the SDK's own default version, one another program put
there, or one running (nor any while it can't tell what runs). Storage counts them.

## Data

Everything stays on your machine, in the data directory (`--data-dir`, default per
`platformdirs`, e.g. `~/Library/Application Support/chiefofstaff`): a SQLite database with
sessions, tasks and timelines, workspaces under `work/` and, while Send to Chief is on, its socket
in `send/`. Conversations are stored by their agent: Copilot's in `~/.copilot/session-state`
(each a real Copilot session: `copilot --resume <id>` works once Chief of Staff has let go of it);
Codex's and Claude Code's where those agents keep them. Any worker's **⋯** → *Continue in a
terminal* lets go of it and gives the command.

- A database it can't use (damaged, held by another program, not writable, or emptied to 0 bytes
  in a folder of earlier runs) ends its start with one line naming the file and what to do; it is
  never replaced by a new, empty one.
- A worker's Copilot session can grow very large over weeks (hundreds of MB). What it received is
  read from its own log, never asked of Copilot whole. Should Copilot stop answering after
  reopening one, Chief of Staff starts a new Copilot by itself and the other workers go on; that
  worker isn't reopened again: its task says *Waiting for you: its Copilot session is too large to
  reopen here*, with *Start a fresh worker with its context*.
- The page opens even while Copilot is slow to start (you can ask once it is connected), and
  stopping never waits on Copilot for more than a few seconds.
