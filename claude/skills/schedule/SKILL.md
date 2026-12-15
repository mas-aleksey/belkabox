---
name: schedule
description: Run prompts on a schedule inside this sandbox — add, change, pause or remove a scheduled prompt in /data/schedule.json, and check how the last run went. Use on "/schedule", "run this every day at 9", "schedule a prompt", "what is scheduled", "pause the <name> job", their Russian equivalents ("запускай каждый день в 9", "поставь на расписание", "по расписанию", "что в расписании", "выключи задачу <имя>", "убери из расписания").
allowed-tools: Read, Edit, Write, Bash
---

# schedule — prompts on a timer

The bot reads `/data/schedule.json` once a minute and starts each due job as a new
session in this sandbox. An edit takes effect within a minute, no restart. The web
panel shows the same file in the drawer tab «расписание»: next and last run, a link to
the session, ▶ to run now and ⏻ to toggle.

## Format

A JSON list. Only `name`, `prompt` and `cron` or `hook` are required.

```json
[
  {"name": "digest", "cron": "0 9 * * 1-5", "prompt": "/porto-digest",
   "project": "/projects/app", "model": "sonnet", "effort": "low",
   "tools": ["Skill", "Bash", "Read"], "enabled": true}
]
```

| Field | Meaning |
| --- | --- |
| `name` | Latin letters, digits and `-`, up to 40 chars, unique |
| `cron` | 5 fields: minute hour day month weekday. Numbers, `*`, `a-b`, `a,b`, `*/n`. No names like `mon` |
| `prompt` | What the session gets as its first message. A skill call like `/digest` works |
| `project` | Working directory: a path, a project name, or a path under `/projects` like `tasks/<name>`. A task folder (`TASKS_DIR/<name>`) runs in a one-off container with its own `.claude/settings.json`. Default — the first project |
| `model`, `effort` | As in the panel. Default — the CLI's own |
| `tools` | Omitted — everything, as usual. `[]` — no tools at all. A list — only those. Any `mcp__…` name keeps all MCP servers |
| `deny` | Rules denied in the scheduled run only, e.g. `["Bash(python3 check.py send:*)"]`. They beat the folder's allow list. A reply in the topic continues without them |
| `enabled` | `false` pauses the job without deleting it |
| `mode` | `dontAsk` or `bypassPermissions`. Default: `dontAsk` for a task folder, `bypassPermissions` otherwise |
| `check` | Shell command run before the job. Empty output — the job is skipped without the model. Output is appended to the prompt. Non-zero exit — an error in history. A failed run keeps the output and hands it to the next run, up to 3 runs, then sends it in the notification as is |
| `notify` | `true` — the last message of the conversation goes to Telegram with a panel link: to the job's topic in the `TG_NOTIFY_CHAT` group, where any message continues the conversation, or else to the first id of `TG_ALLOWED_USER_ID`. A last message of `-` stays silent |
| `hook` | Wake the job by a signal `POST /hook/<name>` with `Authorization: Bearer $HOOK_TOKEN`: `true` — any hour, `"8-21"` — only these hours, other signals are dropped. Without `cron` the job runs on signals only. The signal carries no data: `check` finds what is new. Signals within 20 s and during a run merge into one run |
| `cards` | Rights on the sandbox task board: `{"to": [...], "gate": true, "pool": "<name>"}`. See «Task board» |

Time is the container's local time (`TZ`). If both day-of-month and weekday are set, either
one matches, as in cron.

## Rules

- Read the file before editing and keep the other jobs as they are. It may not exist yet:
  then create it with a one-element list.
- Give a job the smallest `tools` it needs. A job that reads untrusted text (mail, chats,
  web) and has `Bash` is a prompt-injection target with no human watching.
- No catch-up: a minute missed while the bot was down is skipped. A job still running when
  its next minute comes is skipped too, not queued.
- The result lives in the session only. Nothing is sent anywhere unless the prompt does it.

## Task board

One board per sandbox: cards that jobs and the human give each other. A job uses the
`card` command during its run and in `check`. The human uses the «доска» tab in the panel
and the «доска» topic in Telegram.

Rights are the `cards` field of the job's row:

- `to` — whom the job may give cards to: job names, pool names, `я` (the human). No field —
  nobody. Any job still works the cards given to it.
- `gate: true` — the job's cards wait for the human's «да» (status `new`). Set it on a job
  that reads untrusted text and hands work on.
- `pool` — the job is a member of a shared queue. A card given to the pool goes to the
  first free member, never to two. A pool name must not match a job name.

Statuses: `new` waits for «да», `todo` is queued, `doing` or a status of your own
(`review`, lowercase Latin) is in work, `wait` waits for another card, the human or the
job's own condition, `done` and `drop` are closed.

```
card [list]                    my cards, and my pool's queue
card show #12                  a card with its text and history
card add WHOM "title" [text|-] [--key K] [--after #12|K]
card ask WHOM #12 "question"   a question as a card; #12 waits for its answer
card wait #12 "why" [--on #13|я]   no --on: the job's own condition
card back #12 [note]           stop waiting, carry on
card move #12 STATUS
card note #12 text
card link #12 k=v ...
card done #12 [result]
card drop #12 [why]
```

- A task-folder job runs `card` through `Bash`: the row's `tools` include `"Bash"` and
  the folder's allow list has `Bash(card:*)`. A job that keeps `tools: []` because its
  folder allows a send command gives cards from `check` instead: `CARD_DIR` is set there
  too. Or the row gets `"tools": ["Bash"]` and `deny` with the send command: the run gives
  cards itself, and sends only after «да».
