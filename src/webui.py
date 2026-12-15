"""Рабочее пространство в браузере: несколько сессий на одной странице.

Живёт в процессе бота, в netns dind — у сессий из браузера ровно то же окружение, что
у сессий из Telegram: `localhost:2375`, те же порты тестовых контейнеров, те же тома.
Отдельным контейнером на сети `proxy` этого не получить, а маршрут из netns даёт хост:
порт публикуется на шлюзе сети proxy, Traefik ходит на него так же, как на AdGuard.

Параллельность бесплатна — `runner._runs` уже словарь, а скоупом служит id панели из
браузера. Панель живёт в localStorage, поэтому её скоуп переживает перезагрузку страницы
и кнопка «стоп» после F5 бьёт по своему запуску.

Вывод берётся из транскрипта, а не из процесса: claude пишет файл по ходу, сервер
тейлит его с байтового оффсета и отдаёт панели потоком SSE. Поэтому запуск, начатый в
Telegram, виден в браузере тем же механизмом, что и свой.

Один запуск на панель одновременно; промпт, присланный в занятую панель, встаёт в
очередь `runner.slot` и уходит сам, когда освободится место.
Гонять одну сессию из двух мест одновременно никто не мешает —
проверки на это нет сознательно, два claude в одном транскрипте просто перемешают
записи. Понадобится защита — сравнивать session_id активных запусков в `runner`.
"""

import asyncio
import hmac
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

import account
import board
import browser
import cron
import files
import runner
import sessions
import store
import transcript
from page import PAGE

log = logging.getLogger("belkabox.webui")


# id панели генерит браузер, а он становится ключом в `runner._runs` и попадает в логи.
PANE_RE = re.compile(r"[0-9a-zA-Z-]{4,64}\Z")


# Как часто сервер смотрит на хвост транскрипта. Чтение стоит дописанных байт, поэтому
# частота ограничена не ценой, а тем, что быстрее человек всё равно не заметит.
TAIL_TICK = 0.3
# Холостых заходов между служебными комментариями в молчащем потоке — примерно 20 секунд.
PING_EVERY = 60


# Столько ждём `session_id` от claude, прежде чем ответить панели «не завелось».
# Первое событие приходит за пару секунд, но на холодном старте бывает дольше.
INIT_TIMEOUT = 90

# Ссылки на фоновые прогоны: без них сборщик мусора вправе убить запуск на середине.
_tasks: set[asyncio.Task] = set()

# Последняя ошибка прогона по скоупу. Без неё упавший запуск выглядел в браузере как
# молчание: индикатор гаснет, в панели ничего, и человек ждёт ответа, которого не будет.
# Текст живёт до следующего запуска в той же панели.
_errors: dict[str, str] = {}

# Ответ местной команды claude (`/cost`, `/model`, `/context`) по скоупу. Такие команды
# claude отвечает сам, не обращаясь к модели, и в транскрипт ответ не пишет — там
# остаются только пометка клиента и имя команды. Панель читает транскрипт, поэтому без
# этого словаря она показывала серую пометку и молчание. В Telegram то же самое видно
# всегда: он рендерит поток событий, а не файл.
_local: dict[str, str] = {}

# Скоупы, где человек нажал стоп. Убитый claude выходит с rc=143 и выплёвывает в stderr
# что попало (предупреждение о коннекторах) — панель показывала это красным как ошибку.
_stopping: set[str] = set()


def title() -> str:
    """Заголовок вкладки: имя инстанса, а без него — `claude`.

    Имя — первая метка хоста из `WEB_SELF`, который и так есть у каждого инстанса (его
    показывает `/panel` в Telegram). Отдельной переменной под имя не завожу: два места,
    где написано одно и то же, расходятся.

    Нужен затем, что три панели выглядят одинаково, а вкладки все назывались `claude`.
    Вкладки-переключатели песочниц стояли тут до 2026-09-25 и были единственной
    подсказкой, где ты находишься; ходить по ним при этом никто не ходил.
    """
    host = urlsplit(os.environ.get("WEB_SELF", "").strip()).hostname or ""
    return host.split(".")[0] or "claude"


