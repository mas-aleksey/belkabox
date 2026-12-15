"""Промпты по расписанию: файл `/data/schedule.json`, цикл раз в минуту, вкладка в шторке.

Файл — единственный источник. Его правят claude изнутри песочницы и человек в редакторе
панели, поэтому он перечитывается на каждом тике, когда сменились mtime или размер:
создать, поправить и удалить задачу можно без рестарта.

```json
[{"name": "porto", "cron": "0 9 * * *", "prompt": "/porto-digest",
  "project": "/projects", "model": "sonnet", "effort": "low",
  "tools": ["Skill", "Bash"], "enabled": true}]
```

Обязательны `name`, `prompt` и `cron` или `hook`. Время — локальное время контейнера (`TZ`).
`tools`: нет ключа — все инструменты, `[]` — ни одного (см. `runner.tool_args`).
`deny` — правила запрета только планового запуска, например `["Bash(python3 x.py send:*)"]`:
ответ человека в топике продолжает разговор уже без них. Так задача ставит карточку сама, а
отправку из того же списка разрешений делает только после «да».
`project` — путь, имя или путь от `/projects`; папка задачи (`tasks/<имя>`) идёт в контейнере.
`mode` — `dontAsk` или `bypassPermissions` (`runner.MODES`), по умолчанию задаче первое,
остальным второе.
`check` — команда перед запуском, у задачи — в её контейнере. Пустой вывод — запуска нет и
модель не тратится, непустой дописывается к промпту. Ненулевой код — ошибка запуска.
Вывод хранится до удачного запуска: упал запуск или бот перезапустился посреди него — вывод
едет в промпт следующего вместе с новым, не больше `TRIES` раз.
`notify: true` — последнее сообщение разговора уходит в Telegram со ссылкой, ответ на него
продолжает разговор. Сообщение «-» или пустое — тишина.
`hook` — будить задачу сигналом `POST /hook/<name>` (`webui.api_hook`): `true` — в любой час,
`"8-21"` — только в эти часы, сигнал в другие отбрасывается. Без `cron` задача живёт только
сигналами. Сигнал без данных: что нового, задача узнаёт сама, в `check`. Сигналы склеиваются:
первый ставит запуск через `HOOK_DELAY`, следующие до него ничего не добавляют, сигнал во время
запуска даёт один повтор после него. Ключ повтора (`Idempotency-Key`) поэтому не нужен.
`cards` — права задачи на доске (`board`): `{"to": [...], "gate": true, "pool": "имя"}`.
Действия задачи на доске бот применяет до и после `check` и после запуска, новое на доске
едет в промпт вместе с выводом `check`.
`each: N` — задача по ключам: каждая строка вывода `check` — JSON `{"key", "text"}`, и на
каждый ключ свой прогон, одновременно не больше `N` (`_fan`). Ключ — своя сессия: следующий
текст того же ключа продолжает её. Ключи, чьи прогоны идут, `check` получает в `EACH_BUSY`
через пробел и пропускает их. Из очереди `cards.pool` задача берёт до `N` карточек.
Первая строка сообщения прогону — `слот K`, K от 0 до N−1: место среди идущих сейчас, свободное
у двух одновременных прогонов разное. По нему прогон берёт себе общий ресурс, например базу тестов.

Запуск идёт той же дорогой, что промпт из панели (`webui.launch`), в скоуп
`web:cron-<name>`: прогон виден в `/api/status`, останавливается тем же «стоп», сессия
ложится в общий список. Каждый запуск — новая сессия.

Чего нет сознательно:
- догона: бот лежал в нужную минуту — запуск пропал;
- очереди: прошлый запуск задачи ещё идёт — новый по расписанию пропускается, а не копится;
- результата в Telegram без `notify`: итог читается в сессии.

Битый файл не останавливает расписание: работает последняя исправная версия, ошибка видна
во вкладке. Битая задача выключает только себя.
"""

import asyncio
import dataclasses
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import board
import runner
import sessions
import store

log = logging.getLogger("belkabox.cron")

SCHEDULE = Path("/data/schedule.json")
# Префикс панели: скоуп прогона `web:cron-<name>`, и `webui.PANE_RE` его пропускает.
PANE = "cron-"
NAME_RE = re.compile(r"[0-9a-zA-Z-]{1,40}\Z")
FIELDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
KEYS = {"name", "cron", "prompt", "project", "model", "effort", "tools", "enabled",
        "mode", "check", "notify", "hook", "cards", "deny", "each"}