- The bot applies the actions after `check` and after the run. A new card has no number
  until then: tie two new cards together with `--key` and `--after`. A refused action
  comes back in the next run's prompt.
- `--after` makes the card wait until the base is closed: `card list` shows «после #12».
  A key is free again once its card is closed.
- What changed on the board for the job is appended to its prompt, like `check` output:
  a card for it, an answer to its question, the result of a card it gave. A job with
  `check` runs when either has something.
- The owner moves and closes a card. The author may drop it until it is taken. The human
  may do anything.
- `wait` without `--on` is lifted by the job itself: its `check` runs `card back` once the
  condition holds.
- After 5 hand-offs in a row without the human, a card goes to `new`.
- A job with `hook` is woken when a card arrives. Without it, the card waits for the next
  scheduled run.
- Jobs of one task folder share `state/` and can act for each other. A job in the bot
  can act for any job in the bot.

## Task folders

A job that reads untrusted text (mail, chats, web pages) belongs in a task folder, not in
the bot. Each run of a task is a one-off container: a tricked model there reaches the
task's own keys, not the sandbox, its repositories or the other tasks.

The folder is `$TASKS_DIR/<name>` (usually `/projects/tasks/<name>`), and the row points
at it: `"project": "tasks/<name>"`. The name is lowercase Latin, digits, `-` and `_`, up to
40 chars, `[a-z0-9][a-z0-9_-]{0,39}`. Anything else, or `bin`, runs in the bot as a plain
project. `TASKS_DIR` empty — this sandbox has no tasks; ask the human.

```
tasks/
  .gitignore              .env and state/
  bin/                    scripts shared by all tasks, mounted read-only at /opt/tasks/bin
  <name>/
    CLAUDE.md             what to do, what is allowed without the human, when to ask
    .claude/settings.json dontAsk and the allow list
    check.py              the check, if the job has one
    .env                  this task's keys only, not in git
    state/                the only writable place: cursors, seen ids, notes; not in git
```

What the container has:

- its own folder read-only, `state/` writable, `bin/` read-only;
- its own transcripts, so the panel shows its runs and a reply continues the conversation;
- environment: only the model key of the sandbox and the variables of the folder's `.env`;
- no global `CLAUDE.md`, no skills, no `/data`, no repositories, no other task;
- the network of the sandbox's docker daemon. A VPN of the sandbox is not there.

`check` runs in the same container with the same keys, as `sh -c`, from the folder.

### `.claude/settings.json`

Passed with `--settings`, `dontAsk`: anything not allowed is refused, nobody is asked.
Absolute paths start with `//`.

```json
{
  "permissions": {
    "defaultMode": "dontAsk",
    "allow": [
      "Read(//projects/tasks/<name>/**)",
      "Edit(//projects/tasks/<name>/state/**)",
      "Write(//projects/tasks/<name>/state/**)",
      "Bash(python3 check.py send:*)",
      "Bash(card:*)"
    ],
    "deny": ["Read(//projects/tasks/<name>/.env)"]
  }
}
```

- Never plain `Bash`: it runs any code, and the rules stop holding. Allow exact commands
  of the task's own scripts.
- A script takes no free path or URL. Allowing such a script allows everything it can
  reach.
- `WebFetch` and a browser can send data anywhere. A task that sees private data gets
  none, or `WebFetch(domain:…)` for named sites.
- Of the three — reads untrusted text, sees private data, acts outside — a task gets two.
  When it needs all three, the key takes the third away: a mail key that only drafts.

### Modes

| Where the run starts | Mode | Folder |
| --- | --- | --- |
| Schedule, hook, a reply in the job's topic | `dontAsk` | read-only, `state/` writable |
| A message in the panel | `edit`: rules of the folder plus `*.md` in its root | writable |
| Row with `"mode": "bypassPermissions"` | learning, everything allowed | writable |

The model is told its rights in the system prompt. A refusal it cannot get around ends
the run with a question to the human, not a guess.

### Creating a task

1. Folder, `CLAUDE.md`, `.claude/settings.json` as above, empty `state/`. If `tasks/` is
   in git, `.env` and `state/` go to its `.gitignore`.
2. Keys into the folder's `.env`, the narrowest the service gives. Never a copy of the
   bot's own keys.
3. The row with `"project": "tasks/<name>"`. No `mode`: `dontAsk` is the default.
4. Files created from here are root's: `chown` them to the owner of `tasks/`.
5. Run the check once by hand from the folder:
   `set -a; . ./.env; set +a; python3 check.py`. The bot's network is wider than the
   container's: a source behind the sandbox VPN works here and fails in the task.
6. The first real run (▶ in the panel) only when the human asks. A refusal shows in the
   conversation; add the missing rule.

The `new-job` skill builds the whole job — check, prompt, approval — on top of this.

## Check after editing

The bot validates the file the same way the tab does. A broken file keeps the previous
good version running; a broken job disables only itself.

```bash
curl -s localhost:$WEB_PORT/api/cron | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("file error:", d["error"])
for j in d["jobs"]:
    print(j["name"], j["cron"], "on" if j["enabled"] else "off", j["error"] or "", j["last"])'
```

Fix every `error` before telling the user it is done. Run a job now:

```bash
curl -s -X POST localhost:$WEB_PORT/api/cron/run -H 'Content-Type: application/json' \
  -d '{"name": "digest"}'
```
