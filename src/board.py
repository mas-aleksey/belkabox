"""Доска задач песочницы: карточки, которые задачи и человек ставят друг другу.

Одна доска на бота, таблицы в его `bot.db`. Задача пишет на доску командой `card`
(`card.py`): та кладёт действия файлами в папку доски задачи (`_dir`), а бот забирает их
после `check` и после запуска (`ingest`). Автор — имя задачи, из чьей папки пришёл файл.
Контейнер задачи видит только свою папку, и чужое имя ему не написать. Задачи одной папки
друг другу доверяют: у них общий код и ключи. Задача в самом боте пишет в `/data/board/<имя>`
и подделать автора может, но у неё и так весь бот.

Права — поле `cards` строки расписания (`cron._job`):
  to    кому задача ставит карточки: задачи, очереди и «я». Нет поля — никому.
  gate  её карточки ждут «да» человека (статус new): задача читает чужой текст.
  pool  общая очередь: карточку очереди бот отдаёт свободному участнику (`take`).

Статусы: new — ждёт «да»; todo — в очереди; doing и любые свои (review, stand) — в работе;
wait — ждёт другую карточку (`#12`), человека (`я`) или своё условие (пусто); done, drop —
закрыта. Исполнитель двигает и закрывает свои карточки, автор снимает свою, пока её не
взяли, человеку можно всё.

Перед запуском бот кладёт задаче снимок её карточек (`snapshot`) и дописывает к промпту,
что изменилось (`news`). Получателя будит `cron.poke`, человеку пишет `NOTIFY` — только
когда нужен он сам.

Все функции — из потока цикла событий: доска правится по одному действию за раз.
"""

import contextlib
import json
import logging
import os
import re
import stat
import time
from pathlib import Path

import sessions
import store

log = logging.getLogger("belkabox.board")

