"""Список сессий Claude для проекта: транскрипты из ~/.claude/projects/<slug>/.

CLI листинга не даёт (`claude project` — про state, не про сессии), читаем файлы.
Один .jsonl на сессию, имя файла = session_id.
"""

import asyncio
import json
import os
import re
import shutil
import time
from functools import lru_cache
from pathlib import Path

import store

TRANSCRIPTS = Path(os.environ.get("CLAUDE_TRANSCRIPTS", "/root/.claude/projects"))
PROJECTS_DIR = Path(os.environ.get("PROJECTS_DIR", "/projects"))


def projects() -> list[Path]:
    """Всё, что примонтировано в /projects. Список сканируется, а не конфигурируется:
    добавил mount в compose (или git clone внутрь) — проект появился, рестарт не нужен.

    Живёт здесь, а не в app.py: читают и бот, и читалка, а тащить в читалку aiogram
    с обязательным TG_BOT_TOKEN только за эту функцию не стоит.

    С `ROOT_ONLY` проект один — сам `/projects`. Каталоги внутри остаются папками, их
    CLAUDE.md claude подгружает сам, когда трогает файлы там. Выбирать проект перед
    каждой новой сессией незачем там, где проекты — не отдельные репо, а разделы одной
    жизни: так у ассистента.

    Папки задач (`tasks`) идут в конце списка при любом режиме.
    """
    if not PROJECTS_DIR.is_dir():
        return []
    if os.environ.get("ROOT_ONLY"):
        return [PROJECTS_DIR, *tasks()]
    return sorted(p for p in PROJECTS_DIR.iterdir()
                  if p.is_dir() and str(p) != TASKS_DIR) + tasks()


# Задачи: каждая папка `TASKS_DIR/<имя>` — свой проект, и идёт она не в процессе бота, а
# в одноразовом контейнере (`runner.box`). Пусто — задач нет. Имя только латиницей:
# claude заменяет в slug транскриптов кириллицу дефисами, и две задачи легли бы в один
# каталог. `bin` — общие скрипты задач, а не задача.
TASKS_DIR = os.environ.get("TASKS_DIR", "")
TASK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}\Z")


def task_of(cwd: str) -> str | None:
    """Имя задачи, если `cwd` — папка задачи, иначе None."""
    path = Path(cwd)
    if (TASKS_DIR and path.parent == Path(TASKS_DIR) and TASK_RE.match(path.name)
            and path.name != "bin"):
        return path.name
    return None


def tasks() -> list[Path]:
    root = Path(TASKS_DIR)
    if not TASKS_DIR or not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and task_of(str(p)))


def slug(cwd: str) -> str:
    """Slug папки транскриптов. Не только `/`: любой не-алфанумерик → `-`
    (`my_project` → `my-project`). Путь резолвим — slug строится от realpath
    (`/tmp` → `/private/tmp`). Промах по slug = молча пустой список, поэтому тест
    в tests/test_sessions.py прибивает оба правила."""
    return re.sub(r"[^a-zA-Z0-9]", "-", os.path.realpath(cwd))


def title(path: Path) -> str:
    """Заголовок сессии. Имя, заданное человеком, старше всего остального: его для того
    и задают, что вычисленный заголовок нечитаем. Дальше `ai-title` — он есть только у
    интерактивных запусков, у наших headless (`-p`) его не пишут, — и `last-prompt`.

    Одно место на все списки: через `title` идут и `/sessions` в Telegram, и поиск, и
    предпросмотр `/purge`, и панель в браузере. Цена имени — точечный запрос в sqlite
    на строку списка."""
    if name := store.name_of(path.stem):
        return name
    st = path.stat()
    return _scan_title(path, st.st_mtime_ns, st.st_size)


# Кэш по mtime и размеру: задачи плодят сотни сессий в одном проекте, и панель на каждое
# открытие читала 30 транскриптов целиком — 28 МБ, 3-7 с у surf (2026-12-15). Изменённый
# файл даёт новый ключ и перечитывается.
@lru_cache(maxsize=4096)
def _scan_title(path: Path, mtime_ns: int, size: int) -> str:
    found = ""
    for line in path.read_text("utf-8", "replace").splitlines():
        if '"ai-title"' not in line and '"last-prompt"' not in line:
            continue  # дешёвый отсев: json.loads на каждой строке транскрипта дорог
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        found = ev.get("aiTitle") or ev.get("lastPrompt") or found
    return found