# Скиллы для подсказки по `/`. Каталог тот же, что читает claude: бот и прогон живут в
# одном контейнере, поэтому список в браузере — это ровно то, что сработает в сессии.
# Плагины (`/root/.claude/plugins`) сюда не входят: у них своё устройство, а каталог
# скиллов — один файл на скилл.
SKILLS = Path("/root/.claude/skills")
# Имя в подсказку берём только такое, каким его можно набрать после слеша.
SKILL_NAME_RE = re.compile(r"[\w-]{1,64}\Z")
FRONT_RE = re.compile(r"^(name|description):\s*(.+)$", re.M)
# Встроенные команды claude: в каталоге скиллов их нет, а в панели они нужны наравне.
# Список руками, потому что наружу claude свой набор не отдаёт (`/help` в headless как
# раз и отвечает «isn't available»). Каждая строка проверена прогоном `claude -p`
# на 2.1.269: то, что открывает панель TUI (`/permissions`, `/hooks`, `/resume`,
# `/export`, `/ide`, `/vim`, `/statusline`, `/sandbox`, `/add-dir`, `/bashes`,
# `/memory`, `/status`, `/release-notes`, `/privacy-settings`, `/theme`), в headless
# отвечает отказом и в меню не попало.
#
# Чего тут нет сознательно: `/login`, `/logout`, `/upgrade`, `/terminal-setup`,
# `/install-github-app`, `/migrate-installer`, `/bug`. Они меняют общее состояние —
# OAuth-ключ один на все сессии контейнера, и разлогин из панели убил бы и бота.
BUILTIN = [
    {"name": "clear", "desc": "начать разговор с чистого листа, панель перейдёт в новую сессию"},
    {"name": "compact", "desc": "сжать контекст, сохранив суть разговора"},
    {"name": "context", "desc": "на что потрачен контекст этой сессии"},
    {"name": "cost", "desc": "расход подписки: сессия, неделя, когда сброс"},
    {"name": "usage", "desc": "то же, что /cost"},
    {"name": "model", "desc": "показать модель сессии; сменить нельзя — её задаёт панель"},
    {"name": "output-style", "desc": "стиль ответа: текущий и список доступных"},
    {"name": "config", "desc": "настройки claude: показать и поменять"},
    {"name": "mcp", "desc": "состояние MCP-серверов"},
    {"name": "doctor", "desc": "проверка установки claude"},
    {"name": "init", "desc": "собрать CLAUDE.md по текущему проекту"},
    {"name": "review", "desc": "ревью изменений в рабочем дереве"},
    {"name": "security-review", "desc": "ревью изменений на дыры, нужен git-репозиторий"},
]


def skills(project: str = "") -> list[dict]:
    """Команды для автодополнения: скиллы общие и проектные, затем встроенные.

    Скиллы наверху, потому что их тринадцать встроенных не должны отжимать вниз: в
    панель ходят за своим `/refine` и `/end`, а `/doctor` набирают раз в полгода.

    Проектные (`<project>/.claude/skills`) идут вторыми и перекрывают общие по имени —
    так же, как их разрешает сам claude. Без них панель localhome не знала бы про
    `/bw` и `/sync-repo`, а вызываются они именно там.

    Каталог без `SKILL.md` пропускается молча: в `skills/` попадают и черновики.
    """
    out: dict[str, dict] = {}
    for root in [SKILLS] + ([Path(project) / ".claude" / "skills"] if project else []):
        for path in sorted(root.glob("*/SKILL.md")):
            try:
                head = path.read_text(encoding="utf-8", errors="replace")[:2000]
            except OSError:
                continue
            meta = {k: v.strip() for k, v in FRONT_RE.findall(head)}
            name = meta.get("name", "")
            # Имя из frontmatter бывает и с пробелами, и вовсе отсутствует, а набирают
            # скилл каталогом — на нём и стоим, когда frontmatter не годится.
            if not SKILL_NAME_RE.match(name):
                name = path.parent.name
            out[name] = {"name": name, "desc": meta.get("description", "")[:160]}
    return sorted(out.values(), key=lambda s: s["name"]) + BUILTIN


def _int(value: str | None) -> int:
    """`from` из query. Мусор — это ноль, а не 500: панель не должна падать от
    правки адреса руками."""
    try:
        return max(0, int(value or 0))
    except ValueError:
        return 0





