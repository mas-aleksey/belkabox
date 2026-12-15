"""Запуск claude-cli: стрим-режим для промптов, обычный пайп для подкоманд."""

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import pty
import re
import shlex
import signal
import socket
import subprocess
import time
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit

import account
import board
import sessions
import store
from render import strip_ansi

log = logging.getLogger("belkabox.runner")

# --settings: путь, а не содержимое — файл лежит в образе и читается claude на каждом
# запуске. Он выбирает output style, то есть правит СИСТЕМНЫЙ промпт; CLAUDE.md инстанса
# остаётся описанием окружения. Правка стиля требует пересборки образа, но это ровно тот
# темп, в котором он меняется.
SETTINGS = "/opt/claude/settings.json"
# --mcp-config — the image's own MCP servers (the shared browser), added on top of the ones
# the user registers through /mcp: without --strict-mcp-config the two lists merge.
MCP = "/opt/claude/mcp.json"
# Режим прав: задаче — `dontAsk` с правилами из её `--settings`, остальным — как было.
# `bypassPermissions` у задачи — обучение: папка тогда монтируется на запись.
MODES = ("dontAsk", "bypassPermissions")
# Ход из панели: человек видит каждый вызов, и задача может поправить свои промпты —
# `*.md` в корне папки, папка на запись. Остальное по её правилам. Расписанию этот режим
# не дан: правка без человека осталась бы во всех следующих запусках.
EDIT = "edit"
# Свои права задача узнаёт только по отказу и в разговоре гадает о них по прошлым ошибкам.
# Строка в системном промпте называет их заранее.
RIGHTS = {
    "dontAsk": "Права этого запуска: читать свою папку, писать только в `state/`. Свои `*.md`, "
               "`*.py` и `.claude/` не правь, папка только на чтение. Нашёл ошибку в своих "
               "правилах — предложи правку текстом в ответе.",
    EDIT: "Права этого запуска: пишет человек в панели. Можно править `*.md` в корне своей "
          "папки и файлы в `state/`. `*.py`, `.claude/`, `.env` и подпапки закрыты, Bash — "
          "только команды из `.claude/settings.json`. Git в контейнере нет, коммитит человек.",
    "bypassPermissions": "Права этого запуска: обучение, папка на запись, разрешено всё.",
}

# Задача (`sessions.task_of`) идёт в одноразовом контейнере образа `TASKS_IMAGE`: видит
# свою папку, свои транскрипты и `bin/` задач, и ничего из бота. Пути томов хостовые:
# `-v` резолвит демон, а не этот контейнер, и вывести их сам бот не может.
TASKS_HOST_DIR = os.environ.get("TASKS_HOST_DIR", "")
TASKS_HOST_TRANSCRIPTS = os.environ.get("TASKS_HOST_TRANSCRIPTS", "")
TASKS_IMAGE = os.environ.get("TASKS_IMAGE", "belkabox:latest")
# Сеть, DNS и прочее хостовое — строкой из compose инстанса: продукт про сети хоста не знает.
TASKS_DOCKER_ARGS = os.environ.get("TASKS_DOCKER_ARGS", "")
# Демон задач, если он не тот, что у бота: у бота хостовой сокет для администрирования, а
# задачи идут в своём dind. Пусто — демон бота, DOCKER_HOST.
TASKS_DOCKER = ["docker", "-H", h] if (h := os.environ.get("TASKS_DOCKER_HOST")) else ["docker"]

# Форма имени из списка инструментов: `Bash`, `WebFetch`, `mcp__playwright`. Значения идут
# в argv без шелла, так что это гигиена, а не защита: незнакомое имя CLI просто не найдёт.
TOOL_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,127}\Z")

# Имя модели и уровни усилия — те же проверки и для панели, и для расписания.
# Только форма имени: неизвестную модель отвергнет сам claude, и его текст будет виден.
MODEL_RE = re.compile(r"[a-zA-Z0-9._-]{2,64}\Z")
# Список закрытый: незнакомое значение CLI молча заменил бы своим дефолтом, и панель
# показывала бы одно, а claude думал другим.
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def check_tools(tools: object) -> list[str] | None:
    """Список инструментов запуска: None — все, как обычно; [] — ни одного.
    Кривой список — ValueError с текстом для человека."""
    if tools is None:
        return None
    if not isinstance(tools, list) or not all(isinstance(t, str) and TOOL_RE.match(t)
                                              for t in tools):
        raise ValueError("tools — список имён инструментов, например [\"Bash\", \"Read\"]")
    return tools