# Дальше этого `next_run` не ищет: `0 0 30 2 *` не наступит никогда, и без предела
# поиск крутился бы бесконечно.
HORIZON = timedelta(days=5 * 366)


@dataclasses.dataclass(frozen=True)
class Spec:
    minutes: frozenset
    hours: frozenset
    days: frozenset
    months: frozenset
    weekdays: frozenset  # 0 — воскресенье, 7 сведено к 0
    any_day: bool
    any_weekday: bool


def _field(text: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        rng, slash, step_s = part.partition("/")
        step = int(step_s) if slash else 1
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-", 1))
        else:
            # `5/15` в cron — «с пятой, каждые пятнадцать», то есть до конца диапазона.
            a = int(rng)
            b = hi if slash else a
        if not lo <= a <= b <= hi or step < 1:
            raise ValueError
        out.update(range(a, b + 1, step))
    return out


def parse(expr: object) -> Spec:
    """Пять полей cron: минута, час, день месяца, месяц, день недели.
    Числа, `*`, списки через запятую, диапазоны и шаг. Имён (`mon`, `jan`) нет."""
    parts = expr.split() if isinstance(expr, str) else []
    if len(parts) != 5:
        raise ValueError("cron — пять полей: минута час день месяц день_недели")
    try:
        sets = [_field(p, lo, hi) for p, (lo, hi) in zip(parts, FIELDS, strict=True)]
    except ValueError:
        raise ValueError(f"не разобрать cron «{expr}»") from None
    return Spec(frozenset(sets[0]), frozenset(sets[1]), frozenset(sets[2]),
                frozenset(sets[3]), frozenset(d % 7 for d in sets[4]),
                parts[2] == "*", parts[4] == "*")


def _day_ok(spec: Spec, dt: datetime) -> bool:
    if dt.month not in spec.months:
        return False
    dom = dt.day in spec.days
    dow = (dt.weekday() + 1) % 7 in spec.weekdays
    # Как в cron: если ограничены оба поля, хватает любого из них.
    if spec.any_day or spec.any_weekday:
        return dom and dow
    return dom or dow


def matches(spec: Spec, dt: datetime) -> bool:
    return dt.minute in spec.minutes and dt.hour in spec.hours and _day_ok(spec, dt)


def next_run(spec: Spec, after: datetime) -> datetime | None:
    """Ближайшая минута строго после `after`. Шагает днями и часами, а не минутами:
    иначе задача раз в год стоила бы полмиллиона итераций на каждый опрос вкладки."""
    t = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    end = after + HORIZON
    while t <= end:
        if not _day_ok(spec, t):
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
        elif t.hour not in spec.hours:
            t = (t + timedelta(hours=1)).replace(minute=0)
        elif t.minute not in spec.minutes:
            t += timedelta(minutes=1)
        else:
            return t
    return None


@dataclasses.dataclass
class Job:
    name: str
    cron: str = ""
    prompt: str = ""
    project: str = ""
    model: str | None = None
    effort: str | None = None
    tools: list[str] | None = None
    deny: list[str] = dataclasses.field(default_factory=list)
    enabled: bool = True
    mode: str | None = None
    check: str | None = None
    notify: bool = False
    hook: frozenset | None = None  # часы, когда сигнал будит задачу; None — сигналом не будится
    cards: dict = dataclasses.field(default_factory=dict)  # права на доске, `board.apply`
    each: int | None = None  # прогон на ключ из вывода `check`, не больше стольких сразу
    spec: Spec | None = None
    error: str = ""


def _opt_str(item: dict, key: str) -> str | None:
    value = item.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} — строка")
    return value or None