def ago(seconds: float) -> str:
    """Возраст в 2-3 символа: `5м`, `3ч`, `2д`. Абсолютная дата не нужна — сессии
    выбирают по «та, вчерашняя», а на кнопку и так лезет только 64 символа."""
    for div, suffix in ((60, "с"), (60, "м"), (24, "ч"), (365, "д")):
        if abs(seconds) < div:
            return f"{int(seconds)}{suffix}"
        seconds /= div
    return f"{int(seconds)}г"


# Следы сессии лежат не только в транскрипте. Пересчитано на живом инстансе:
# session-env — каталог на сессию (41 из 85 уже осиротел), file-history — по одному
# файлу, history.jsonl — строки с sessionId (78 из 84 наши). Каталоги sessions/,
# shell-snapshots/ и paste-cache/ к сессиям не привязаны, их не трогаем.
UUID_RE = re.compile(r"\A[0-9a-fA-F-]{32,40}\Z")


def _home() -> Path:
    """Каталог claude — рядом с транскриптами. Считается на вызове, а не на импорте:
    иначе тест, подменивший TRANSCRIPTS на временный путь, удалял бы настоящие файлы."""
    return TRANSCRIPTS.parent


def stale(older_than: float, only: set[str] | None = None) -> list[dict]:
    """Сессии всех проектов старше `older_than` секунд, свежие сверху.

    Возраст — `mtime` транскрипта. Это же и защита: у работающей сессии он обновляется
    постоянно, поэтому под порог она не попадает и удалить её из-под claude нельзя.
    """
    now = time.time()
    out = []
    # Ровно один уровень: `<slug>/<id>.jsonl`. Глубже лежат транскрипты субагентов
    # (`<slug>/<id>/subagents/agent-*.jsonl`), и сессиями они не являются — имени у них
    # нет, а живут они ровно столько, сколько родитель. Раньше тут стоял `rglob`, и они
    # приезжали в диалог удаления безымянными строками, которые не удалялись никогда:
    # путь для `unlink` собирается из `project` и `id`, то есть из `subagents` и имени
    # агента, а такого файла не существует. `missing_ok=True` глотал промах молча,
    # отчёт рапортовал об удалении, и те же строки возвращались на следующем открытии.
    for path in TRANSCRIPTS.glob("*/*.jsonl"):
        if only is not None and path.stem not in only:
            continue  # до `title`: он читает транскрипт целиком
        age = now - path.stat().st_mtime
        if age <= older_than:
            continue
        out.append({
            "id": path.stem,
            "project": path.parent.name,
            "title": title(path),
            "ago": ago(age),
            "age": age,
            "bytes": path.stat().st_size,
        })
    # По секундам, а не по строке `ago`: лексикографически «5ч» больше «15д», и список
    # выглядел бы перемешанным ровно там, где на него смотрят перед удалением.
    return sorted(out, key=lambda r: r["age"])