def tool_args(tools: list[str] | None) -> list[str]:
    """Аргументы CLI под набор инструментов.

    `--tools` ограничивает только встроенные. MCP он не трогает, поэтому без имён
    `mcp__…` в списке серверы отключаются целиком: `--strict-mcp-config` без
    `--mcp-config` не грузит ни одного, ни образного браузера, ни добавленных через /mcp.

    ponytail: любое имя `mcp__…` оставляет все MCP-серверы, не только названный.
    Сузить до одного — перечислять остальные в `--disallowedTools`, когда понадобится.
    """
    if tools is None:
        return ["--mcp-config", MCP]
    builtin = [t for t in tools if not t.startswith("mcp__")]
    args = ["--tools", ",".join(builtin)]
    if len(builtin) < len(tools):
        return [*args, "--mcp-config", MCP]
    return [*args, "--strict-mcp-config"]


def task_env() -> dict[str, str]:
    """Окружение задачи: `TASKS_ANTHROPIC_*` бота становятся её `ANTHROPIC_*` — свой ключ,
    а не ключ бота. Больше из окружения бота в контейнер не едет ничего."""
    return {k.removeprefix("TASKS_"): v for k, v in os.environ.items()
            if k.startswith("TASKS_ANTHROPIC_")}


def pin_hosts() -> list[str]:
    """`--add-host` для адреса модели и имён из `TASKS_PIN_HOSTS`, как их видит бот. Задача в
    сети dind по умолчанию, а DNS докера оттуда не виден: имя вроде `pool.<домен>` — алиас в
    сети песочницы, и публичный резолв увёл бы задачу на закрытый адрес. Не резолвится —
    задача берёт свой DNS. С `--network host` задача в сети самого dind и видит его DNS с
    алиасами: адрес глазами бота там чужой (у ассистента бот и dind в разных сетях), не пиним."""
    if "host" in shlex.split(TASKS_DOCKER_ARGS.replace("=", " ")):
        return []
    model = urlsplit(os.environ.get("TASKS_ANTHROPIC_BASE_URL", "")).hostname
    args = []
    for host in filter(None, [model, *os.environ.get("TASKS_PIN_HOSTS", "").split()]):
        with contextlib.suppress(OSError):
            args += ["--add-host", f"{host}:{socket.gethostbyname(host)}"]
    return args


def box(cwd: str, mode: str, entry: str, job: str = "") -> tuple[list[str], str]:
    """Префикс `docker run` задачи с папкой `cwd` и имя контейнера.

    Значения ключей в argv не попадают: `-e NAME` без значения docker берёт из окружения
    своего клиента, его даёт `task_env`. `.env` папки читает тоже клиент.
    """
    task = os.path.basename(cwd)
    # Имя задачи расписания, а не папки: задачи одной папки стартуют в одну миллисекунду.
    # Дважды одну задачу не пускает `cron.start`.
    name = f"task-{job or task}-{time.time_ns() // 1_000_000}"
    slug = sessions.slug(cwd)
    host = f"{TASKS_HOST_DIR}/{task}"
    # Точка монтирования `state/` внутри папки `:ro` создаётся заранее: в read-only её
    # уже не создать.
    os.makedirs(f"{cwd}/state", exist_ok=True)
    argv = [*TASKS_DOCKER, "run", "--rm", "-i", "--init", "--name", name,
            *shlex.split(TASKS_DOCKER_ARGS), *pin_hosts(),
            "-v", f"{host}:{cwd}" + ("" if mode in ("bypassPermissions", EDIT) else ":ro"),
            "-v", f"{host}/state:{cwd}/state",
            "-v", f"{TASKS_HOST_DIR}/bin:/opt/tasks/bin:ro",
            "-v", f"{TASKS_HOST_TRANSCRIPTS}/{slug}:/root/.claude/projects/{slug}",
            "-w", cwd,
            # root в контейнере: без этого claude отвергает bypassPermissions.
            "-e", "IS_SANDBOX=1"]
    if job:  # `card` в контейнере пишет на доску сюда
        argv += ["-e", f"CARD_DIR={board.home(job, cwd)}"]
    for key in task_env():
        argv += ["-e", key]
    if os.path.isfile(f"{cwd}/.env"):
        argv += ["--env-file", f"{cwd}/.env"]
    return [*argv, "--entrypoint", entry, TASKS_IMAGE], name