def _job(item: object, i: int, seen: set[str]) -> Job:
    if not isinstance(item, dict):
        return Job(name=f"#{i}", error="задача — объект {...}")
    name = item.get("name")
    job = Job(name=name if isinstance(name, str) and NAME_RE.match(name) else f"#{i}",
              cron=str(item.get("cron") or ""), prompt=str(item.get("prompt") or ""),
              project=str(item.get("project") or ""))
    try:
        if job.name != name:
            raise ValueError("name — латиница, цифры и дефис, до 40 знаков")
        if name in seen:
            raise ValueError("имя уже занято другой задачей")
        seen.add(name)
        if extra := sorted(set(item) - KEYS):
            raise ValueError(f"незнакомые поля: {', '.join(extra)}")
        hook = item.get("hook")
        if hook is True:
            job.hook = frozenset(range(24))
        elif isinstance(hook, str):
            try:
                job.hook = frozenset(_field(hook, 0, 23))
            except ValueError:
                raise ValueError("hook — true или часы, например «8-21»") from None
        elif hook not in (None, False):
            raise ValueError("hook — true или часы, например «8-21»")
        job.spec = parse(item.get("cron")) if item.get("cron") or not job.hook else None
        if not isinstance(item.get("prompt"), str) or not item["prompt"].strip():
            raise ValueError("prompt — непустая строка")
        _opt_str(item, "project")
        job.model = _opt_str(item, "model")
        if job.model and not runner.MODEL_RE.match(job.model):
            raise ValueError("плохое имя модели")
        job.effort = _opt_str(item, "effort")
        if job.effort and job.effort not in runner.EFFORTS:
            raise ValueError(f"effort — одно из: {', '.join(runner.EFFORTS)}")
        job.tools = runner.check_tools(item.get("tools"))
        job.deny = item.get("deny", [])
        if not isinstance(job.deny, list) or not all(isinstance(r, str) and r.strip()
                                                     for r in job.deny):
            raise ValueError("deny — список правил, например [\"Bash(python3 x.py send:*)\"]")
        job.enabled = item.get("enabled", True)
        if not isinstance(job.enabled, bool):
            raise ValueError("enabled — true или false")
        job.mode = _opt_str(item, "mode")
        if job.mode and job.mode not in runner.MODES:
            raise ValueError(f"mode — одно из: {', '.join(runner.MODES)}")
        job.check = _opt_str(item, "check")
        job.each = item.get("each")
        if job.each is not None and not (type(job.each) is int and 1 <= job.each <= 10 and job.check):
            raise ValueError("each — число 1–10, только вместе с check")
        job.notify = item.get("notify", False)
        if not isinstance(job.notify, bool):
            raise ValueError("notify — true или false")
        job.cards = _cards_of(item.get("cards", {}))
    except ValueError as err:
        job.error = str(err)
    return job


def _cards_of(cards: object) -> dict:
    to = cards.get("to", []) if isinstance(cards, dict) else None
    pool = cards.get("pool") if isinstance(cards, dict) else None
    if (not isinstance(cards, dict) or set(cards) - {"to", "gate", "pool"}
            or not isinstance(to, list)
            or not all(t == board.HUMAN or (isinstance(t, str) and NAME_RE.match(t)) for t in to)
            or not isinstance(cards.get("gate", False), bool)
            or (pool is not None and not (isinstance(pool, str) and NAME_RE.match(pool)))):
        raise ValueError(f"cards — {{\"to\": [задачи, очереди, «{board.HUMAN}»], "
                         f"\"gate\": true|false, \"pool\": \"имя очереди\"}}")
    return cards


# Разобранный файл и его отпечаток. Читают и цикл (event loop), и вкладка (через
# `to_thread`) — отсюда лок.
_lock = threading.Lock()
_cache: dict = {"stamp": None, "jobs": [], "error": None}


def load() -> tuple[list[Job], str | None]:
    """Задачи и ошибка файла. Файл перечитывается, только если сменились mtime или размер.

    Битый файл не сбрасывает задачи: остаётся последняя исправная версия, а отпечаток не
    запоминается — следующий вызов прочтёт файл снова. Так дописанный наполовину файл
    (claude пишет его не атомарно) подхватится, как только допишется.
    """
    with _lock:
        try:
            st = SCHEDULE.stat()
        except FileNotFoundError:
            _cache.update(stamp=None, jobs=[], error=None)
            return [], None
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == _cache["stamp"]:
            return _cache["jobs"], _cache["error"]
        try:
            raw = json.loads(SCHEDULE.read_text(encoding="utf-8").strip() or "[]")
            if not isinstance(raw, list):
                raise ValueError("ожидался список задач [...]")
        except (OSError, ValueError) as err:
            error = f"{SCHEDULE.name}: {err}"
            if error != _cache["error"]:
                log.warning("расписание не прочитано, работает прежнее: %s", error)
            _cache["error"] = error
            return _cache["jobs"], error
        seen: set[str] = set()
        jobs = [_job(item, i, seen) for i, item in enumerate(raw, 1)]
        for j in jobs:  # очередь с именем задачи: карточки «ей» ушли бы не туда
            if not j.error and j.cards.get("pool") in seen:
                j.error = "cards.pool совпадает с именем задачи"
        _cache.update(stamp=stamp, jobs=jobs, error=None)
        log.info("расписание: %d задач", len(jobs))
        return jobs, None


