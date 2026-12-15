"""Состояние бота: SQLite в /data/bot.db. Две таблицы, схема через IF NOT EXISTS."""

import json
import os
import sqlite3
import threading
import time

DB_PATH = os.environ.get("BOT_DB", "/data/bot.db")

# Коннект на поток, а не один на процесс: sqlite запрещает трогать соединение из чужого
# потока, а часть работы уезжает в `asyncio.to_thread` (чтение транскриптов в webui).
# Раньше это ловилось только в бою — `ProgrammingError` в ответе панели, 500 на
# /api/messages и пустое окно.
_local = threading.local()


def conn() -> sqlite3.Connection:
    _conn = getattr(_local, "conn", None)
    if _conn is None:
        _conn = _local.conn = sqlite3.connect(DB_PATH, isolation_level=None)
        _conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                project    TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS state (
                key   TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )
        # Разовая миграция под скоупы: состояние до топиков было одно на бота, теперь
        # это скоуп "0" (личка и группа без топиков). Идемпотентна — после первого
        # прогона старых ключей нет. Без неё живой инстанс терял текущий проект и все
        # указатели на сессии: `/sessions` их вернул бы, но молча и не сразу.
        # Новый ключ сессии всегда начинается со скоупа, старый — со слеша пути.
        _conn.execute("UPDATE state SET key = '0:' || key WHERE key IN ('cwd', 'live')")
        _conn.execute("UPDATE sessions SET project = '0:' || project WHERE project LIKE '/%'")
    return _conn


def get(key: str, default: str | None = None) -> str | None:
    row = conn().execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def put(key: str, value: str | None) -> None:
    if value is None:
        conn().execute("DELETE FROM state WHERE key = ?", (key,))
    else:
        conn().execute(
            "INSERT INTO state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


# Имя сессии, которое задал человек. Формат ключа живёт только здесь: пишут его
# Telegram и панель, читает список сессий, стирает `forget_sessions` — и строка,
# собранная в каждом из них по-своему, молча развела бы запись и чтение.
def _name_key(sid: str) -> str:
    return f"name:{sid}"


def name_of(sid: str) -> str | None:
    return get(_name_key(sid))


def set_name(sid: str, name: str | None) -> None:
    """Задать имя сессии. Пустое или None снимает его."""
    put(_name_key(sid), name or None)


# Сессия, которую начал запуск по расписанию. По метке автоочистка отличает её от
# разговоров человека: те она не трогает.
def _job_key(sid: str) -> str:
    return f"job:{sid}"


def mark_job_session(sid: str) -> None:
    put(_job_key(sid), "1")


def job_sessions() -> set[str]:
    rows = conn().execute("SELECT key FROM state WHERE key LIKE 'job:%'").fetchall()
    return {k[len("job:"):] for (k,) in rows}


# Итог последнего прогона сессии: когда кончился и сколько шёл. Один ключ на сессию,
# новый прогон его перезаписывает — панели нужна только строка под последним ответом,
# и после F5 и рестарта бота она должна стоять на месте.
def _stat_key(sid: str) -> str:
    return f"stat:{sid}"


def stat_of(sid: str) -> dict | None:
    raw = get(_stat_key(sid))
    return json.loads(raw) if raw else None


def set_stat(sid: str, secs: float | None) -> None:
    """Запомнить длительность прогона, который только что кончился. None стирает итог."""
    put(_stat_key(sid), json.dumps({"at": time.time(), "secs": secs}) if secs else None)


# Колонка `project` хранит составной ключ "<скоуп>:<путь>" — так топик форума помнит
# свою сессию в каждом проекте, а схема остаётся прежней и миграция не нужна.
def _key(scope: str, project: str) -> str:
    return f"{scope}:{project}"


def session_of(scope: str, project: str) -> str | None:
    row = conn().execute(
        "SELECT session_id FROM sessions WHERE project = ?", (_key(scope, project),)
    ).fetchone()
    return row[0] if row else None


def save_session(scope: str, project: str, session_id: str) -> None:
    conn().execute(
        "INSERT INTO sessions (project, session_id, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(project) DO UPDATE SET session_id = excluded.session_id, "
        "updated_at = excluded.updated_at",
        (_key(scope, project), session_id, int(time.time())),
    )


def drop_session(scope: str, project: str) -> None:
    conn().execute("DELETE FROM sessions WHERE project = ?", (_key(scope, project),))


def forget_sessions(ids: list[str]) -> int:
    """Снять указатели на удалённые сессии. Без этого `/sessions` в топике предложит
    мёртвый id, а `--resume` по нему падает с «No conversation found with session ID»."""
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    cur = conn().execute(f"DELETE FROM sessions WHERE session_id IN ({marks})", tuple(ids))
    # Имя лежит в `state` и по транскрипту уже не находится: не снять его здесь — значит
    # копить ключи мёртвых сессий вечно, потому что искать их потом будет не по чему.
    conn().execute(f"DELETE FROM state WHERE key IN ({marks}, {marks}, {marks})",
                   tuple(k for sid in ids
                         for k in (_name_key(sid), _stat_key(sid), _job_key(sid))))
    return cur.rowcount


def live_keys() -> list[tuple[str, str]]:
    """Указатели на живые «⏳»-сообщения, по одному на скоуп. Нужны после рестарта."""
    return conn().execute("SELECT key, value FROM state WHERE key LIKE '%:live'").fetchall()