def own(cwd: str) -> None:
    """`*.md`, записанные задачей из панели, — владельцу папки. В контейнере пишет root,
    и без этого на хосте файл уже не поправить."""
    st = os.stat(cwd)
    for f in Path(cwd).glob("*.md"):
        if f.stat().st_uid != st.st_uid:
            os.chown(f, st.st_uid, st.st_gid)


async def _rm(name: str) -> None:
    """Снести контейнер задачи. SIGKILL убивает клиент `docker run`, а не контейнер:
    без этого тот пережил бы и «стоп», и бота."""
    proc = await asyncio.create_subprocess_exec(
        *TASKS_DOCKER, "rm", "-f", name,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await proc.wait()


def _env(boxed: str | None, job: str, cwd: str) -> dict | None:
    """Окружение процесса: в контейнер задачи — её ключи, в боте — папка доски задачи."""
    if boxed:
        return {**os.environ, **task_env()}
    return {**os.environ, "CARD_DIR": str(board.home(job, cwd))} if job else None


async def check(cmd: str, cwd: str, timeout: float = 300, job: str = "") -> tuple[int, str]:
    """`check` строки расписания → (код, stdout; при ошибке — stderr). У задачи — в её
    контейнере, с её ключами и `state/`, иначе `sh -c` в каталоге проекта."""
    name = None
    argv = ["sh", "-c", cmd]
    if sessions.task_of(cwd):
        head, name = box(cwd, "dontAsk", "sh", job)
        argv = [*head, "-c", cmd]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=_env(name, job, cwd))
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        if name:
            await _rm(name)
        return 124, f"дольше {timeout:.0f} с"
    text = out if proc.returncode == 0 else err or out
    return proc.returncode, text.decode("utf-8", "replace").strip()


CONFIG = "/root/.claude.json"
# Домен OAuth уже переезжал (claude.ai → claude.com), поэтому ловим по пути /oauth/,
# а не по списку хостов. Проверено на 2.1.220: claude.com/cai/oauth/authorize?...
URL_RE = re.compile(r"https://\S+/oauth/\S+")

# Запуск на скоуп, а не один на бота: топик форума = своя сессия, и две сессии должны
# идти параллельно. Личка и обычная группа живут в скоупе "0".
# Хранится тройка (процесс, момент старта, id сессии). Время нужно интерфейсу для
# «работает 0:42», а сессия — чтобы панель в браузере понимала, что её сеанс гоняют из
# Telegram: скоупы у них разные, а транскрипт один. Одной структурой, а не тремя
# словарями, — так они не разъедутся.
_runs: dict[str, tuple[asyncio.subprocess.Process, float, str | None]] = {}

@dataclasses.dataclass
class _Queue:
    """Очередь одного скоупа. Занятая панель (или топик) не отказывает, а копит:
    следующий промпт ждёт своего места и уходит в claude, как только предыдущий
    прогон закончился.

    Порядок даёт сам `asyncio.Lock` — он будит ожидающих в порядке постановки, поэтому
    своего deque не нужно, нужен только счётчик ждущих для интерфейса.

    `epoch` двигает `cancel`, и ожидающие, проснувшись, понимают, что их отбросили.
    Разбудить их иначе нечем — они висят на том же локе, который держит текущий
    прогон, и просыпаются только после его смерти.

    Три поля вместе, а не три словаря по скоупу: они заводятся одним вызовом и
    выкидываются одним, и держать этот инвариант в трёх контейнерах значило каждый
    раз не забыть третий `pop`.
    """

    lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock)
    waiting: int = 0
    epoch: int = 0
    # Тексты ждущих, в порядке очереди. Нужны панели: до 2026-10-05 наружу уходило одно
    # число, а сам промпт лежал в приостановленной корутине и достать его было нечем —
    # после перезагрузки вкладки от очереди оставалось «+2» рядом с таймером.
    texts: list[str] = dataclasses.field(default_factory=list)


_queues: dict[str, _Queue] = {}
# Последняя сессия скоупа. Промпт, вставший в очередь к новой сессии, её id ещё не знает:
# claude придумает его в предыдущем прогоне, уже после постановки.
_last: dict[str, str] = {}


class Dropped(Exception):
    """Промпт выкинули из очереди отменой: прогона не было и не будет."""