def find(name: str) -> Job | None:
    return next((j for j in load()[0] if j.name == name), None)


def toggle(name: str) -> bool:
    """Включить или выключить задачу правкой файла. Пишем на месте, а не через rename:
    так файл сохраняет владельца, и редактор панели увидит новую версию по mtime."""
    with _lock:
        try:
            raw = json.loads(SCHEDULE.read_text(encoding="utf-8").strip() or "[]")
        except FileNotFoundError:
            raise ValueError("файла расписания нет") from None
        except ValueError as err:
            raise ValueError(f"в файле ошибка, сначала поправь её: {err}") from None
        for item in raw if isinstance(raw, list) else []:
            if isinstance(item, dict) and item.get("name") == name:
                item["enabled"] = item.get("enabled", True) is False
                SCHEDULE.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                                    encoding="utf-8")
                return item["enabled"]
    raise ValueError("нет такой задачи")


def project_of(raw: str) -> str:
    """Каталог запуска: путь, имя или путь от `/projects` (`tasks/<имя>`). Пусто — тот же
    проект по умолчанию, что у Telegram: первый в списке."""
    found = sessions.projects()
    if not raw:
        return str(found[0] if found else sessions.PROJECTS_DIR)
    raw = raw.rstrip("/")
    for p in found:
        if raw == p.name or str(p) in (raw, str(sessions.PROJECTS_DIR / raw)):
            return str(p)
    raise ValueError(f"нет такого проекта: {raw}")


def _key(name: str) -> str:
    return f"cron:{name}"


def last(name: str) -> dict | None:
    """Последний запуск: `at`, `project`, `session`, а по окончании — `end` и `error`.
    Без `end` и без живого прогона — запуск оборвал рестарт бота."""
    try:
        return json.loads(store.get(_key(name)) or "null")
    except ValueError:
        return None


def _record(name: str, rec: dict) -> None:
    store.put(_key(name), json.dumps(rec, ensure_ascii=False))


# Вывод check, с которым запуск ещё не прошёл: `{"text", "tries"}`. Проверка уже отметила
# его увиденным, и без этого упавший запуск терял бы письма навсегда. Ограничение попыток —
# чтобы вывод, на котором модель падает всегда, не крутился вечно: после последней он уходит
# в уведомление как есть.
TRIES = 3


def _held_key(name: str) -> str:
    return f"cron:{name}:held"  # в имени задачи двоеточия нет, с `_key` не пересечётся


# Задачи, чей запуск идёт: ставится до старта прогона, иначе двойной клик по «▶» успел бы
# запустить два раньше, чем первый займёт очередь панели.
_running: set[str] = set()
_tasks: set[asyncio.Task] = set()
# Куда слать итог при `notify`: `(задача, текст, проект, сессия)`. Ставит бот на старте —
# Telegram живёт в нём, а не здесь. Пусто — слать некуда, тишина.
NOTIFY = None


def start(job: Job, launch) -> str:
    """Запустить задачу. Пустая строка — запущена, иначе причина отказа."""
    if job.name in _running or runner.ahead(f"web:{PANE}{job.name}"):
        return "прошлый запуск ещё идёт"
    try:
        project = project_of(job.project)
    except ValueError as err:
        now = time.time()
        _record(job.name, {"at": now, "end": now, "error": str(err)})
        return str(err)
    _running.add(job.name)
    task = asyncio.create_task(_fire(job, project, launch))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return ""


async def _cards(job: Job, project: str, news: bool = False, last: bool = False) -> str:
    """Действия задачи на доске — применить, получателей — разбудить, снимок для `card` —
    обновить. С `news` ещё и новое на доске для неё: текст к промпту. `last` — запуск
    кончился: освободившийся участник очереди будит себя, если в ней есть готовое."""
    text = ""
    try:
        wake, human = board.ingest(job.name, project, job.cards)
        if news:
            text = board.news(job.name, job.cards, job.each or 1)
        board.snapshot(job.name, project, job.cards)
        pool = job.cards.get("pool")
        free = last and pool and board.busy(job.name) < (job.each or 1) and board.queued(pool)
        poke(wake | {job.name} if free else wake - {job.name})
        await board.tell(human)
    except Exception:
        log.exception("доска: %s", job.name)
    return text