def drop(doomed: list[dict], orphans_older: float = float("inf")) -> dict:
    """Снести перечисленные сессии со всеми следами. Строки — как отдаёт `stale`:
    нужны `id`, `project` (слаг каталога) и `bytes`.

    Отдельно от `stale`, потому что вызывающих два: кнопка «очистить старше N дней»
    отбирает по возрасту, кнопка на строке списка — одну выбранную. Удаление следов у
    них общее до буквы, и разводить его по двум функциям значило бы забыть в одной из
    них `history.jsonl`.

    Осиротевшие `session-env` подчищаются тем же проходом, но только если сами старше
    `orphans_older`: у только что начатой сессии транскрипта может ещё не быть, и без
    этой оговорки мы снесли бы окружение живого запуска. Поштучное удаление чужих
    сирот не касается вовсе — отсюда бесконечность по умолчанию.
    """
    ids = {r["id"] for r in doomed}
    freed = sum(r["bytes"] for r in doomed)
    # `ids` в отчёте не для красоты: по ним вызывающий снимает указатели в store, а
    # после удаления файлов пересчитать их уже нельзя — искать будет нечего.
    killed = {"sessions": len(doomed), "bytes": freed, "env": 0, "file_history": 0,
              "history_lines": 0, "orphans": 0, "ids": sorted(ids)}

    for r in doomed:
        base = TRANSCRIPTS / r["project"] / r["id"]
        base.with_suffix(".jsonl").unlink(missing_ok=True)
        # Субагенты лежат в каталоге имени родителя и своей жизни не имеют. Отдельно
        # под порог они не попадают — в список сессий их больше не берут, — поэтому
        # уходят только здесь, вместе с той сессией, которой принадлежали.
        shutil.rmtree(base, ignore_errors=True)

    now = time.time()
    alive = {p.stem for p in TRANSCRIPTS.glob("*/*.jsonl")}
    for path in _dir("session-env"):
        if not UUID_RE.match(path.name):
            continue
        if path.name in ids:
            killed["env"] += 1
        elif path.name not in alive and now - path.stat().st_mtime > orphans_older:
            killed["orphans"] += 1
        else:
            continue
        shutil.rmtree(path, ignore_errors=True)

    for path in _dir("file-history"):
        if path.name not in ids:
            continue
        killed["file_history"] += 1
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)

    killed["history_lines"] = _clean_history(ids)
    return killed


def _dir(name: str) -> list[Path]:
    path = _home() / name
    return list(path.iterdir()) if path.is_dir() else []