class Drain:
    """Когда процессу claude можно закрывать stdin, то есть выходить.

    В текстовом режиме (`-p "промпт"`) CLI выходит по первому `result` и уносит с собой
    фоновые задачи: файл вывода остаётся со словом `[killed]`, а обещание «вернусь, когда
    закончится» не сбывается никогда. Поэтому промпт едет через `--input-format
    stream-json`, и пока stdin открыт, процесс жив и сам начинает новый ход на каждое
    уведомление о завершившейся задаче.

    Признак «ждать больше нечего» собран из служебных событий CLI, а не из текста
    tool_result: список живых задач плюс отметка о пришедшем уведомлении. Второе
    закрывает гонку «задача кончилась за миг до `result`»: без него stdin закрылся бы
    ровно между уведомлением и ответом на него.

    Ждать по отметке можно только с потолком, и это не перестраховка, а разбор аварии
    2026-09-15 в песочнице surf. Уведомление о брошенных задачах прошлой сессии CLI
    отдаёт на `--resume`, ещё до первого `init`, и отрабатывает его **тем же** ходом,
    что и промпт человека, — второго `init` не будет никогда. Бессрочное ожидание
    оставило процесс висеть с открытым stdin: работа кончилась, а скоуп занят.
    Поэтому отметка снимается `system/init`, а если он не пришёл за `GRACE` — ждать
    нечего и stdin закрывается. Не по любому `assistant`: события фонового субагента
    текут в тот же поток и `init` не несут, иначе отметка снималась бы чужой строкой.

    Живой фоновой задачи потолок не касается: она разбудит поток сама, и ждать её можно
    часами.

    ponytail: контракт событий недокументирован, проверено на claude 2.1.270
    (`local_bash` и `local_agent` в одном списке). Переименуют — список останется пустым,
    и поведение выродится в сегодняшнее, выход по первому `result`.
    """

    # Ход по уведомлению начинается сразу (`init` в том же кадре потока) или не
    # начинается вовсе. Секунды тут — на неспешный диск, а не на работу модели.
    GRACE = 5.0

    def __init__(self) -> None:
        self.tasks = 0
        self.awaited = False  # уведомление пришло, ход на него ещё не начался
        self.started = False  # первый `init` — старт прогона, а не ход по уведомлению

    def feed(self, ev: dict) -> None:
        if ev.get("type") != "system":
            return
        match ev.get("subtype"):
            case "background_tasks_changed":
                self.tasks = len(ev.get("tasks") or [])
            case "task_notification":
                self.awaited = True
            case "init":
                if self.started:
                    self.awaited = False
                self.started = True

    def done(self, ev: dict) -> bool:
        """`result` при пустом фоне — прогон окончен, stdin можно закрывать."""
        return ev.get("type") == "result" and not self.tasks and not self.awaited

    def wait(self) -> float | None:
        """Сколько ждать следующего события. None — сколько угодно."""
        return self.GRACE if self.awaited and not self.tasks else None

    def give_up(self) -> None:
        """Обещанный ход не начался за `GRACE` — больше его не ждём."""
        self.awaited = False


SUGGEST_KEY = "suggest:"
# Ключ — сессия claude, а не скоуп. Скоуп панели — это её `pane`, новый на каждое
# открытое окно: закрыл окно, открыл ту же сессию из списка — и подсказка лежала под
# чужим ключом, который никто уже не спросит.
#
# Сколько живёт подсказка. Сессий по ключу на каждую, с которой работали, и без срока они
# копились бы и уезжали бы в статус все разом, каждые три секунды. Сутки — потому что подсказка старше суток уже не про то,
# что человек собирался сделать.
SUGGEST_TTL = 86400


def suggest(session: str, text: str | None) -> None:
    """Запомнить или забыть подсказку сессии. `None` стирает ключ."""
    store.put(f"{SUGGEST_KEY}{session}",
              json.dumps({"at": time.time(), "text": text}) if text else None)


def suggestions() -> dict[str, str]:
    """Подсказки по сессиям — панели, чтобы показать их серым после перезагрузки.

    Протухшие стираем здесь же: другого места, где по ним проходят, нет, а ходят сюда
    раз в три секунды на каждую открытую вкладку.
    """
    rows = store.conn().execute(
        "SELECT key, value FROM state WHERE key LIKE ?", (SUGGEST_KEY + "%",)).fetchall()
    live, now = {}, time.time()
    for key, value in rows:
        try:
            saved = json.loads(value or "")
        except ValueError:
            saved = {}
        if saved.get("text") and now - saved.get("at", 0) < SUGGEST_TTL:
            live[key[len(SUGGEST_KEY):]] = saved["text"]
        else:
            store.put(key, None)
    return live