async def _fire(job: Job, project: str, launch) -> None:
    if job.each:
        return await _fan(job, project, launch)
    rec: dict = {"at": time.time(), "project": project}
    held = None
    try:
        prompt = job.prompt
        out = ""
        if job.check:
            await _cards(job, project)  # хвосты прошлого запуска — до того, как check их увидит
            rc, out = await runner.check(job.check, project, job=job.name)
            if rc:
                raise RuntimeError(f"check, код {rc}: {out[-2000:]}")
        news = await _cards(job, project, news=True)
        kept = json.loads(store.get(_held_key(job.name)) or "null") or {"text": "", "tries": 0}
        out = "\n\n".join(t for t in (kept["text"], out, news) if t)
        # Пустая проверка не трогает историю: раз в 15 минут она затёрла бы последний
        # настоящий запуск.
        if job.check and not out:
            log.info("расписание: %s — check пуст, без запуска", job.name)
            return
        if out:
            # До запуска, а не после ошибки: рестарт бота посреди прогона ошибки не даст.
            held = {"text": out, "tries": kept["tries"] + 1}
            store.put(_held_key(job.name), json.dumps(held, ensure_ascii=False))
            prompt += "\n\n" + out
        _record(job.name, rec)
        task, got, _ = launch(PANE + job.name, prompt, project, None,
                              job.model, job.effort, job.tools, mode=job.mode, job=job.name,
                              deny=job.deny)
        # Сессию пишем, как только она известна: вкладка даёт ссылку и на идущий прогон.
        if sid := await asyncio.shield(got):
            store.mark_job_session(sid)
            rec["session"] = sid
            _record(job.name, rec)
        rec["error"] = await task
    except Exception as err:
        log.exception("расписание: запуск %s упал", job.name)
        rec["error"] = f"{type(err).__name__}: {err}"
    finally:
        if "error" in rec:
            rec["end"] = time.time()
            _record(job.name, rec)
        await _cards(job, project, last=True)
        _running.discard(job.name)
        if job.name in _again:
            _again.discard(job.name)
            wake(job, launch)
    note = ""
    if held and (not rec.get("error") or held["tries"] >= TRIES):
        store.put(_held_key(job.name), None)
        if rec.get("error"):
            log.warning("расписание: %s — вывод check сброшен после %d попыток", job.name, TRIES)
            note = f"Вывод проверки не разобран за {TRIES} запуска, больше не повторю:\n\n{held['text']}"
    elif held:
        note = f"Вывод проверки сохранён и уйдёт со следующим запуском, попытка {held['tries']} из {TRIES}."
    if job.notify:
        await _notify(job.name, rec, project, note)


# Задача с `each`: ключи, чьи прогоны идут, и их слоты. Свой `_running` у неё держит только check
# и раздачу, чтобы check шёл по расписанию и пока ключи работают.
_keys: dict[str, dict[str, int]] = {}


def _load(key: str) -> dict:
    return json.loads(store.get(key) or "null") or {}