def _path(project: str, session_id: str) -> Path:
    """Путь к транскрипту с клиентскими параметрами. `transcript` про HTTP не знает и
    бросает ValueError — переводим его в 400 здесь, на границе."""
    try:
        return transcript.path_of(project, session_id)
    except ValueError as err:
        raise web.HTTPBadRequest(text=str(err)) from err


def _project(raw: str) -> str:
    """Проект из запроса. Только то, что реально примонтировано: строка уходит в `cwd`
    процесса claude, и `/etc` тут был бы полноценным рабочим каталогом."""
    if raw in {str(p) for p in sessions.projects()}:
        return raw
    raise web.HTTPBadRequest(text="нет такого проекта")


def _answered_locally(ev: dict) -> bool:
    """Ответил ли claude сам, не обращаясь к модели.

    Признак — нулевые цена и токены в `result`: местная команда до API не доходит.
    Проверено на `/cost` и `/model`, оба отдают текст при `total_cost_usd: 0` и
    `output_tokens: 0`. Настоящий прогон обоих нулей одновременно дать не может.

    Нужно, чтобы не дублировать обычный ответ: у него тот же `result`, но его панель
    уже вытянула из транскрипта.
    """
    return not ev.get("total_cost_usd") and not (ev.get("usage") or {}).get("output_tokens")


async def _drive(scope: str, prompt: str, project: str, session_id: str | None,
                 got: asyncio.Future, model: str | None = None, adopt: bool = False,
                 effort: str | None = None, tools: list[str] | None = None,
                 mode: str | None = None, job: str = "", deny: list[str] | None = None) -> str:
    """Довести запуск до конца, ничего не рендеря: вывод claude сам пишет в транскрипт,
    а панель его тейлит. Наружу отдаём только первый session_id — панели нужно знать,
    какой файл читать, особенно когда сессия новая и id придумал claude.

    `adopt` ставит промпт, который ждал очереди без сессии, в сессию предыдущего
    прогона. Без него два промпта подряд в пустую панель открыли бы две разные сессии
    вместо продолжения разговора.

    Возвращает текст ошибки, пустой — прогон прошёл. Нужен расписанию: панель берёт
    ошибку из `_errors`, а итог планового запуска пишется в историю задачи.
    """
    sid = session_id
    err = ""
    _errors.pop(scope, None)  # новый запуск — прошлая ошибка больше не про него
    _local.pop(scope, None)
    _stopping.discard(scope)
    try:
        async with runner.slot(scope, prompt):
            if adopt:
                sid = session_id = runner.last_session(scope) or session_id
            # Модель панели, а иначе глобальная из бота: две панели на разных моделях —
            # ровно то, ради чего делалась параллельность.
            async for ev in runner.run(prompt, project, session_id,
                                       model or store.get("model"), scope=scope,
                                       effort=effort, tools=tools, mode=mode, job=job,
                                       deny=deny):
                if not got.done() and (sid := ev.get("session_id") or sid):
                    got.set_result(sid)
                # Внятная причина приходит в `result`, а не в стоп-коде: лимит подписки,
                # отказ модели, недоступный проект — всё это claude пишет в stdout и
                # выходит с rc=1 при пустом stderr. Поэтому текст result важнее кода.
                if ev.get("type") == "result":
                    if ev.get("is_error"):
                        err = (ev.get("result") or "").strip()[:2000]
                    elif _answered_locally(ev) and (said := (ev.get("result") or "").strip()):
                        _local[scope] = said
                if ev.get("type") == "_bot" and ev.get("kind") == "error":
                    rc = ev.get("rc")
                    stderr = (ev.get("text") or "").strip()
                    # Текст вперёд, код в скобках: читают ошибку, а не номер. Если текста
                    # нет ни в result, ни в stderr — говорим это словами, потому что голое
                    # `rc=1` не подсказывает даже, куда смотреть.
                    if scope in _stopping:
                        err = "остановлено"
                        continue
                    err = err or (f"{stderr[:2000]} (rc={rc})" if stderr else
                                  f"claude вышел с кодом {rc} и ничего не сообщил — "
                                  f"причина, если она есть, в последнем ответе выше")
                    log.warning("scope=%s rc=%s %s", scope, rc, stderr[:300])
    except runner.Dropped:
        log.info("промпт отброшен из очереди: scope=%s", scope)
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        log.exception("прогон из веба упал: scope=%s", scope)
    finally:
        _stopping.discard(scope)  # иначе следующий из очереди тоже сочли бы остановленным
        if err:
            _errors[scope] = err
        # None — панель покажет ошибку. Ставим результат, а не исключение: ждать его
        # уже могло некому, а невынутое исключение из future засоряет лог.
        if not got.done():
            got.set_result(sid)
    return err