def busy(scope: str) -> bool:
    entry = _runs.get(scope)
    return entry is not None and entry[0].returncode is None


def active() -> list[dict]:
    """Живые запуски: скоуп, длительность и сессия. Список, а не словарь по скоупу:
    сопоставлять в интерфейсе приходится и по сессии тоже."""
    now = time.monotonic()
    return [{"scope": scope, "secs": now - started, "session": sid}
            for scope, (proc, started, sid) in _runs.items() if proc.returncode is None]


def ahead(scope: str) -> int:
    """Сколько промптов уйдут в claude раньше нового: занятый слот плюс ожидающие.

    Считаем по локу, а не по `busy`: держатель слота попадает в `_runs` только когда
    доберётся до первого события claude, и в этом зазоре очередь бы отвечала «свободно».
    """
    q = _queues.get(scope)
    return 0 if q is None else (1 if q.lock.locked() else 0) + q.waiting


def waiting() -> dict[str, list[str]]:
    """Непустые очереди по скоупам: тексты ждущих промптов, в порядке выполнения.

    Текстами, а не числом: панель рисует из этого полоски внизу лога, и после F5 это
    единственный источник — своих копий у вкладки не остаётся.
    """
    return {scope: list(q.texts) for scope, q in _queues.items() if q.texts}


def last_session(scope: str) -> str | None:
    return _last.get(scope)


@contextlib.asynccontextmanager
async def slot(scope: str, text: str = "") -> AsyncIterator[None]:
    """Место в очереди скоупа: под `async with` внутри одновременно только один прогон.

    Счётчик ждущих растёт до `acquire`, поэтому вызывающий должен спросить `ahead`
    ДО входа сюда — иначе он посчитает в очереди сам себя.

    `text` — промпт, который ждёт. Лежит рядом со счётчиком и снимается там же: пока
    не дошла очередь, это единственное место, где он вообще есть в читаемом виде.
    """
    # Запись держим ссылкой, а не перечитываем из словаря: пока мы числимся ждущими,
    # выкинуть её некому, а после `acquire` это ровно та очередь, в которую мы встали.
    q = _queues.setdefault(scope, _Queue())
    epoch = q.epoch
    q.waiting += 1
    q.texts.append(text)
    try:
        await q.lock.acquire()
    finally:
        q.waiting -= 1
        # По значению, а не по индексу: отменённые уходят из середины, и позиция наша
        # к этому моменту уже не та, с которой мы вставали.
        with contextlib.suppress(ValueError):
            q.texts.remove(text)
    try:
        if q.epoch != epoch:
            raise Dropped
        yield
    finally:
        q.lock.release()
        # Пусто — выкидываем состояние скоупа целиком: панелей за месяцы заводят много,
        # а живут они по одному промпту. Ждущих нет, значит на эту очередь никто не смотрит.
        if not q.waiting:
            _queues.pop(scope, None)


def _tag(scope: str, session_id: str) -> None:
    """Запомнить сессию запуска. У новой сессии id придумывает claude, поэтому он
    появляется только из первого события — вызывается изнутри `run`, чтобы ни один
    вызывающий не смог об этом забыть."""
    _last[scope] = session_id
    if entry := _runs.get(scope):
        _runs[scope] = (entry[0], entry[1], session_id)


def _patch_config(mutate) -> None:
    """Прочитать /root/.claude.json, дать `mutate` его поправить, записать если менялось.

    Файл ведёт сам claude-cli и кладёт туда много своего, поэтому только точечная
    правка: читаем целиком, меняем нужный ключ, пишем обратно.
    """
    try:
        with open(CONFIG) as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    if mutate(cfg):
        with open(CONFIG, "w") as f:
            json.dump(cfg, f, indent=2)


def trust(cwd: str) -> None:
    """Без `hasTrustDialogAccepted` claude в новой директории игнорит settings.json
    и просит принять диалог интерактивно — в headless это тупик. Диалог тут не нужен:
    в /projects попадает только то, что смонтировал владелец бота."""

    _patch_config(lambda cfg: _trust(cfg, cwd))