async def _fan(job: Job, project: str, launch) -> None:
    """check, затем прогон на каждый ключ его вывода. Вывод ключа без свободного места или с
    упавшим прогоном ждёт в `held` по ключу, как у обычной задачи."""
    busy = _keys.setdefault(job.name, {})
    rec: dict = {"at": time.time(), "project": project}
    try:
        if news := await _cards(job, project, news=True):  # заодно добрать карточки до `each`
            log.info("расписание: %s — доска без прогона:\n%s", job.name, news)
        quoted = " ".join(sorted(busy))
        rc, out = await runner.check(f"export EACH_BUSY='{quoted}'; {job.check}", project, job=job.name)
        if rc:
            raise RuntimeError(f"check, код {rc}: {out[-2000:]}")
        await _cards(job, project)
        # Не словарь — вывод от тех времён, когда задача была без `each`: ключа у него нет.
        held = {k: v for k, v in _load(_held_key(job.name)).items() if isinstance(v, dict)}
        for line in filter(str.strip, out.splitlines()):
            try:
                item = json.loads(line)
                key, text = item["key"], item["text"]
            except (ValueError, KeyError, TypeError):
                key = text = None
            if not (isinstance(key, str) and NAME_RE.match(key) and isinstance(text, str)):
                raise RuntimeError(f"check: строка не {{\"key\", \"text\"}}: {line[:300]}")
            old = held.get(key, {"text": "", "tries": 0})
            held[key] = {"text": "\n\n".join(t for t in (old["text"], text) if t), "tries": old["tries"]}
        for key, h in held.items():
            if key in busy or len(busy) >= job.each:
                continue
            busy[key] = min(set(range(job.each)) - set(busy.values()))
            h["tries"] += 1
            task = asyncio.create_task(_item(job, project, launch, key, h["text"], h["tries"], busy[key]))
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)
        store.put(_held_key(job.name), json.dumps(held, ensure_ascii=False) if held else None)
    except Exception as err:
        log.exception("расписание: запуск %s упал", job.name)
        rec |= {"error": f"{type(err).__name__}: {err}", "end": time.time()}
        _record(job.name, rec)
        if job.notify:
            await _notify(job.name, rec, project)
    finally:
        _running.discard(job.name)
        if job.name in _again:
            _again.discard(job.name)
            wake(job, launch)


def _transcript(project: str, sid: str) -> Path:
    return sessions.TRANSCRIPTS / sessions.slug(project) / f"{sid}.jsonl"


async def _item(job: Job, project: str, launch, key: str, text: str, tries: int, slot: int) -> None:
    """Прогон одного ключа: продолжает его сессию, а её нет — начинает новую с промптом задачи.
    Сессию ключа автоочистка снесла — тоже новая.
    ponytail: карта ключ → сессия чистится только от снесённых сессий, ключей в ней столько,
    сколько их было за срок `JOB_SESSIONS_DAYS`."""
    name = f"{job.name}-{key}"
    rec: dict = {"at": time.time(), "project": project, "key": key}
    smap = f"cron:{job.name}:s"
    sid = _load(smap).get(key)
    if sid and not _transcript(project, sid).exists():
        sid = None
    try:
        _record(job.name, rec)
        said = f"слот {slot}\n{text}"
        task, got, _ = launch(PANE + name, said if sid else f"{job.prompt}\n\n{said}", project, sid,
                              job.model, job.effort, job.tools, mode=job.mode, job=job.name,
                              deny=job.deny)
        if sid := await asyncio.shield(got):
            store.mark_job_session(sid)
            rec["session"] = sid
            _record(job.name, rec)
            sids = {k: s for k, s in _load(smap).items() if _transcript(project, s).exists()}
            store.put(smap, json.dumps(sids | {key: sid}))
        rec["error"] = await task
    except Exception as err:
        log.exception("расписание: запуск %s упал", name)
        rec["error"] = f"{type(err).__name__}: {err}"
    finally:
        rec["end"] = time.time()
        _record(job.name, rec)
        _keys[job.name].pop(key, None)
        await _cards(job, project, last=True)
    held = _load(_held_key(job.name))
    note = ""
    if not rec.get("error") or tries >= TRIES:
        held.pop(key, None)
        if rec.get("error"):
            note = f"Вывод проверки не разобран за {TRIES} запуска, больше не повторю:\n\n{text}"
    else:
        note = f"Вывод проверки сохранён и уйдёт со следующим запуском, попытка {tries} из {TRIES}."
    store.put(_held_key(job.name), json.dumps(held, ensure_ascii=False) if held else None)
    if job.notify:
        await _notify(name, rec, project, note)


async def _notify(name: str, rec: dict, project: str, note: str = "") -> None:
    sid = rec.get("session")
    text = f"❌ {rec['error']}" + (f"\n\n{note}" if note else "") if rec.get("error") else ""
    if not text and sid:
        path = sessions.TRANSCRIPTS / sessions.slug(project) / f"{sid}.jsonl"
        text = await asyncio.to_thread(sessions.last_message, path) if path.exists() else ""
    if NOTIFY is None or not text or text == "-":
        return
    try:
        await NOTIFY(name, text, project, sid)
    except Exception:
        log.exception("расписание: notify %s не ушёл", name)