def launch(pane: str, prompt: str, project: str, session_id: str | None = None,
           model: str | None = None, effort: str | None = None,
           tools: list[str] | None = None, mode: str | None = None,
           job: str = "", deny: list[str] | None = None) -> tuple[asyncio.Task, asyncio.Future, int]:
    """Поставить промпт в панель `pane`: задача прогона, будущий id сессии и сколько
    запусков впереди. Одна дорога для панели и для расписания — поэтому плановый
    прогон виден в `/api/status` и останавливается тем же «стоп»."""
    scope = f"web:{pane}"
    queued = runner.ahead(scope)
    got: asyncio.Future = asyncio.get_running_loop().create_future()
    # Задача живёт дольше запроса: ответ панели — только session_id, а прогон
    # продолжается в фоне и виден ей через транскрипт.
    task = asyncio.create_task(_drive(scope, prompt, project, session_id, got, model,
                                      adopt=bool(queued) and session_id is None,
                                      effort=effort, tools=tools, mode=mode, job=job,
                                      deny=deny))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task, got, queued


async def index(_: web.Request) -> web.Response:
    # no-store: страница целиком лежит в образе, и после раскатки вкладка обязана
    # взять новую. Валидаторов у ответа нет, поэтому без этого заголовка браузер
    # вправе отдать свою копию, и человек сидит на прошлой версии панели.
    res = web.Response(text=PAGE.replace("<title>claude</title>", f"<title>{title()}</title>"),
                       content_type="text/html", headers={"Cache-Control": "no-store"})
    # Страница — 225 КБ одним куском: весь CSS и весь скрипт инлайном, сборки нет.
    # Под gzip это 70 КБ, и качается она на каждое открытие вкладки (`no-store` выше).
    # Сжатие тут, а не в Traefik: ассистент ходит и мимо него, прямо в порт.
    res.enable_compression()
    return res


async def api_models(_: web.Request) -> web.Response:
    return web.json_response(await account.models())


async def api_projects(_: web.Request) -> web.Response:
    """Проекты и число сессий у каждого.

    Число нужно свёрнутой строке дерева, и считается оно перечислением каталога. Списки
    сессий панель берёт отдельно и только у раскрытых: там на каждую строку приходится
    чтение транскрипта ради заголовка, и тянуть это для всех проектов раз в пятнадцать
    секунд незачем.
    """
    return web.json_response(
        [{"name": p.name, "path": str(p), "sessions": sessions.count(str(p))}
         for p in sessions.projects()]
    )


async def api_skills(req: web.Request) -> web.Response:
    # Проект проверяем тем же `_project`: путь уходит в glob, и чужие каталоги тут
    # читать нечего. Панель со снесённым проектом получит 400 и останется без
    # подсказки — предлагать ей скиллы всё равно некуда.
    project = req.query.get("project") or ""
    return web.json_response(skills(_project(project) if project else ""))


# Файлы скилла `handoff`: `<проект>--<задача>.md`, том переживает рестарт контейнера.
HANDOFF = Path("/root/.claude/handoff")


async def api_handoff(req: web.Request) -> web.Response:
    """Свежий handoff проекта, записанный не раньше `since`. Кнопке передачи нужен путь,
    а не текст ответа: имя файла придумывает модель, и из ответа его пришлось бы выуживать.
    """
    project = Path(_project(req.query.get("project") or "")).name
    since = float(req.query.get("since") or 0)
    files = [f for f in HANDOFF.glob(f"{project}--*.md") if f.stat().st_mtime >= since]
    newest = max(files, key=lambda f: f.stat().st_mtime, default=None)
    return web.json_response({"path": str(newest) if newest else None})


def _row(sid: str, title: str, age: float, **extra) -> dict:
    """Строка списка сессий. Общая и для списка, и для поиска — в панели это один
    и тот же элемент, отличается только четвёртое поле."""
    return {"id": sid, "title": title or sid, "ago": sessions.ago(age), **extra}