def _trust(cfg: dict, cwd: str) -> bool:
    """Отметить доверие к каталогу в конфиге. Возвращает, поменялось ли что-то."""
    proj = cfg.setdefault("projects", {}).setdefault(cwd, {})
    if proj.get("hasTrustDialogAccepted"):
        return False
    proj["hasTrustDialogAccepted"] = True
    return True


def skip_onboarding() -> None:
    """Погасить приветственный TUI, который claude показывает на свежем конфиге.

    Боту он не мешает — headless `-p` его не рисует и флаг не пишет. Мешает человеку:
    в контейнере живёт sshd, и вход из IDE упирается в «Welcome to Claude Code»
    с выбором темы, а следом в вопрос о доверии к /root — оба на пустом ${USER_DATA}.
    Зовётся после логина: раньше конфига может не быть, а на этом шаге claude его
    уже создал. Значения не перетираем — тему и доверие человек мог выбрать сам.
    """

    def mutate(cfg: dict) -> bool:
        changed = False
        if not cfg.get("hasCompletedOnboarding"):
            cfg["hasCompletedOnboarding"] = True
            changed = True
        # ssh-сессия стартует в /root, а не в проекте — свой trust нужен и ему.
        return _trust(cfg, "/root") or changed

    _patch_config(mutate)


