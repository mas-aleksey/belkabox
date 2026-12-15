# BelkaBox

Claude Code in a Telegram chat, one container per project. Run it on a home server,
message it from a phone, and it works in that project's repositories — same sessions,
same skills, same context you would get in a terminal.

Long-polling, so no public URL and no webhook. Access is an allowlist of Telegram
user ids — everyone else is ignored.

## What it does

| Command | |
| --- | --- |
| `/status` | current project, model, session, auth state, subscription limits |
| `/web` | link to this instance's browser workspace |
| `/projects`, `/cd <name>` | list projects as buttons, switch between them |
| `/clone <git-url> [name]` | clone a repository into the projects directory |
| `/sessions`, `/new` | switch to a recent session, or start a fresh one |
| `/model [alias\|id]` | show or change the model |
| `/cancel` | kill the running invocation and drop whatever is queued behind it |
| `/mcp`, `/plugin` | MCP servers and plugins, passed through to the CLI |
| `/login`, `/logout` | authenticate against a Claude subscription |

Claude's markdown answers are rendered as Telegram HTML — tables included, which
is most of what makes a phone-sized answer readable.

Plain text is a prompt. Text prefixed with `!` becomes a Claude slash command
(`!refine x` → `/refine x`), because Telegram keeps `/` for its own autocomplete.

A prompt sent while that chat, topic or browser pane is busy is queued, not refused:
it waits its turn and starts on its own when the previous run finishes. The queue
lives in the bot process, so a restart drops it.

Background work is carried to the end. A run that leaves a background shell command or
a background subagent behind keeps its `claude` process alive instead of exiting on the
first result: the task finishes, Claude picks the notification up on its own and sends
the answer as a second message. Without it the process exits with the turn and takes the
task with it, which is what `-p "prompt"` does — the promise to report back never
arrives. The run ends when nothing is pending; a task that hangs holds the slot until
`/cancel`, same as any other run that will not finish.

Photos and documents are saved under `/data/inbox` and their path is appended to the
prompt, so a caption and its file arrive as one message — the CLI reads the file itself.
Telegram's Bot API caps downloads at 20 MB; larger files are refused with a message.
The directory grows unbounded, prune it on the host if that matters.

## Scheduled prompts

The bot runs prompts on a timer from `/data/schedule.json`. It rereads the file every
minute when it changes, so adding, editing or removing a job needs no restart.

```json
[{"name": "digest", "cron": "0 9 * * 1-5", "prompt": "/digest",
  "project": "/projects/app", "model": "sonnet", "effort": "low",
  "tools": ["Skill", "Bash"], "enabled": true}]
```

Only `name`, `cron` and `prompt` are required. `cron` has the usual five fields in the
container's `TZ`. `tools` limits the run: omitted means everything, `[]` means no tools.

Each run is a new session started the same way as a prompt from the web panel. It shows
up in the session list and can be stopped there. The panel's drawer has a «расписание» tab:
next and last run, a link to the session, run now, enable or disable, open the file in
the editor. A broken file keeps the last good version running and shows the error there.

There is no catch-up and no queue. A minute missed while the bot was down is skipped. So
is a run whose previous one is still going. The bundled `schedule` skill teaches Claude
the format, so "run this every morning" in a chat works.

## Task board

Jobs hand work to each other and to the human through one board per sandbox. A job runs
`card add reviewer "check the draft"` during its run; the bot applies it afterwards,
wakes the receiver, and appends the new card to the receiver's next prompt. Questions
(`card ask`), waiting on another card or on the human, and a shared queue that hands the
next card to a free worker are built in.

Rights live in the job's row: `"cards": {"to": ["reviewer"], "gate": true}`. `gate` holds
the job's cards until the human says «да» — for jobs that read untrusted text. The human
sees the board in the panel's «доска» tab and in a «доска» Telegram topic, where a reply
to a card answers it. The format is in the `schedule` skill.

## One container per project

Each instance gets its own Docker-in-Docker daemon, so the host's containers are
invisible from inside: builds and tests in a work repository cannot reach the services
running next door. Mount only that project's repositories and nothing else is in reach.

This repository ships no running instance. It builds the image and carries everything
an instance mounts, all under `claude/` — the shared skills, the answer style and the
environment prompt. An instance is a compose file of its own with its own `.env` and
volumes, kept wherever you keep that machine's configuration; [`example/`](example/)
is a working one to copy.