async def api_sessions(req: web.Request) -> web.Response:
    # Диск, а не asyncio: заголовок сессии читается из транскрипта целиком, а он
    # бывает на десятки мегабайт — в общем event loop это заморозило бы long-poll.
    project = req.query.get("project", "")
    found = await asyncio.to_thread(sessions.recent, project, 30)
    # Размер сессии в строке не показываем: ставили его как предупреждение «откроется
    # дольше», а разбор 4 МБ занимает 35 мс — предупреждать не о чем. Снят 2026-09-21.
    return web.json_response([_row(sid, title, age) for sid, title, age in found])


async def api_name(req: web.Request) -> web.Response:
    """Имя сессии из панели — то же, что `/name` в Telegram, тот же ключ в `state`.

    Id проверяем тем же `SESSION_RE`, что и запуск: из него собирается ключ в базе, и
    принимать туда произвольную строку от браузера незачем. Пустое имя снимает ключ.
    """
    data = await req.json()
    sid = data.get("session") or ""
    if not transcript.SESSION_RE.match(sid):
        return web.json_response({"error": "bad session"}, status=400)
    store.set_name(sid, (data.get("name") or "").strip())
    return web.json_response({"ok": True})


async def api_stream(req: web.Request) -> web.StreamResponse:
    """Хвост транскрипта, пока панель открыта: сервер сам говорит о новых строках.

    Оффсет едет в `id:` каждого кадра. Браузер при обрыве переподключается сам и
    возвращает его в `Last-Event-ID` — поэтому переподключение продолжает с места,
    хотя адрес потока остался прежним и `from` в нём давно устарел.

    Отсутствие файла — нормальное состояние, а не ошибка: id новой сессии известен
    раньше, чем claude успевает создать транскрипт. Поток просто ждёт.
    """
    path = _path(req.query.get("project", ""), req.query.get("id", ""))
    off = _int(req.headers.get("Last-Event-ID") or req.query.get("from"))
    res = web.StreamResponse(headers={
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-store",
        # Traefik ответ не собирает, но заголовок стоит копейку и страхует от прокси,
        # который решит иначе: тогда панель молчала бы до конца потока, то есть всегда.
        "X-Accel-Buffering": "no",
    })
    await res.prepare(req)
    idle = 0
    sid = req.query.get("id", "")
    sent_stat = None
    try:
        while True:
            found: list[dict] = []
            ctx = None
            reset = False
            try:
                size = path.stat().st_size
            except OSError:
                size = None  # транскрипта ещё нет, claude его вот-вот создаст
            if size is not None:
                # Файл короче нашего оффсета — его переписали или подменили. `seek`
                # за его конец молчит вечно, и панель выглядит зависшей при живом
                # потоке. Читаем сначала и просим панель очистить лог: показанное
                # относится к прежнему содержимому файла и уже неверно.
                if size < off:
                    off, reset = 0, True
                # Диск в потоке: первый заход читает сессию целиком, а она бывает на
                # десятки мегабайт — в общем event loop это заморозило бы все панели.
                off, found, ctx = await asyncio.to_thread(transcript.items, path, off)
            if found or ctx:
                body = json.dumps({"next": off, "items": found, "ctx": ctx,
                                   "reset": reset})
                await res.write(f"id: {off}\ndata: {body}\n\n".encode())
            if found:
                idle = 0
                continue  # кусок мог упереться в CHUNK — дочитываем без паузы
            # Итог прогона — только когда транскрипт дочитан: строка встаёт под последним
            # ответом, а не посреди истории. Чтение по ключу из базы на каждом тике стоит
            # микросекунды; так итог доезжает и сразу после прогона, и после F5.
            if (stat := store.stat_of(sid)) != sent_stat:
                sent_stat = stat
                await res.write(f"event: stat\ndata: {json.dumps(stat)}\n\n".encode())
            # Комментарий раз в ~20 секунд: молчащее соединение рвут и прокси, и
            # мобильная сеть, а браузер комментарий молча выбрасывает.
            if (idle := idle + 1) % PING_EVERY == 0:
                await res.write(b": ping\n\n")
            await asyncio.sleep(TAIL_TICK)
    except ConnectionResetError:
        pass  # вкладку закрыли — обычный конец потока, а не сбой
    return res