def _clean_history(ids: set[str]) -> int:
    """Выбросить из history.jsonl строки удалённых сессий. Иначе стрелка вверх в CLI
    показывает промпты из того, чего уже нет. Пишем через временный файл и подмену:
    файл читает работающий claude, и обрезанный на середине он бы испортил."""
    path = _home() / "history.jsonl"
    if not path.is_file():
        return 0
    kept, dropped = [], 0
    for line in path.read_text("utf-8", "replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        # Не-объект тоже возможен, и `.get` на нём падал бы посреди удаления, оставив
        # его наполовину сделанным. Непонятную строку сохраняем как есть.
        if isinstance(row, dict) and row.get("sessionId") in ids:
            dropped += 1
            continue
        kept.append(line)
    if dropped:
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
        tmp.replace(path)
    return dropped


def count(cwd: str) -> int:
    """Сколько сессий у проекта. Только перечисление каталога: заголовки не читаем, а
    ради числа в свёрнутой строке дерева читать их было бы дорого — в `recent` на каждую
    сессию приходится чтение транскрипта и запрос в sqlite."""
    return sum(1 for _ in (TRANSCRIPTS / slug(cwd)).glob("*.jsonl"))


def _by_age(cwd: str) -> list[Path]:
    """Транскрипты проекта, свежие сверху. Порядок — общий и для списка, и для поиска:
    в обоих местах сверху нужна та сессия, в которой работали последней."""
    return sorted((TRANSCRIPTS / slug(cwd)).glob("*.jsonl"),
                  key=lambda f: f.stat().st_mtime, reverse=True)


def search(cwd: str, query: str, limit: int = 20) -> list[tuple[str, str, float, str]]:
    """[(session_id, заголовок, возраст, фрагмент)] по подстроке, свежие сверху.

    Ни индекса, ни внешнего grep: замер на живом инстансе — 45 МБ транскриптов
    сканируются целиком за 0.47 с. Поэтому читаем файл, проверяем подстроку, и только
    у совпавших разбираем строки ради фрагмента.

    Ищем по тексту разговора, а не по всему файлу: `tool_result` бывает на мегабайт, и
    попадание в него означало бы «нашлось там, где ты ничего не писал».

    Быстрый путь опирается на то, что claude пишет текст литералами UTF-8, а не
    escape-последовательностями (проверено на живых транскриптах: в файле лежит
    «тест», а не его код). Начнёт экранировать — подстрока перестанет находиться,
    и придётся разбирать каждую строку каждого файла.
    """
    if not (needle := query.strip().lower()):
        return []
    now = time.time()
    out: list[tuple[str, str, float, str]] = []
    for path in _by_age(cwd):
        raw = path.read_text("utf-8", "replace")
        if needle not in raw.lower():
            continue
        if snippet := _snippet(raw, needle):
            out.append((path.stem, title(path), now - path.stat().st_mtime, snippet))
        if len(out) >= limit:
            break
    return out


def _snippet(raw: str, needle: str) -> str:
    """Фрагмент вокруг первого попадания в тексте разговора. Пусто — значит подстрока
    нашлась только в служебных полях или в выводе инструментов, и показывать нечего."""
    for line in raw.splitlines():
        if needle not in line.lower():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") not in ("user", "assistant"):
            continue
        content = (ev.get("message") or {}).get("content")
        if isinstance(content, list):
            content = " ".join(b.get("text", "") for b in content if b.get("type") == "text")
        text = " ".join((content or "").split())
        at = text.lower().find(needle)
        if at < 0:
            continue
        start = max(0, at - 60)
        return ("…" if start else "") + text[start:at + len(needle) + 90].strip() + "…"
    return ""


def recent(cwd: str, limit: int = 10) -> list[tuple[str, str, float]]:
    """[(session_id, заголовок, возраст в секундах)] проекта, свежие сверху."""
    now = time.time()
    return [(f.stem, title(f), now - f.stat().st_mtime) for f in _by_age(cwd)[:limit]]


def last_message(path: Path) -> str:
    """Последний текст claude в сессии. Пусто — если сессия оборвалась на инструменте.

    Читаем построчно, а не целиком: транскрипт бывает на десятки мегабайт, а нужен
    из него один блок. Дешёвый отсев по подстроке — как в `title`, json.loads на
    каждой строке дороже самого чтения.
    """
    found = ""
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"assistant"' not in line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") != "assistant":
                continue
            content = (ev.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            text = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            if text.strip():
                found = text.strip()
    return found


# Порог в днях. Пол — половина суток: `days=0` снесло бы всё, включая сегодняшнюю
# работу, а «удалить всё» — это не то же самое, что «удалить старое».
MIN_DAYS = 0.5
DEFAULT_DAYS = 2.0


def days(raw) -> float:
    try:
        return max(MIN_DAYS, float(raw))
    except (TypeError, ValueError):
        return DEFAULT_DAYS


async def run_drop(doomed: list[dict], orphans_older: float = float("inf")) -> dict:
    """Удаление файлов плюс снятие указателей. Одной функцией, потому что вызывают из
    трёх мест: кнопка «очистить», кнопка на строке сессии и /purge в Telegram.

    Файлы сносим в потоке, а `store` трогаем на event loop: соединение sqlite создано
    в главном потоке, и обращение к нему из другого — ProgrammingError.

    Указатели снимаются по списку из отчёта: заново их не найти, транскриптов уже нет.
    Порядок именно такой — если удаление упадёт на середине, лишний указатель
    безобиднее потерянного при живом транскрипте.
    """
    killed = await asyncio.to_thread(drop, doomed, orphans_older)
    killed["pointers"] = store.forget_sessions(killed.pop("ids"))
    return killed


async def run_purge(older: float) -> dict:
    return await run_drop(await asyncio.to_thread(stale, older), older)


# Автоочистка сессий задач: старше стольких дней без записи. Пусто — выключена. Задачи
# плодят сотни сессий в сутки, и список в панели от них тормозил (surf, 2026-12-15).
# Разговоры человека не трогает: удаляются только сессии с меткой `store.mark_job_session`.
JOB_SESSIONS_DAYS = os.environ.get("JOB_SESSIONS_DAYS", "")


async def purge_jobs() -> dict | None:
    if not JOB_SESSIONS_DAYS:
        return None
    older = days(JOB_SESSIONS_DAYS) * 86400
    doomed = await asyncio.to_thread(stale, older, store.job_sessions())
    return await run_drop(doomed, older) if doomed else None