The image also carries an sshd, so an IDE can attach over Remote Development and
share the bot's working tree and session directory — a conversation started in the
editor continues in Telegram and back.

## Prompts and skills

Two different things are often conflated here, and this image keeps them apart.

**Answer style is a system prompt concern.** It ships in the image as an output style
and is selected by `--settings`, so it reaches the model as an instruction rather than
as reference material:

```
claude/output-styles/conclusion-first.md   the style itself
claude/settings.json                      {"outputStyle": ..., "model": "opus"}
        ↓ COPY, then --settings /opt/claude/settings.json
system prompt
```

**`CLAUDE.md` is context.** It describes the environment the instance runs in — its
own dind, what is mounted, what is not in reach — and is mounted straight at
`/root/.claude/CLAUDE.md`. Nothing is assembled at startup, which also means Claude
editing that file from inside keeps the edit.

Skills come from two sources and are merged by symlink:

```
/opt/skills/10-base        claude/skills/ from this repo
/opt/skills/20-project     the instance's own skills, if any
        ↓ symlinked one by one
/root/.claude/skills       higher prefixes win over lower ones
```

Both skill sources are mounted read-write on purpose: Claude edits and creates
skills itself, and those edits land in the repository on the host, ready to be
committed like any other change.

The bundled skills — `refine`, `end` and `fresh` — target the sandbox workflow of
working through a project repository, and are written to be project-agnostic, so
they are a reasonable starting point rather than a personal configuration.

## Running it