async def api_search(req: web.Request) -> web.Response:
    """Поиск по сессиям. Без `project` — по всем сразу: панель спрашивает «где я это
    обсуждал», а не «есть ли это здесь».

    Диск в потоке: скан транскриптов одного проекта — 160–230 мс на живом инстансе.
    Проекты опрашиваем параллельно, иначе четыре штуки складываются в секунду, и дебаунс
    в 300 мс перестаёт спасать.

    Строки несут `project`: у панели они лежат одним списком, и открыть сессию она может
    только зная, в каком каталоге её продолжать.
    """
    q = req.query.get("q", "")
    project = req.query.get("project", "")
    cwds = [project] if project else [str(x) for x in sessions.projects()]
    lists = await asyncio.gather(*(asyncio.to_thread(sessions.search, c, q, 20)
                                   for c in cwds))
    rows = [(age, sid, title, snip, cwd)
            for cwd, found in zip(cwds, lists, strict=True) for sid, title, age, snip in found]
    rows.sort()   # по возрасту: свежее сверху, как и в дереве
    return web.json_response([_row(sid, title, age, snippet=snip, project=cwd)
                              for age, sid, title, snip, cwd in rows[:20]])


async def api_drop(req: web.Request) -> web.Response:
    """Удалить одну сессию со всеми следами — кнопка в строке списка.

    Только POST и только с id, прошедшим `SESSION_RE`: из него собирается путь к файлу,
    который тут же удаляется.

    Живую сессию отбиваем 409. В `purge` от неё защищает mtime транскрипта — работающая
    сессия под порог возраста не попадает, — а здесь порога нет вовсе, поэтому проверка
    своя: `runner.active()` знает сессию каждого идущего прогона, чей бы он ни был.
    """
    data = await req.json()
    sid = data.get("session") or ""
    path = _path(data.get("project", ""), sid)
    if not path.is_file():
        return web.json_response({"error": "нет такой сессии"}, status=404)
    if any(r["session"] == sid for r in runner.active()):
        return web.json_response({"error": "над сессией идёт прогон"}, status=409)
    killed = await sessions.run_drop([{"id": sid, "project": path.parent.name,
                                       "bytes": path.stat().st_size}])
    log.info("drop: сессия %s, снесено %s", sid, killed)
    return web.json_response(killed)


async def api_status(_: web.Request) -> web.Response:
    """Живые запуски и упавшие прогоны. Запуски берутся из тех же `runner._runs`,
    что у Telegram, и несут id сессии — по нему панель узнаёт свой сеанс, даже если
    его гоняют из топика под другим скоупом.

    Общая модель — оттуда же, откуда её берёт `_drive` при пустом выборе в панели.
    Без неё в селекте стояло безымянное «модель», и что именно поедет в claude,
    из панели было не видно.

    Лимиты подписки едут тем же ответом, а не своим роутом: он уже опрашивается
    раз в три секунды, а `account.limits` держит свой минутный кеш — выходит один
    запрос в API на минуту на все открытые вкладки.
    """
    return web.json_response({"runs": runner.active(), "errors": _errors,
                              "local": _local,
                              "queued": runner.waiting(),
                              "suggest": runner.suggestions(),
                              "auth": account.auth(),
                              "limits": await account.limits(busy=bool(runner.active())),
                              "model": await account.resolve_model(
                                  store.get("model") or runner.default_model())})


async def api_prompt(req: web.Request) -> web.Response:
    data = await req.json()
    prompt = (data.get("prompt") or "").strip()
    pane = data.get("pane") or ""
    session_id = data.get("session") or None
    if not prompt or not PANE_RE.match(pane):
        raise web.HTTPBadRequest(text="нужны prompt и pane")
    if session_id and not transcript.SESSION_RE.match(session_id):
        raise web.HTTPBadRequest(text="плохой id сессии")
    model = (data.get("model") or "").strip() or None
    if model and not runner.MODEL_RE.match(model):
        raise web.HTTPBadRequest(text="плохое имя модели")
    effort = (data.get("effort") or "").strip() or None
    if effort and effort not in runner.EFFORTS:
        raise web.HTTPBadRequest(text="плохое усилие")
    try:
        tools = runner.check_tools(data.get("tools"))
    except ValueError as err:
        raise web.HTTPBadRequest(text=str(err)) from err
    project = _project(data.get("project") or "")

    # Человек в панели: задача может поправить свои `*.md`, см. `runner.EDIT`.
    _, got, queued = launch(pane, prompt, project, session_id, model, effort, tools,
                            mode=runner.EDIT)
    if queued:
        # Ждать нечего: прогон начнётся после предыдущего, а id новой сессии панель
        # подберёт из /api/status по своему скоупу — в том числе после F5.
        return web.json_response({"queued": queued, "session": session_id})
    try:
        sid = await asyncio.wait_for(asyncio.shield(got), INIT_TIMEOUT)
    except TimeoutError:
        sid = None
    return web.json_response({"session": sid})