# Склейка сигналов: первый ставит запуск через `HOOK_DELAY` — письма приходят пачкой, и пять
# писем подряд дают один запуск. Задержка же и потолок: следующие сигналы её не двигают.
HOOK_DELAY = 20.0
_launch = None  # чем запускать задачу, которую будит доска; ставит `loop`
_waiting: set[str] = set()  # запуск по сигналу назначен, но ещё не начат
_again: set[str] = set()    # сигнал пришёл во время запуска — после него ещё один


def wake(job: Job, launch) -> str:
    """Сигнал для задачи с `hook`. Ответ — что с ним стало, для того, кто будил."""
    if datetime.now().hour not in job.hook:
        return "вне часов сигнала, подберёт расписание"
    if job.name in _running:
        _again.add(job.name)
        return "идёт запуск, повтор после него"
    if job.name not in _waiting:
        _waiting.add(job.name)
        asyncio.get_running_loop().call_later(HOOK_DELAY, _woken, job.name, launch)
    return "запуск назначен"


def _woken(name: str, launch) -> None:
    _waiting.discard(name)
    job = find(name)  # файл могли поправить, пока ждали
    if job and job.hook and job.enabled and not job.error:
        why = start(job, launch)
        log.info("сигнал: %s — %s", name, why or "запущена")


def names() -> list[str]:
    """Кому можно поставить карточку: задачи, очереди и человек."""
    jobs = [j for j in load()[0] if not j.error]
    return [*sorted({j.name for j in jobs} | {j.cards["pool"] for j in jobs if j.cards.get("pool")}),
            board.HUMAN]


def poke(names: set[str]) -> None:
    """Будить задачи с `hook` — по имени, а по очереди — свободных участников, сколько в
    ней готовых карточек. Без `hook` задача увидит карточку в свой запуск по расписанию."""
    if not names or _launch is None:
        return
    left: dict[str, int] = {}  # очередь → сколько ещё участников будить
    for j in load()[0]:
        if not (j.hook and j.enabled and not j.error):
            continue
        pool = j.cards.get("pool")
        if j.name not in names:
            if pool not in names or board.busy(j.name) >= (j.each or 1):
                continue
            left.setdefault(pool, len(board.queued(pool)))
            if not left[pool]:
                continue
            left[pool] -= 1
        log.info("доска: %s — %s", j.name, wake(j, _launch))


def tick(now: datetime, launch) -> None:
    for job in load()[0]:
        if job.enabled and not job.error and job.spec and matches(job.spec, now):
            why = start(job, launch)
            log.info("расписание: %s — %s", job.name, why or "запущена")


async def loop(launch) -> None:
    """Раз в минуту, в начале минуты. Пропущенные минуты (бот лежал, цикл стоял) не
    догоняются: проверяется только текущая. Весной поэтому пропадает час перевода."""
    global _launch
    _launch = launch
    done = datetime.fromtimestamp(time.time() // 60 * 60)
    while True:
        await asyncio.sleep(60 - time.time() % 60 + 0.2)
        now = datetime.fromtimestamp(time.time() // 60 * 60)
        # Местное время, а не epoch: осенью час повторяется, и второй его проход
        # запустил бы задачи из этого часа ещё раз.
        if now <= done:
            continue
        done = now
        try:
            tick(now, launch)
        except Exception:
            log.exception("расписание: тик упал")
        if now.minute == 0:
            task = asyncio.create_task(_purge_jobs())
            _tasks.add(task)
            task.add_done_callback(_tasks.discard)


async def _purge_jobs() -> None:
    try:
        if killed := await sessions.purge_jobs():
            log.info("автоочистка сессий задач: %s", killed)
    except Exception:
        log.exception("автоочистка сессий задач упала")


def listing() -> dict:
    """Всё для вкладки одним ответом."""
    jobs, error = load()
    now = datetime.now()
    rows = []
    for j in jobs:
        nxt = next_run(j.spec, now) if j.spec and j.enabled and not j.error else None
        rows.append({"name": j.name, "cron": j.cron, "prompt": j.prompt,
                     "project": j.project, "model": j.model, "effort": j.effort,
                     "tools": j.tools, "enabled": j.enabled, "error": j.error,
                     "mode": j.mode, "check": j.check, "notify": j.notify,
                     "hook": sorted(j.hook) if j.hook else None,
                     "next": nxt.timestamp() if nxt else None,
                     "last": last(j.name), "running": j.name in _running or bool(_keys.get(j.name))})
    return {"path": str(SCHEDULE), "exists": SCHEDULE.exists(), "error": error,
            "jobs": rows}