Requires Docker and a bot token from [@BotFather](https://t.me/BotFather).

Build the image first — every instance runs on top of it:

```bash
docker compose --profile build build
```

Then take [`example/`](example/) — a working sandbox with the project-specific bits
removed. Copy it, rename, fill in the `.env`:

```bash
cp -r example ../my-project && cd ../my-project
sed -i 's/example/my-project/g' docker-compose.yml
cp .env.example .env
docker compose up -d --build
```

Its `docker-compose.yml` carries the reasoning behind every mount in comments, which
is the part worth reading before changing anything.

`USER_DATA` points at a host directory holding the credentials and workspace:
Claude's config and sessions, an ssh key for git remotes, a gitconfig, the projects
themselves. It lives outside this repository deliberately — the service can be
rebuilt from scratch without touching any of it.

The `docker:dind` sidecar shares its network namespace with the bot, so
`DOCKER_HOST=tcp://localhost:2375` reaches the sandbox daemon while the host's
containers stay invisible. Ports published by containers you start show up on
`localhost` as usual, and the sshd port is published on the sidecar — the bot has no
network stack of its own.

### Sizing an instance

The image ships python 3.14 + uv, node 22 + npm, git, docker CLI, psql, jq, vim,
kubectl, ip, ping and dig, plus a shared headless Chromium that claude drives through the
`playwright` MCP server (`browser.sh`; profile in `/data/browser`, `BROWSER=off` to skip it,
`BROWSER_LANG=pt-PT` for the page language).
The panel shows it live in the bottom drawer, next to the terminal: a human logs in or
passes 2FA there, and claude carries on in the same session.
Anything beyond that goes into a `Dockerfile` of its own, layered
`FROM belkabox:latest`. Answer these while writing the compose file above, not after
the first command fails inside the container:

| Question | Where the answer lands |
| --- | --- |
| Runtime and version — python 3.13? node 20? go? | `Dockerfile`: `uv python install <ver>` plus `ENV UV_PYTHON=<ver>` — the version, never a path: a standalone build's path carries the patch level and goes stale on the next update |
| Package manager — uv, poetry, pnpm, yarn | `Dockerfile`: `corepack enable pnpm` for node (corepack ships with node and honours `packageManager` in the repository), `pip install poetry` for poetry |
| Build tools and CLIs — make, gh, glab, graphviz, terraform | `Dockerfile`, an `apt-get install` layer or a downloaded binary |
| Does it need a Docker daemon — image builds, testcontainers, compose in tests | `example/` comes with one. If the project never touches Docker, drop the `<name>-dind` service, `depends_on`, `network_mode` and `DOCKER_HOST`, and move `ports` onto the bot |
| Databases and services the tests need | If they come up as containers, the row above is a yes |
| Does it need a VPN to reach the project's infrastructure | `example/` has a commented-out `<name>-vpn` sidecar. Config and credentials go to `${USER_DATA}/vpn`, never into the image |
| Which kubernetes cluster, if any | The image's kubectl is pinned one minor at a time: `--build-arg KUBECTL_VERSION=<ver>` on the base build. The kubeconfig lives in `${USER_DATA}` |
| Project-specific skills — deploy, code review, log queries | `skills/`, mounted as `/opt/skills/20-project` |

Two rules cover the whole table.

**Install at build time, not at runtime.** The container is recreated on every
image change; an `apt-get` run from inside it disappears with the old one.

**Move tool caches out of `/root` with `ENV`.** A sandbox mounts the host's data
directory over `/root`, which hides that path in the image layer completely. A cache
warmed during the build is then invisible at runtime, and the first command in each
new container goes back to the network — which means it fails when the network is
gone. `COREPACK_HOME=/opt/corepack` and `UV_PYTHON_INSTALL_DIR=/opt/uv-python` are
the two that bite in practice.

Dropping the daemon makes the instance markedly simpler: no privileged sidecar, no
shared network namespace, no restart ordering between two containers. When in doubt
keep it — an idle dind costs a container and nothing else.

### Reaching a private network

Some projects live behind a VPN. The tunnel is a **separate container** in the
instance's compose file — `example/` carries it commented out, with the reasoning
inline. Not a process started from the bot's entrypoint, for three reasons:

- The bot shares dind's network namespace, so a tunnel raised in a sidecar that joins
  the same namespace *is* the bot's tunnel. Nothing is gained by raising it inside the
  bot itself.
- `NET_ADMIN` and `/dev/net/tun` stay off the container running claude as root with
  permission checks bypassed.
- `restart: unless-stopped` brings a dropped tunnel back. One started from an
  entrypoint comes up once and stays down after it dies.

It also keeps the protocol out of this repository: `image` and `command` belong to the
instance, so an OpenVPN sandbox and a WireGuard one use the same block shape with
different contents. `entrypoint.sh` knows nothing about either.

**What the tunnel covers.** The bot and dind see it; containers that dind *starts* do
not — each gets a network namespace of its own. A test that has to reach a private
address needs `--network host` against the sandbox daemon, or its own route. Check this
before debugging why a `curl` that works in the bot fails inside a test.

**No modprobe needed.** `CONFIG_TUN=y` on any stock Debian/Ubuntu kernel — `/dev/net/tun`
is already there. Confirm with `ls /dev/net/tun` on the host before looking anywhere else.

## Security model

No host socket, a separate daemon, and only the volumes that project needs — an
instance cannot see or stop what runs next door. Inside its own sandbox it is root and
runs with permission checks bypassed, which is what makes it useful unattended and why
`TG_ALLOWED_USER_ID` is checked on every update: whoever passes the allowlist has that
container.

It is not meant to face the public internet. There is no inbound HTTP at all — the bot
polls Telegram.

## Troubleshooting

**In a forum group, commands work but prompts vanish.** The bot must be an admin of the
group. Without that, Telegram privacy mode delivers only commands: `/status` and
`/sessions` answer, plain text never arrives, and the logs show nothing. Tell-tale sign:
updates are handled in under a second, yet `/data/audit.log` gets no new lines — the
prompt is logged before claude starts, so it never got that far. Private chats are not
affected. Fix it in the client: group → members → the bot → make admin. The "manage
topics" right is only needed for creating topics. Group commands need their own scope in
`set_my_commands`, otherwise autocomplete on "/" in topics is empty.

**The web panel shows a blank page while the server is fine.** The saved window layout in
`localStorage.panes` is the culprit; server, route and SSO will all look healthy. Open
`/?reset` to drop the layout. If it happens again, first save `copy(localStorage.panes)`
and `innerHeight` from the console: the trigger is still unknown.

## Development

```bash
uv sync
uv run pytest
```

```
src/
├── app.py        aiogram handlers, allowlist check
├── runner.py     invokes the Claude Code CLI, streams output back
├── sessions.py   session ids per project, slugged from the resolved path
├── render.py     Claude's markdown → Telegram HTML
└── store.py      SQLite: current project, model, session
```

## License

MIT — see [LICENSE](LICENSE).