async def api_login(_: web.Request) -> web.Response:
    """Начать вход: поднять `claude auth login` в pty и отдать ссылку.

    Вход один на инстанс и живёт в `runner` — тут только вторая дорога к нему, рядом с
    `/login` в Telegram. Ждать код в этом же запросе нельзя: человек уходит в браузер и возвращается
    через минуту, а держать ради этого соединение незачем.
    """
    url, _ = await runner.login_start("web")
    if not url:
        return web.json_response({"error": "claude не отдал ссылку"}, status=502)
    return web.json_response({"url": url})


async def api_logout(_: web.Request) -> web.Response:
    """Выйти из аккаунта: `claude auth logout`, как `/logout` в Telegram. Ключ один на инстанс."""
    rc, out = await runner.cli("auth", "logout")
    log.info("logout из панели: rc=%s", rc)
    return web.json_response({"ok": rc == 0, "detail": out}, status=200 if rc == 0 else 502)


async def api_key(req: web.Request) -> web.Response:
    """Вход по ключу API: адрес прокси, ключ и заголовки. Пустой ключ — снять ключ.

    Ключ ложится в `settings.json` claude (см. `account.SETTINGS`) и действует со
    следующего прогона, без рестарта. Ключ из `.env` контейнера отсюда не снять — он
    не наш, — об этом и говорим, а не делаем вид, что вышли.
    """
    data = await req.json()
    url = (data.get("url") or "").strip()
    api_key = (data.get("key") or "").strip()
    headers = (data.get("headers") or "").strip()
    if not api_key:
        account.save_key("", "", "")
        left = account.key()
        log.info("ключ API снят из панели, остался: %s", left.get("source") or "нет")
        return web.json_response({"ok": True, "env": left.get("source") == "env"})
    if url and urlsplit(url).scheme not in ("http", "https"):
        return web.json_response({"error": "адрес — http(s)://…"}, status=400)
    if any(c.isspace() for c in api_key):
        return web.json_response({"error": "в ключе пробелы или переносы"}, status=400)
    if err := await account.check_key(url, api_key, headers):
        return web.json_response({"error": err}, status=400)
    account.save_key(url, api_key, headers)
    log.info("ключ API подключён из панели: %s", account.key().get("host"))
    return web.json_response({"ok": True})


async def api_login_code(req: web.Request) -> web.Response:
    """Код из браузера. Успех определяет сам `Login` — по появлению файла с ключом."""
    if not runner.login_owner():
        return web.json_response({"error": "вход не начат"}, status=409)
    code = ((await req.json()).get("code") or "").strip()
    if not code:
        return web.json_response({"error": "нужен код"}, status=400)
    got = await runner.login_submit(code)
    if got is None:   # пока читали тело, вход сняли
        return web.json_response({"error": "вход не начат"}, status=409)
    ok, detail = got
    log.info("login из панели: %s", "успех" if ok else detail[:200])
    return web.json_response({"ok": ok, "detail": detail})


async def api_cron(_: web.Request) -> web.Response:
    """Расписание для вкладки шторки: задачи, следующий и последний запуск.
    Файл перечитывается здесь же, если менялся, — правка видна без ожидания цикла."""
    return web.json_response(await asyncio.to_thread(cron.listing))


async def api_cron_run(req: web.Request) -> web.Response:
    """Запустить задачу сейчас, мимо расписания. Выключенную тоже: кнопка — это
    «прогнать руками», а не «включить»."""
    data = await req.json()
    job = cron.find(data.get("name") or "")
    if job is None:
        raise web.HTTPNotFound(text="нет такой задачи")
    if job.error:
        raise web.HTTPBadRequest(text=job.error)
    if why := cron.start(job, launch):
        raise web.HTTPConflict(text=why)
    return web.json_response({"ok": True})