async def run(
    prompt: str,
    cwd: str,
    session_id: str | None = None,
    model: str | None = None,
    scope: str = "0",
    effort: str | None = None,
    tools: list[str] | None = None,
    mode: str | None = None,
    job: str = "",
    deny: list[str] | None = None,
) -> AsyncIterator[dict]:
    """Событие за событием из `--output-format stream-json`.

    Служебные события бота отдаются с типом `_bot` — так вызывающему не нужен
    второй канал под ошибки и код возврата. `tools` — см. `tool_args`, `mode` — `MODES`.
    `deny` — правила `--disallowedTools`, сильнее разрешений из настроек.
    """
    trust(cwd)
    name = None
    if sessions.task_of(cwd):
        # Правила задачи — из её папки, а не общий `SETTINGS`: стиль ответа ей не нужен.
        mode = mode or "dontAsk"
        head, name = box(cwd, mode, "claude", job)
        head += ["--permission-mode", "dontAsk" if mode == EDIT else mode,
                 "--settings", f"{cwd}/.claude/settings.json"]
        if mode == EDIT:
            # `*` не идёт в подпапки: `.py`, `.claude/` и `.env` закрыты. Правило Edit
            # покрывает и Write — проверено на 2.1.329.
            head += ["--allowedTools", f"Edit(/{cwd}/*.md)"]
        head += ["--append-system-prompt", RIGHTS[mode]]
    else:
        head = ["claude", "--permission-mode", mode if mode in MODES else "bypassPermissions",
                "--settings", SETTINGS]
    # Промпт уходит в stdin, а не в argv: см. `Drain` — только в этом режиме процесс
    # переживает конец хода и доносит фоновые задачи до конца.
    argv = [*head, *tool_args(tools), "-p", "--input-format", "stream-json",
            "--output-format", "stream-json", "--verbose",
            # Следующий промпт предсказывает сам CLI отдельным запросом после хода:
            # событие `prompt_suggestion`, 2–12 слов, в транскрипт не попадает.
            # Запрос идёт по тёплому кэшу и подавляется самим CLI, если некэшированный
            # хвост хода больше 10k токенов, — платить прогревом ради строки незачем.
            "--prompt-suggestions"]
    if session_id:
        argv += ["--resume", session_id]
    if model:
        argv += ["--model", model]
    # Усилие выбирается в панели рядом с моделью. Незнакомое значение CLI не роняет —
    # предупреждает и берёт своё, — но пускать сюда что попало всё равно незачем: список
    # закрытый, и проверяет его `EFFORTS` на входе.
    if effort:
        argv += ["--effort", effort]
    if deny:
        argv += ["--disallowedTools", *deny]

    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # своя группа — /cancel бьёт по всем детям
        # Одно событие = одна строка, а в ней бывает целый файл. Дефолтные 64 KiB
        # роняют readline на `Separator is found, but chunk is longer than limit`.
        limit=16 * 1024 * 1024,
        env=_env(name, job, cwd),
    )
    _runs[scope] = (proc, time.monotonic(), session_id)
    # Подсказка прошлого хода больше не про то, что сейчас происходит. У новой сессии
    # стирать нечего: её id ещё никто не знает.
    if session_id:
        suggest(session_id, None)
        store.set_stat(session_id, None)
    proc.stdin.write(json.dumps(
        {"type": "user", "message": {"role": "user", "content": prompt}}).encode() + b"\n")
    await proc.stdin.drain()

    drain = Drain()
    try:
        while True:
            try:
                # Читаем с потолком, а не `async for`: ожидание хода по уведомлению
                # обязано кончиться (см. Drain), а живой фоновой задачи ждём без срока.
                line = await asyncio.wait_for(proc.stdout.readline(), drain.wait())
            except TimeoutError:
                drain.give_up()
                if not proc.stdin.is_closing():
                    proc.stdin.close()
                continue
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                yield {"type": "_bot", "kind": "raw", "text": line.decode("utf-8", "replace")}
                continue
            # Сессию запоминаем здесь, а не в вызывающем: у новой её придумывает claude,
            # и первое событие — единственное место, где она становится известна всем.
            if sid := ev.get("session_id"):
                _tag(scope, sid)
                session_id = sid
            # Размер окна контекста знает только CLI, и говорит он его один раз, в
            # `result`. В транскрипт это не попадает, поэтому запоминаем на модель —
            # панель и /status считают проценты по этому числу.
            if ev.get("type") == "result":
                for name, info in (ev.get("modelUsage") or {}).items():
                    if window := info.get("contextWindow"):
                        store.put(f"ctxwin:{name}", str(window))
                # Итог под ответом в панели. Местная команда (`/cost`) до модели не
                # доходит и токенов не тратит — у неё итога нет.
                out = (ev.get("usage") or {}).get("output_tokens")
                if session_id and out and not ev.get("is_error"):
                    store.set_stat(session_id, (ev.get("duration_ms") or 0) / 1000)
            # Предсказанный следующий промпт. В базу, а не в память процесса: панель
            # читает его из `/api/status`, и так он переживает и F5, и рестарт бота —
            # а тот случается по десять раз на дню.
            if ev.get("type") == "prompt_suggestion" and session_id:
                suggest(session_id, (ev.get("suggestion") or "").strip() or None)
            # Закрываем до `yield`: вызывающий рисует ответ в Telegram, а процесс
            # столько ждать не должен.
            drain.feed(ev)
            if drain.done(ev) and not proc.stdin.is_closing():
                proc.stdin.close()
            yield ev

        rc = await proc.wait()
        err = (await proc.stderr.read()).decode("utf-8", "replace").strip()
        if rc != 0:
            yield {"type": "_bot", "kind": "error", "rc": rc, "text": err}
    finally:
        # Вызывающий может бросить генератор на середине (ошибка рендера, отмена задачи).
        # Открытый stdin держал бы claude живым вечно — раньше он выходил сам.
        if not proc.stdin.is_closing():
            proc.stdin.close()
        if (entry := _runs.get(scope)) and entry[0] is proc:
            del _runs[scope]
        # SIGTERM клиент `docker run` передаёт в контейнер и выходит с его кодом; минус —
        # клиента убили сигналом, и контейнер остался жить.
        if name and proc.returncode is not None and proc.returncode < 0:
            await _rm(name)
        if name and mode == EDIT:
            own(cwd)


async def cancel(scope: str, queue: bool = True) -> tuple[bool, int]:
    """SIGTERM группе, через 2 с — SIGKILL. proc.kill() оставил бы живых детей.

    `/cancel` в Telegram гасит и очередь: там «стоп» — про всё, что накидали, а убрать
    один ждущий промпт нечем. Панель зовёт с `queue=False`: стоп там снимает текущий
    прогон, и следом едет следующий из очереди. Возвращает (убит ли прогон, сколько
    промптов отброшено).
    """
    q = _queues.get(scope)
    dropped = q.waiting if q and queue else 0
    if dropped:
        q.epoch += 1
    entry = _runs.get(scope)
    proc = entry[0] if entry else None
    if proc is None or proc.returncode is not None:
        return False, dropped
    pgid = os.getpgid(proc.pid)
    os.killpg(pgid, signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), 2)
    except TimeoutError:
        os.killpg(pgid, signal.SIGKILL)
    return True, dropped