HUMAN = "я"
DATA = Path("/data/board")  # папки доски задач, что идут в самом боте
CLOSED = ("done", "drop")
IDLE = ("new", "todo", "wait", *CLOSED)  # не держат исполнителя: всё прочее — в работе
STAGE_RE = re.compile(r"[a-z][a-z-]{1,19}\Z")
NAME_RE = re.compile(r"[0-9a-zA-Z-]{1,40}\Z")
KEY_RE = re.compile(r"[\w.-]{1,64}\Z")
MAX_HOP = 5  # столько пересылок подряд без человека — дальше карточка ждёт «да»
MAX_OP = 64 * 1024  # файл действия больше этого не читается
MAX_OPS = 50  # действий за раз от одной задачи: остальное выбрасывается
# Итог карточки для человека: `async (card) -> None`. Ставит бот — Telegram живёт в нём.
NOTIFY = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id      INTEGER PRIMARY KEY,
    title   TEXT NOT NULL,
    body    TEXT NOT NULL DEFAULT '',
    author  TEXT NOT NULL,
    owner   TEXT NOT NULL,
    stage   TEXT NOT NULL,
    pos     INTEGER NOT NULL,
    key     TEXT UNIQUE,
    after   TEXT,
    wait    TEXT,
    back    TEXT,
    links   TEXT NOT NULL DEFAULT '{}',
    hop     INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS card_log (
    id   INTEGER PRIMARY KEY,
    card INTEGER NOT NULL,
    ts   REAL NOT NULL,
    who  TEXT NOT NULL,
    what TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""
COLS = ("id", "title", "body", "author", "owner", "stage", "pos", "key", "after", "wait",
        "back", "links", "hop", "created", "updated")
_ready: set[str] = set()


class Refused(ValueError):
    """Действие против правил: текст — для того, кто его прислал."""


def db():
    c = store.conn()
    if store.DB_PATH not in _ready:
        c.executescript(SCHEMA)
        _ready.add(store.DB_PATH)
    return c


def _card(row) -> dict:
    c = dict(zip(COLS, row, strict=True))
    c["links"] = json.loads(c["links"])
    return c


def get(cid: int) -> dict | None:
    if not 0 < cid < 2 ** 63:  # больше sqlite не хранит: OverflowError вместо «нет карточки»
        return None
    row = db().execute(f"SELECT {','.join(COLS)} FROM cards WHERE id = ?", (cid,)).fetchone()
    return _card(row) if row else None


def _select(where: str, args=()) -> list[dict]:
    return [_card(r) for r in db().execute(
        f"SELECT {','.join(COLS)} FROM cards WHERE {where} ORDER BY pos, id", args)]


def history(cid: int, limit: int = 50) -> list[dict]:
    rows = db().execute("SELECT ts, who, what, note FROM card_log WHERE card = ? "
                        "ORDER BY id DESC LIMIT ?", (cid, limit)).fetchall()
    return [dict(zip(("ts", "who", "what", "note"), r, strict=True)) for r in reversed(rows)]


def _log(cid: int, who: str, what: str, note: str = "") -> None:
    db().execute("INSERT INTO card_log (card, ts, who, what, note) VALUES (?, ?, ?, ?, ?)",
                 (cid, time.time(), who, what, note))


def _set(cid: int, **fields) -> None:
    fields["updated"] = time.time()
    db().execute(f"UPDATE cards SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                 (*fields.values(), cid))


def _str(value, what: str, limit: int, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or not (empty or value.strip()):
        raise Refused(f"{what} — строка до {limit} знаков" + ("" if empty else ", непустая"))
    return value.strip()


def _name(value) -> str:
    if value != HUMAN and not (isinstance(value, str) and NAME_RE.match(value)):
        raise Refused(f"кому — имя задачи, очереди или «{HUMAN}»")
    return value


def find(ref: str) -> dict | None:
    """Карточка по `#12`, `12` или по ключу. Ключ поэтому не бывает из одних цифр."""
    if ref.removeprefix("#").isdigit():
        return get(int(ref.removeprefix("#")))
    row = db().execute(f"SELECT {','.join(COLS)} FROM cards WHERE key = ?", (ref,)).fetchone()
    return _card(row) if row else None


def add(author: str, to: str, title: str, body: str = "", key: str | None = None,
        after: str | None = None, hop: int = 0, gate: bool = False) -> dict:
    if key and (old := find(key)):
        raise Refused(f"ключ {key} занят открытой #{old['id']}")
    stage = "new" if gate or hop > MAX_HOP else "todo"
    now = time.time()
    pos = db().execute("SELECT COALESCE(MAX(pos), 0) + 1 FROM cards").fetchone()[0]
    cid = db().execute(
        "INSERT INTO cards (title, body, author, owner, stage, pos, key, after, hop, created, "
        "updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (title, body, author, to, stage, pos, key, after, hop, now, now)).lastrowid
    why = ", ждёт «да»" if gate else f", {hop}-я пересылка подряд, ждёт «да»" if stage == "new" else ""
    _log(cid, author, "создал", f"для {to}{why}")
    return get(cid)


def ready(card: dict) -> bool:
    """Основа (`after`) закрыта или её нет на доске."""
    base = find(card["after"]) if card["after"] else None
    return base is None or base["stage"] in CLOSED


def busy(job: str) -> int:
    """Сколько карточек у задачи в работе."""
    return db().execute(f"SELECT COUNT(*) FROM cards WHERE owner = ? AND stage NOT IN "
                        f"({','.join('?' * len(IDLE))})", (job, *IDLE)).fetchone()[0]


def queued(pool: str) -> list[dict]:
    """Готовые карточки очереди, сверху вниз."""
    return [c for c in _select("owner = ? AND stage = 'todo'", (pool,)) if ready(c)]


def take(job: str, pool: str, slots: int = 1) -> dict | None:
    """Свободный участник очереди берёт её верхнюю готовую карточку. Занят — тот, у кого
    в работе `slots` карточек (у задачи с `each` — её `each`). Двое одну не получат: доска
    правится по одному действию."""
    if busy(job) >= slots:
        return None
    for card in queued(pool)[:1]:
        _set(card["id"], owner=job, stage="doing")
        _log(card["id"], "бот", "отдал", f"{job} из очереди {pool}")
        return get(card["id"])
    return None


def _route(card: dict, wake: set, human: set) -> None:
    """Кому сказать о новой или пропущенной карточке."""
    if card["stage"] == "new" or card["owner"] == HUMAN:
        human.add(card["id"])
    else:
        wake.add(card["owner"])


def _stop(card: dict, who: str, on: str, note: str) -> None:
    back = card["back"] if card["stage"] == "wait" else card["stage"]
    _set(card["id"], stage="wait", wait=on, back=back)
    _log(card["id"], who, "ждёт", f"{on or 'своё условие'}: {note}" if note else on or "своё условие")


def _release(card: dict, who: str, what: str, note: str, wake: set) -> None:
    """Карточка закрыта: ждавшие её продолжают с ответом, очередь за ней — готова."""
    ref = f"#{card['id']}"
    for c in _select("stage = 'wait' AND wait = ?", (ref,)):
        _set(c["id"], stage=c["back"] or "todo", wait=None, back=None)
        _log(c["id"], who, "ответ", f"{ref} {what}: {note}" if note else f"{ref} {what}")
        wake.add(c["owner"])
    refs = [ref, card["key"]] if card["key"] else [ref]
    for c in _select(f"stage = 'todo' AND after IN ({','.join('?' * len(refs))})", refs):
        wake.add(c["owner"])


def apply(who: str, op: dict, rights: dict, hop: int = 0) -> tuple[set[str], set[int]]:
    """Одно действие от `who`: задачи с правами `rights` (поле `cards`) или человека.
    Ответ — кого будить и о каких карточках сказать человеку. Против правил — `Refused`."""
    if not isinstance(op, dict):
        raise Refused("действие — объект")
    wake: set[str] = set()
    human: set[int] = set()
    person = who == HUMAN
    kind = op.get("op")
    gate = bool(rights.get("gate")) and not person
    hop = 0 if person else hop + 1

    def give(to) -> str:
        to = _name(to)
        if to not in rights.get("to", ()):
            raise Refused(f"{who} не ставит карточки для {to}")
        return to

    def text(field="text") -> str:
        return _str(op.get(field) or "", field, 20000, empty=True)

    if kind == "add":
        to = give(op.get("to"))
        key = op.get("key") or None
        if key is not None and not (isinstance(key, str) and KEY_RE.match(key) and not key.isdigit()):
            raise Refused("key — латиница, цифры, точка, дефис, не одни цифры")
        after = op.get("after") or None
        if after is not None and not (isinstance(after, str) and KEY_RE.match(after.lstrip("#"))):
            raise Refused("after — #номер или ключ")
        if after and (base := find(after)):  # номер, а не ключ: ключ освободится и уйдёт к другой
            after = f"#{base['id']}"
        card = add(who, to, _str(op.get("title"), "title", 200), text(), key, after, hop, gate)
        _route(card, wake, human)
        return wake, human

    cid = op.get("card")
    card = get(cid) if isinstance(cid, int) else None
    if card is None:
        raise Refused(f"нет карточки #{cid}")
    owner = person or card["owner"] == who
    author = person or card["author"] == who
    ref = f"#{card['id']}"
    shut = card["stage"] in CLOSED
    other = card["owner"] if who != card["owner"] else card["author"]
    if gate and other not in (HUMAN, who) and (kind in ("note", "link") or (kind in CLOSED and op.get("note"))):
        raise Refused(f"{ref}: у задачи с gate текст другой задаче идёт только новой карточкой, через «да»")
    if kind == "ask":
        if not owner or card["stage"] in ("new", "wait", *CLOSED):
            raise Refused(f"{ref}: спрашивать может исполнитель по взятой карточке")
        to = give(op.get("to"))
        ask = _str(op.get("text"), "text", 20000)
        q = add(who, to, ask.splitlines()[0][:200], ask, None, None, hop, gate)
        _set(q["id"], links=json.dumps({"по": ref}, ensure_ascii=False))
        _stop(card, who, f"#{q['id']}", f"вопрос для {to}")
        _route(q, wake, human)
    elif kind == "wait":
        on = op.get("on") or ""
        if not owner or card["stage"] in ("new", *CLOSED):
            raise Refused(f"{ref}: ждать может исполнитель по открытой карточке")
        if on not in ("", HUMAN):
            base = find(on) if isinstance(on, str) else None
            if base is None or base["stage"] in CLOSED or base["id"] == card["id"]:
                raise Refused(f"ждать можно открытую карточку, «{HUMAN}» или своё условие, а не {on}")
            on = f"#{base['id']}"
        _stop(card, who, on, text("note"))
        if on == HUMAN:
            human.add(card["id"])
    elif kind == "back":
        if not owner or card["stage"] != "wait":
            raise Refused(f"{ref}: снять ожидание может исполнитель, и карточка должна ждать")
        note = text("note")
        _set(card["id"], stage=card["back"] or "todo", wait=None, back=None)
        _log(card["id"], who, "продолжил", note)
        if person:
            wake.add(card["owner"])
    elif kind == "move":
        stage = op.get("stage")
        if not owner or shut or card["stage"] in ("new", "wait"):
            raise Refused(f"{ref}: двигает исполнитель, карточка в очереди или в работе")
        if not (isinstance(stage, str) and STAGE_RE.match(stage)) or stage in ("new", "wait", *CLOSED):
            raise Refused("статус — todo, doing или свой: латиница, 2–20 знаков; "
                          "закрыть — done или drop, ждать — wait")
        _set(card["id"], stage=stage)
        _log(card["id"], who, "статус", stage)
    elif kind in CLOSED:
        if shut:
            raise Refused(f"{ref} уже закрыта")
        if not (owner or (kind == "drop" and author and card["stage"] in ("new", "todo"))):
            raise Refused(f"{ref}: закрывает исполнитель, автор снимает только невзятую")
        note = text("note")
        _set(card["id"], stage=kind, wait=None, back=None, key=None)
        _log(card["id"], who, "сделал" if kind == "done" else "снял", note)
        _release(card, who, "сделана" if kind == "done" else "снята", note, wake)
        if card["author"] == HUMAN and not person:
            human.add(card["id"])
        elif card["author"] not in (HUMAN, who):
            wake.add(card["author"])
    elif kind == "note":
        if not (owner or author):
            raise Refused(f"{ref}: писать может исполнитель или автор")
        _log(card["id"], who, "заметка", _str(op.get("text"), "text", 20000))
        # Задачу заметка не будит, кроме заметки человека: две задачи с `hook` иначе
        # будили бы друг друга заметками без конца. Увидит в свой следующий запуск.
        if not shut and other == HUMAN != who:
            human.add(card["id"])
        elif not shut and person:
            wake.add(other)
    elif kind == "link":
        links = op.get("links")
        if not (owner or author):
            raise Refused(f"{ref}: ссылки правит исполнитель или автор")
        if not (isinstance(links, dict) and 0 < len(links) <= 20
                and all(isinstance(k, str) and KEY_RE.match(k) and isinstance(v, str) and len(v) <= 500
                        for k, v in links.items())):
            raise Refused("ссылки — ключ=значение, до 20 штук")
        _set(card["id"], links=json.dumps(card["links"] | links, ensure_ascii=False))
        _log(card["id"], who, "ссылки", " ".join(f"{k}={v}" for k, v in links.items()))
    elif person and kind == "approve":
        if card["stage"] != "new":
            raise Refused(f"{ref} не ждёт «да»")
        _set(card["id"], stage="todo", hop=0)
        _log(card["id"], who, "пропустил")
        _route(get(card["id"]), wake, human)
    elif person and kind == "give":
        if shut:
            raise Refused(f"{ref} закрыта")
        to = give(op.get("to"))
        stage = card["stage"] if card["stage"] in ("new", "wait") else "todo"
        _set(card["id"], owner=to, stage=stage, hop=0)
        _log(card["id"], who, "передал", to)
        if stage == "todo":
            _route(get(card["id"]), wake, human)
    else:
        raise Refused(f"нет такого действия: {kind}")
    return wake, human


def act(op: dict, names: list[str]) -> set[str]:
    """Действие человека из панели или Telegram. `names` — кому можно отдать: опечатка в
    имени иначе повесит карточку на того, кого нет. Ответ — кого будить."""
    return apply(HUMAN, op, {"to": names})[0]


def home(job: str, project: str) -> Path:
    """Где папка доски задачи: у задачи в контейнере — в её `state/`, у задачи в боте — в `/data`."""
    return Path(project) / "state" / "board" / job if sessions.task_of(project) else DATA / job


def _dir(job: str, project: str, *sub: str) -> int | None:
    """Дескриптор папки доски задачи, созданной. Папку пишет задача, а читает и правит бот:
    ссылка увела бы его в чужие файлы. Поэтому путь открывается по звену с O_NOFOLLOW, а
    дальше бот работает от дескриптора, и подмена звена после проверки ничего не даёт.
    Звено — ссылка или не папка: None."""
    if sessions.task_of(project):
        root, parts = Path(project), ("state", "board", job, *sub)
    else:
        DATA.mkdir(parents=True, exist_ok=True)
        root, parts = DATA, (job, *sub)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, dir_fd=fd)
            fd, old = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd), fd
            os.close(old)
    except OSError as err:
        os.close(fd)
        log.warning("доска: папка %s пропущена: %s", job, err)
        return None
    return fd


def _read(name: str, d: int) -> dict:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("не файл")
        raw = fh.read(MAX_OP + 1)
    if len(raw) > MAX_OP:
        raise Refused(f"больше {MAX_OP} байт")
    return json.loads(raw)


def ingest(job: str, project: str, rights: dict) -> tuple[set[str], set[int]]:
    """Действия задачи из её папки — по порядку файлов. Отказы задача увидит в `news`.
    Пересылка считается от карточек, над которыми задача сейчас работает."""
    wake: set[str] = set()
    human: set[int] = set()
    if (d := _dir(job, project, "out")) is None:
        return wake, human
    hop = db().execute("SELECT COALESCE(MAX(hop), 0) FROM cards WHERE owner = ? AND stage NOT IN "
                       "('new', 'done', 'drop')", (job,)).fetchone()[0]
    bad = []
    try:
        for i, name in enumerate(sorted(n for n in os.listdir(d) if n.endswith(".json"))):
            op = None
            try:
                if i >= MAX_OPS:
                    raise Refused(f"больше {MAX_OPS} действий за раз")
                op = _read(name, d)
                w, h = apply(job, op, rights, hop)
                wake |= w
                human |= h
            except Exception as err:  # файл пишет задача: что бы в нём ни было, очередь не встаёт
                log.warning("доска: %s — %s отклонено: %r", job, name, err)
                what = f"card {op.get('op')} {op.get('card') or op.get('title') or ''}" \
                    if isinstance(op, dict) else name
                bad.append(f"{what}: {err}"[:300])
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=d)
    finally:
        os.close(d)
    if bad:
        old = json.loads(store.get(f"board:refused:{job}") or "[]")
        store.put(f"board:refused:{job}", json.dumps((old + bad)[-20:], ensure_ascii=False))
    return wake, human


def mine(job: str, rights: dict) -> list[dict]:
    """Открытые карточки задачи: где она исполнитель или автор, и очередь, где она участник.
    Карточку в new исполнитель не видит, пока её не пропустит человек."""
    pool = rights.get("pool") or ""
    return _select("stage NOT IN ('done', 'drop') AND (author = ? OR owner IN (?, ?) AND stage != 'new')",
                   (job, job, pool))


def snapshot(job: str, project: str, rights: dict) -> None:
    """Снимок для `card`: её права и карточки с историей. Пишется заново целиком: старый
    файл подменяется rename, а сам rename по ссылке не идёт."""
    if (d := _dir(job, project)) is None:
        return
    data = {"job": job, "to": list(rights.get("to", ())), "gate": bool(rights.get("gate")),
            "pool": rights.get("pool"),
            "cards": [c | {"after": blocked(c), "log": history(c["id"], 30)} for c in mine(job, rights)]}
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir("out", dir_fd=d)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(".cards.json.tmp", dir_fd=d)
        fd = os.open(".cards.json.tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644,
                     dir_fd=d)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(".cards.json.tmp", "cards.json", src_dir_fd=d, dst_dir_fd=d)
    finally:
        os.close(d)


def blocked(c: dict) -> str | None:
    """Основа, которой карточка ещё ждёт: браться за неё рано."""
    return c["after"] if c["after"] and not ready(c) else None


def line(c: dict) -> str:
    wait = f" ждёт {c['wait'] or 'своё условие'}" if c["stage"] == "wait" else ""
    after = f" после {a}" if (a := blocked(c)) else ""
    links = "".join(f" {k}={v}" for k, v in c["links"].items())
    return f"#{c['id']} {c['stage']}{wait}{after} «{c['title']}» от {c['author']} для {c['owner']}{links}"


# Автору чужой карточки интересен только её итог и заметки исполнителя.
FOR_AUTHOR = ("сделал", "снял", "заметка")
# После этих событий исполнитель видит карточку впервые — ему нужен её текст.
FRESH = ("создал", "пропустил", "отдал", "передал")


def news(job: str, rights: dict, slots: int = 1) -> str:
    """Что изменилось на доске для задачи с прошлого раза, текстом к промпту. Пусто —
    ничего. Свободный участник очереди тут же добирает из неё карточки до `slots`. Карточку
    в new исполнитель не видит, пока человек её не пропустит."""
    if pool := rights.get("pool"):
        while take(job, pool, slots):
            pass
    seen = int(store.get(f"board:seen:{job}") or 0)
    rows = db().execute(
        "SELECT l.id, l.card, l.who, l.what, l.note, c.owner FROM card_log l "
        "JOIN cards c ON c.id = l.card WHERE l.id > ? AND l.who != ? "
        "AND (c.owner = ? AND c.stage != 'new' OR c.author = ?) ORDER BY l.id",
        (seen, job, job, job)).fetchall()
    top = db().execute("SELECT COALESCE(MAX(id), 0) FROM card_log").fetchone()[0]
    store.put(f"board:seen:{job}", str(top))
    said: dict[int, list[tuple[str, str, str]]] = {}
    for _, cid, who, what, note, owner in rows:
        if owner == job or what in FOR_AUTHOR:
            said.setdefault(cid, []).append((who, what, note))
    refused = json.loads(store.get(f"board:refused:{job}") or "[]")
    store.put(f"board:refused:{job}", None)
    out = [f"Не применено: {r}" for r in refused]
    for cid, events in said.items():
        c = get(cid)
        out.append(line(c))
        if c["owner"] == job and c["body"] and any(w in FRESH for _, w, _ in events):
            out.append("  " + c["body"].replace("\n", "\n  "))
        out += [f"  - {who}: {what}" + (f" — {note}" if note else "") for who, what, note in events]
    if not out:
        return ""
    return "## Доска\n`card list` — все твои карточки, `card show #N` — с историей.\n\n" + "\n".join(out)


def listing(days: float = 3) -> list[dict]:
    """Для панели: открытые и закрытые за последние `days` дней, с историей."""
    since = time.time() - days * 86400
    return [c | {"log": history(c["id"])}
            for c in _select("stage NOT IN ('done', 'drop') OR updated > ?", (since,))]


async def tell(ids: set[int]) -> None:
    """Сказать человеку о карточках, где нужен он."""
    for cid in sorted(ids):
        if NOTIFY is None or (card := get(cid)) is None:
            return
        try:
            await NOTIFY(card)
        except Exception:
            log.exception("доска: #%s человеку не ушла", cid)