async def api_hook(req: web.Request) -> web.Response:
    """Сигнал «есть новое» для задачи с `hook` (`cron.wake`). Тело не читается: данные задача
    берёт сама, своим ключом, и права отправителя на неё не переходят. Токен — `HOOK_TOKEN`, не
    вход панели: снаружи сюда пускает только этот путь, без SSO. Нет токена — вход закрыт."""
    token = os.environ.get("HOOK_TOKEN", "")
    if not token or not hmac.compare_digest(req.headers.get("Authorization", "").encode(),
                                            f"Bearer {token}".encode()):
        raise web.HTTPUnauthorized(text="нужен токен сигнала")
    job = cron.find(req.match_info["name"])
    if job is None or not job.hook or job.error:
        raise web.HTTPNotFound(text="нет задачи с сигналом")
    note = cron.wake(job, launch) if job.enabled else "задача выключена"
    return web.json_response({"note": note}, status=202)


async def api_board(_: web.Request) -> web.Response:
    """Доска для вкладки шторки: открытые карточки и закрытые за три дня, с историей."""
    return web.json_response({"cards": board.listing(), "names": cron.names()})


async def api_board_act(req: web.Request) -> web.Response:
    """Действие человека на доске (`board.act`): ему можно всё, права не проверяются."""
    try:
        cron.poke(board.act(await req.json(), cron.names()))
    except ValueError as err:
        raise web.HTTPBadRequest(text=str(err)) from None
    return web.json_response({"ok": True})


async def api_cron_toggle(req: web.Request) -> web.Response:
    data = await req.json()
    try:
        on = await asyncio.to_thread(cron.toggle, data.get("name") or "")
    except ValueError as err:
        raise web.HTTPBadRequest(text=str(err)) from None
    return web.json_response({"enabled": on})


async def api_cancel(req: web.Request) -> web.Response:
    data = await req.json()
    pane = data.get("pane") or ""
    if not PANE_RE.match(pane):
        raise web.HTTPBadRequest(text="нужен pane")
    _stopping.add(f"web:{pane}")
    stopped, dropped = await runner.cancel(f"web:{pane}", queue=False)
    return web.json_response({"stopped": stopped, "dropped": dropped})


def build() -> web.Application:
    # client_max_size — предел на тело запроса. По умолчанию у aiohttp мегабайт, и
    # загрузка файла падала бы с 413 раньше нашего кода.
    app = web.Application(client_max_size=files.MAX_UPLOAD)
    app.add_routes([
        web.get("/", index),
        web.get("/api/models", api_models),
        web.get("/api/projects", api_projects),
        web.get("/api/skills", api_skills),
        web.get("/api/sessions", api_sessions),
        web.post("/api/name", api_name),
        web.get("/api/search", api_search),
        web.get("/api/roots", files.api_roots),
        web.get("/api/files", files.api_files),
        web.get("/api/file", files.api_file),
        web.get("/api/raw", files.api_raw),
        web.post("/api/file", files.api_save),
        web.post("/api/new", files.api_new),
        web.post("/api/rm", files.api_rm),
        web.post("/api/mv", files.api_mv),
        web.post("/api/drop", api_drop),
        web.get("/api/stream", api_stream),
        web.get("/api/status", api_status),
        web.post("/api/prompt", api_prompt),
        web.post("/api/upload", files.api_upload),
        web.post("/api/cancel", api_cancel),
        web.get("/api/cron", api_cron),
        web.post("/api/cron/run", api_cron_run),
        web.post("/api/cron/toggle", api_cron_toggle),
        web.get("/api/board", api_board),
        web.post("/api/board", api_board_act),
        web.post("/hook/{name}", api_hook),
        web.post("/api/login", api_login),
        web.post("/api/login/code", api_login_code),
        web.post("/api/logout", api_logout),
        web.post("/api/key", api_key),
        web.get("/api/handoff", api_handoff),
        web.get("/api/browser/tabs", browser.api_tabs),
        web.get("/api/browser/ws", browser.api_ws),
        web.post("/api/browser/new", browser.api_new),
        web.post("/api/browser/close", browser.api_close),
        web.post("/api/browser/log", browser.api_log),
    ])
    return app


async def start(port: int) -> None:
    site = web.AppRunner(build())
    await site.setup()
    await web.TCPSite(site, "0.0.0.0", port).start()
    log.info("webui на :%d", port)