async def cli(*args: str, cwd: str | None = None, timeout: float = 60) -> tuple[int, str]:
    """Неинтерактивная подкоманда claude → (код возврата, stdout+stderr)."""
    if cwd:
        trust(cwd)
    proc = await asyncio.create_subprocess_exec(
        "claude",
        *args,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, "timeout"
    return proc.returncode or 0, out.decode("utf-8", "replace").strip()


class Login:
    """`claude auth login` в pty: без tty команда молча висит (проверено, POC шаг 1).

    Бот выдирает URL из потока и шлёт в чат, код из чата пишет процессу в stdin.
    """

    def __init__(self) -> None:
        self.master, self._slave = pty.openpty()
        self.proc: subprocess.Popen | None = None
        self.buf = ""

    async def start(self) -> str | None:
        """Запустить и дождаться URL. None — если URL не появился."""
        # ASYNC101: Popen тут не блокирует — pty, ждём потом через _read_until.
        self.proc = subprocess.Popen(  # noqa: ASYNC220
            ["claude", "auth", "login", "--claudeai"],
            stdin=self._slave,
            stdout=self._slave,
            stderr=self._slave,
            start_new_session=True,
            env={**os.environ, "TERM": "xterm-256color"},
        )
        os.close(self._slave)
        os.set_blocking(self.master, False)
        return await self._read_until(URL_RE, 60)

    async def submit(self, code: str) -> tuple[bool, str]:
        os.write(self.master, code.encode() + b"\n")
        # Успех определяем по факту появления кред, а не по тексту в TUI.
        for _ in range(60):
            await asyncio.sleep(1)
            if os.path.exists(account.CREDS):
                self.close()
                skip_onboarding()
                return True, "авторизован"
            if self.proc and self.proc.poll() is not None:
                break
        self.close()
        return False, strip_ansi(self.buf)[-500:]

    async def _read_until(self, rx: re.Pattern, timeout: float) -> str | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(0.3)
            try:
                chunk = os.read(self.master, 65536)
            except BlockingIOError:
                continue
            except OSError:
                break
            self.buf += chunk.decode("utf-8", "replace")
            if m := rx.search(strip_ansi(self.buf)):
                return m.group(0)
        return None

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        with contextlib.suppress(OSError):
            os.close(self.master)


# Идущий вход по подписке — один на инстанс, как и сам ключ: OAuth-ключ общий для бота,
# всех панелей и всех сессий контейнера. До 2026-10-13 своя переменная была у Telegram и
# у панели, и `/login` с кнопкой в панели поднимали два `claude auth login` разом, не
# зная друг о друге. Теперь второй старт отменяет первый, откуда бы ни пришёл.
#
# `owner` — кто начал. Telegram по нему решает, считать ли текст из чата кодом: вход,
# начатый в панели, не должен съедать промпты, пришедшие в чат в ту же минуту.
_login: Login | None = None
_login_owner = ""


async def login_start(owner: str) -> tuple[str | None, str]:
    """Начать вход, отменив идущий. (ссылка, None) или (None, хвост вывода claude)."""
    global _login, _login_owner
    login_cancel()
    flow = _login = Login()
    _login_owner = owner
    url = await flow.start()
    if url:
        return url, ""
    flow.close()
    # Не `_login`: пока ждали ссылку, вход могли отменить или начать заново.
    if _login is flow:
        _login = None
    return None, strip_ansi(flow.buf)[-500:]


def login_owner() -> str:
    """Кто начал идущий вход; пусто, если входа нет."""
    return _login_owner if _login else ""


async def login_submit(code: str) -> tuple[bool, str] | None:
    """Отдать код идущему входу. None — входа нет."""
    global _login
    flow, _login = _login, None
    return await flow.submit(code) if flow else None


def login_cancel() -> bool:
    """Снять идущий вход. Возвращает, было ли что снимать."""
    global _login
    flow, _login = _login, None
    if flow:
        flow.close()
    return flow is not None


async def auth_status() -> dict:
    rc, out = await cli("auth", "status", "--json", timeout=20)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"loggedIn": False, "error": out or f"rc={rc}"}


def default_model() -> str:
    """Чем пойдёт прогон, когда в боте ничего не выбрано: модель из settings.json.

    Раньше и бот, и панель показывали в этом случае слово «default», из которого не
    следует ничего. Файл лежит в образе, читается редко — кеш тут не нужен.
    """
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return json.load(f).get("model") or "default"
    except (OSError, ValueError):
        return "default"
