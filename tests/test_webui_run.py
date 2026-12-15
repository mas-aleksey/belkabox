"""Запуск сессии из браузера: границы доверия и передача session_id.

Клиент задаёт `project` — он становится рабочим каталогом процесса claude, поэтому
проверка «примонтирован ли» тут не косметика. `pane` идёт ключом в runner._runs.
"""

import asyncio
import json
import os
import threading
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

os.environ.setdefault("TG_BOT_TOKEN", "x")  # app читает env на импорте

import account
import files
import runner
import sessions
import store
import transcript
import webui


@pytest.fixture
async def client(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    monkeypatch.setattr(sessions, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "transcripts")
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setattr(store, "_local", threading.local())
    c = TestClient(TestServer(webui.build()))
    await c.start_server()
    yield c
    await c.close()


@pytest.fixture(autouse=True)
def clean_scopes():
    """Очередь и `_last` живут в модуле, а скоуп `web:pane-1` во всех тестах один."""
    yield
    for d in (runner._queues, runner._last, runner._runs):
        d.clear()


@pytest.fixture
def fake_run(monkeypatch):
    """runner.run → поток из двух событий. Настоящий поднимал бы claude."""
    calls = []

    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        calls.append({"prompt": prompt, "cwd": cwd, "session_id": session_id,
                      "scope": scope, "model": model, "effort": effort,
                      "tools": tools, "mode": mode})
        yield {"type": "system", "subtype": "init", "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "result", "result": "готово"}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    return calls


async def test_prompt_starts_run_and_returns_session(client, fake_run, tmp_path):
    r = await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "почини тесты",
    })
    assert r.status == 200
    assert (await r.json())["session"] == "11111111-2222-3333-4444-555555555555"

    await asyncio.sleep(0)  # дать фоновой задаче добежать до конца
    assert fake_run[0]["prompt"] == "почини тесты"
    assert fake_run[0]["cwd"] == str(tmp_path / "proj")
    assert fake_run[0]["scope"] == "web:pane-1"     # скоуп панели, не общий слот
    assert fake_run[0]["session_id"] is None        # новая сессия
    assert fake_run[0]["mode"] == runner.EDIT       # человек в панели: задача правит свои .md


async def test_prompt_resumes_given_session(client, fake_run, tmp_path):
    sid = "11111111-2222-3333-4444-555555555555"
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "session": sid, "prompt": "дальше",
    })
    assert fake_run[0]["session_id"] == sid


@pytest.mark.parametrize("body", [
    {"pane": "pane-1", "prompt": "x", "project": "/etc"},                  # чужой каталог
    {"pane": "pane-1", "prompt": "x", "project": "/projects/../etc"},      # обход
    {"pane": "pane-1", "prompt": "   ", "project": "PROJ"},                # пустой промпт
    {"pane": "ой", "prompt": "x", "project": "PROJ"},                      # мусор в pane
    {"pane": "pane-1", "prompt": "x", "project": "PROJ", "session": "../x"},
])
async def test_prompt_rejects_bad_input(client, fake_run, tmp_path, body):
    if body.get("project") == "PROJ":
        body["project"] = str(tmp_path / "proj")
    r = await client.post("/api/prompt", json=body)
    assert r.status == 400
    assert fake_run == []  # ни одного запуска не поднялось


async def test_second_prompt_queues_and_continues_first_session(client, monkeypatch, tmp_path):
    """Занятая панель копит: второй промпт ждёт и уходит в сессию, начатую первым."""
    sid = "11111111-2222-3333-4444-555555555555"
    calls, release = [], asyncio.Event()

    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        calls.append({"prompt": prompt, "session_id": session_id})
        runner._tag(scope, sid)  # настоящий run запоминает сессию так же
        yield {"type": "system", "subtype": "init", "session_id": sid}
        if prompt == "первый":
            await release.wait()
        yield {"type": "result", "result": "готово"}

    monkeypatch.setattr(runner, "run", fake)
    body = {"pane": "pane-1", "project": str(tmp_path / "proj")}

    first = await client.post("/api/prompt", json={**body, "prompt": "первый"})
    assert (await first.json())["session"] == sid

    second = await client.post("/api/prompt", json={**body, "prompt": "второй"})
    assert second.status == 200
    assert (await second.json())["queued"] == 1  # не 409: промпт принят и ждёт
    assert [c["prompt"] for c in calls] == ["первый"]  # пока идёт первый
    # Текст ждущего виден снаружи: панель рисует из него полоску внизу лога, и после F5
    # это единственный источник — своих копий у вкладки не остаётся.
    assert runner.waiting() == {"web:pane-1": ["второй"]}

    release.set()
    for _ in range(20):  # дать очереди дойти до второго
        await asyncio.sleep(0)
    assert [c["prompt"] for c in calls] == ["первый", "второй"]
    assert runner.waiting() == {}       # дошла очередь — из списка ждущих ушёл
    # Сессии у второго в момент постановки не было — подобрал у первого, а не завёл свою.
    assert calls[1]["session_id"] == sid


async def test_status_reports_the_queued_prompts(client, monkeypatch):
    monkeypatch.setattr(runner, "waiting", lambda: {"web:pane-1": ["раз", "два"]})
    assert (await (await client.get("/api/status")).json())["queued"] == \
        {"web:pane-1": ["раз", "два"]}


async def test_status_lists_runs(client, monkeypatch):
    runs = [{"scope": "web:pane-1", "secs": 42.0, "session": "a"},
            {"scope": "5", "secs": 3.5, "session": "b"}]
    monkeypatch.setattr(runner, "active", lambda: runs)
    r = await client.get("/api/status")
    assert (await r.json())["runs"] == runs


async def test_cancel_hits_own_scope(client, monkeypatch):
    seen = []

    async def fake_cancel(scope, queue=True):
        seen.append((scope, queue))
        return True, 0

    monkeypatch.setattr(runner, "cancel", fake_cancel)
    r = await client.post("/api/cancel", json={"pane": "pane-1"})
    assert await r.json() == {"stopped": True, "dropped": 0}
    # Очередь панели стоп не трогает: следующий промпт едет сам.
    assert seen == [("web:pane-1", False)]


def test_active_reports_live_runs_with_elapsed_and_session(monkeypatch):
    """Кроме факта занятости отдаём длительность и сессию: по сессии панель узнаёт свой
    сеанс, даже если его гоняют из топика под другим скоупом."""
    import time as _time

    class Proc:
        def __init__(self, rc):
            self.returncode = rc

    started = _time.monotonic() - 5
    monkeypatch.setattr(runner, "_runs", {
        "5": (Proc(None), started, "sess-live"),
        "web:x": (Proc(0), started, "sess-done"),
    })

    (got,) = runner.active()
    assert got["scope"] == "5"
    assert got["session"] == "sess-live"
    assert 4.5 < got["secs"] < 60


async def _frame(resp, timeout=3):
    """Один кадр SSE: строки до пустой. Комментарии-пинги пропускаются сами."""
    async def read():
        sid = data = None
        while True:
            line = (await resp.content.readline()).decode().rstrip("\n")
            if line.startswith("id: "):
                sid = int(line[4:])
            elif line.startswith("data: "):
                data = json.loads(line[6:])
            elif line == "" and data is not None:
                return sid, data
    return await asyncio.wait_for(read(), timeout)


async def test_stream_waits_for_the_transcript_then_tails_it(client, tmp_path, monkeypatch):
    """Панель подписывается сразу после ответа /api/prompt, а файл claude создаёт позже.
    Поток обязан это пережить молча и догнать, а не ответить ошибкой."""
    monkeypatch.setattr(webui, "TAIL_TICK", 0.02)
    sid = "11111111-2222-3333-4444-555555555555"
    r = await client.get("/api/stream",
                         params={"project": str(tmp_path / "proj"), "id": sid, "from": "0"})
    assert r.status == 200
    with pytest.raises(TimeoutError):
        await _frame(r, 0.2)  # файла ещё нет — говорить нечего

    path = transcript.path_of(str(tmp_path / "proj"), sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "user", "message": {"content": "раз"}}) + "\n",
                    encoding="utf-8")
    off, data = await _frame(r)
    assert [i["text"] for i in data["items"]] == ["раз"]
    # Оффсет едет и в `id:`, и в теле: из первого браузер соберёт Last-Event-ID при
    # обрыве, второй панель кладёт себе, чтобы переоткрыть поток с места.
    assert off == data["next"] == path.stat().st_size

    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "message": {"role": "assistant",
                "content": [{"type": "text", "text": "два"}]}}) + "\n")
    _, data = await _frame(r)
    assert [i["text"] for i in data["items"]] == ["два"]
    assert data["reset"] is False  # дописанный файл — не повод стирать показанное
    r.close()


async def test_stream_resumes_from_last_event_id(client, tmp_path, monkeypatch):
    """Переподключение браузер делает сам и по тому же адресу: `from` в нём давно
    устарел. Без чтения Last-Event-ID панель получила бы всю историю второй раз."""
    monkeypatch.setattr(webui, "TAIL_TICK", 0.02)
    sid = "11111111-2222-3333-4444-555555555555"
    path = transcript.path_of(str(tmp_path / "proj"), sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "user", "message": {"content": "раз"}}) + "\n",
                    encoding="utf-8")
    was = path.stat().st_size
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "message": {"content": "два"}}) + "\n")

    r = await client.get("/api/stream",
                         params={"project": str(tmp_path / "proj"), "id": sid, "from": "0"},
                         headers={"Last-Event-ID": str(was)})
    _, data = await _frame(r)
    assert [i["text"] for i in data["items"]] == ["два"]
    r.close()


@pytest.fixture
def failing_run(monkeypatch):
    """runner.run, который отдаёт session_id и следом падение с кодом возврата."""
    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        yield {"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "_bot", "kind": "error", "rc": 2, "text": "claude: no such option"}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    monkeypatch.setattr(webui, "_errors", {})


async def test_failed_run_shows_up_in_status(client, failing_run, tmp_path):
    """Упавший прогон обязан быть виден в браузере: иначе панель просто молчит."""
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x"})
    await asyncio.sleep(0)

    errors = (await (await client.get("/api/status")).json())["errors"]
    assert "rc=2" in errors["web:pane-1"]
    assert "no such option" in errors["web:pane-1"]


async def test_new_run_clears_previous_error(client, fake_run, tmp_path, monkeypatch):
    monkeypatch.setattr(webui, "_errors", {"web:pane-1": "rc=2 старое"})
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x"})
    await asyncio.sleep(0)

    errors = (await (await client.get("/api/status")).json())["errors"]
    assert "web:pane-1" not in errors


async def test_result_error_text_beats_bare_return_code(client, monkeypatch, tmp_path):
    """Причина приходит в `result`, а стоп-код — это всегда просто rc=1 при пустом
    stderr. Поймано живьём на лимите подписки: панель показывала «rc=1» и молчала
    о том, что лимит исчерпан."""
    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        yield {"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "result", "is_error": True, "result": "You've hit your session limit"}
        yield {"type": "_bot", "kind": "error", "rc": 1, "text": ""}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    monkeypatch.setattr(webui, "_errors", {})

    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x"})
    await asyncio.sleep(0)

    assert (await (await client.get("/api/status")).json())["errors"] == {
        "web:pane-1": "You've hit your session limit"}


@pytest.mark.parametrize("stderr,expect", [
    ("No conversation found with session ID: x", "No conversation found with session ID: x (rc=1)"),
    ("", "claude вышел с кодом 1 и ничего не сообщил — "
         "причина, если она есть, в последнем ответе выше"),
])
async def test_stderr_text_goes_to_panel(client, monkeypatch, tmp_path, stderr, expect):
    """Голый код возврата ничего не объясняет. Текст из stderr идёт вперёд, код в скобки,
    а при пустом stderr панель хотя бы говорит, куда смотреть."""
    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        yield {"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "_bot", "kind": "error", "rc": 1, "text": stderr}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    monkeypatch.setattr(webui, "_errors", {})

    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x"})
    await asyncio.sleep(0)

    assert (await (await client.get("/api/status")).json())["errors"]["web:pane-1"] == expect


async def test_search_endpoint_returns_snippets(client, tmp_path, monkeypatch):
    cwd = tmp_path / "proj"
    d = tmp_path / "transcripts" / sessions.slug(str(cwd))
    d.mkdir(parents=True)
    (d / "11111111-2222-3333-4444-555555555555.jsonl").write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "почини докер"}},
                   ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "transcripts")

    r = await client.get("/api/search", params={"project": str(cwd), "q": "докер"})
    (row,) = await r.json()
    assert row["id"] == "11111111-2222-3333-4444-555555555555"
    assert "докер" in row["snippet"]


async def test_search_without_query_is_empty(client, tmp_path):
    r = await client.get("/api/search", params={"project": str(tmp_path / "proj"), "q": " "})
    assert await r.json() == []


async def test_session_list_has_no_size_field(client, tmp_path, monkeypatch):
    """Размер сессии в строке не показывается: он предупреждал о долгой загрузке, а её
    нет — разбор 4 МБ транскрипта занимает 35 мс."""
    cwd = tmp_path / "proj"
    d = tmp_path / "transcripts" / sessions.slug(str(cwd))
    d.mkdir(parents=True)
    line = json.dumps({"type": "user", "message": {"role": "user", "content": "x"}}) + "\n"
    (d / "aaaaaaaa-2222-3333-4444-555555555555.jsonl").write_text(line)
    (d / "bbbbbbbb-2222-3333-4444-555555555555.jsonl").write_text(
        line + "#" * (2 << 20))
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "transcripts")

    rows = await (await client.get("/api/sessions", params={"project": str(cwd)})).json()
    assert len(rows) == 2
    assert all("size" not in r for r in rows)


@pytest.fixture
def stale_home(tmp_path, monkeypatch):
    """Одна старая сессия и одна свежая, как в test_purge, но через эндпоинт."""
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "projects")
    proj = tmp_path / "projects" / "-projects-proj"
    proj.mkdir(parents=True)
    line = json.dumps({"type": "user", "message": {"role": "user", "content": "тест"}},
                      ensure_ascii=False) + "\n"
    for sid, age in (("aaaaaaaa-1111-4111-8111-111111111111", 5 * 86400),
                     ("bbbbbbbb-2222-4222-8222-222222222222", 60)):
        path = proj / f"{sid}.jsonl"
        path.write_text(line, encoding="utf-8")
        os.utime(path, (time.time() - age, time.time() - age))
    return tmp_path


async def test_purge_deletes_the_old_and_clears_pointers(stale_home, monkeypatch):
    """`/purge` в Telegram — единственный, кто зовёт эту дорогу: кнопка в панели и её
    ручка сняты 2026-09-21, сессии удаляются по одной крестиком в строке."""
    monkeypatch.setattr(store, "DB_PATH", str(stale_home / "bot.db"))
    monkeypatch.setattr(store, "_local", threading.local())
    store.save_session("0", "/projects/proj", "aaaaaaaa-1111-4111-8111-111111111111")

    killed = await sessions.run_purge(2 * 86400)
    assert killed["sessions"] == 1
    assert killed["pointers"] == 1
    assert store.session_of("0", "/projects/proj") is None
    assert (stale_home / "projects" / "-projects-proj" /
            "bbbbbbbb-2222-4222-8222-222222222222.jsonl").exists()


@pytest.mark.parametrize("raw,want", [("2", 2.0), ("0", 0.5), ("-9", 0.5),
                                      ("абв", 2.0), (None, 2.0), ("7.5", 7.5)])
def test_days_has_a_floor(raw, want):
    """days=0 снесло бы и сегодняшнюю работу. «Удалить всё» — не то же самое, что
    «удалить старое»."""
    assert sessions.days(raw) == want


async def test_run_tags_session_from_the_stream(monkeypatch, tmp_path):
    """Сессию новой панели придумывает claude, и запомнить её можно только из первого
    события. Тег ставится внутри runner.run, чтобы вызывающий не смог забыть."""
    class Stdin:
        """Промпт уходит сюда, а не в argv: только в режиме stream-json процесс живёт
        дольше одного хода и доносит фоновые задачи (см. runner.Drain)."""

        def __init__(self):
            self.written, self.closed = b"", False

        def write(self, data):
            self.written += data

        async def drain(self):
            pass

        def is_closing(self):
            return self.closed

        def close(self):
            self.closed = True

    class Proc:
        returncode = None
        pid = 1

        def __init__(self):
            self.stdout = self
            self.stderr = self
            self.stdin = Stdin()

        async def __aiter__(self):  # pragma: no cover — заменяется ниже
            yield b""

        async def wait(self):
            self.returncode = 0
            return 0

        async def read(self):
            return b""

    proc = Proc()

    class Stdout:
        """Одно событие, потом EOF — как у claude, который закончил и вышел."""

        def __init__(self):
            self.lines = [
                json.dumps({"type": "system", "session_id": "sess-new"}).encode() + b"\n"]

        async def readline(self):
            return self.lines.pop(0) if self.lines else b""

    proc.stdout = Stdout()

    async def fake_exec(*a, **kw):
        return proc

    monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(runner, "trust", lambda cwd: None)
    monkeypatch.setattr(runner, "_runs", {})

    seen = []
    async for ev in runner.run("промпт", str(tmp_path), scope="web:pane-1"):
        seen.append(ev)
        assert runner.active()[0]["session"] == "sess-new"  # тег появился сразу

    assert seen[0]["session_id"] == "sess-new"
    # Промпт — строкой stream-json в stdin, и stdin закрыт: генератор дошёл до конца,
    # а брошенный открытым он держал бы claude живым вечно.
    assert json.loads(proc.stdin.written)["message"]["content"] == "промпт"
    assert proc.stdin.closed


async def test_prompt_passes_pane_model(client, fake_run, tmp_path):
    """Модель панели важнее глобальной из бота: две панели на разных моделях — ровно то,
    ради чего делалась параллельность."""
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x", "model": "haiku"})
    await asyncio.sleep(0)
    assert fake_run[0]["model"] == "haiku"


async def test_prompt_falls_back_to_global_model(client, fake_run, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setattr(store, "_local", threading.local())
    store.put("model", "opus")

    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x"})
    await asyncio.sleep(0)
    assert fake_run[0]["model"] == "opus"


@pytest.mark.parametrize("model", ["../etc", "a b", "модель;rm -rf", "x" * 200])
async def test_prompt_rejects_bad_model(client, fake_run, tmp_path, model):
    r = await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x", "model": model})
    assert r.status == 400
    assert fake_run == []


async def test_upload_saves_file_and_returns_path(client, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "INBOX", tmp_path / "inbox")
    form = {"file": ("привет".encode(), "note.txt")}

    import aiohttp
    data = aiohttp.FormData()
    data.add_field("file", "привет".encode(), filename="note.txt")
    r = await client.post("/api/upload", data=data)

    path = Path((await r.json())["path"])
    assert path.parent == tmp_path / "inbox"
    assert path.name.endswith("-note.txt")
    assert path.read_text(encoding="utf-8") == "привет"
    assert form  # чтобы линтер не ругался на неиспользованное


async def test_upload_strips_directories_from_name(client, tmp_path, monkeypatch):
    """`../` в имени увёл бы файл из inbox."""
    monkeypatch.setattr(files, "INBOX", tmp_path / "inbox")
    import aiohttp
    data = aiohttp.FormData()
    data.add_field("file", b"x", filename="../../etc/passwd")
    r = await client.post("/api/upload", data=data)

    path = Path((await r.json())["path"])
    assert path.parent == tmp_path / "inbox"
    # aiohttp прислал имя percent-кодированным, поэтому раскодируем до отрезания пути.
    assert path.name.endswith("-passwd")


async def test_upload_without_file_is_400(client):
    r = await client.post("/api/upload", data={"note": "нет файла"})
    assert r.status == 400


@pytest.mark.parametrize("raw,want", [
    ("note.txt", "note.txt"),
    ("../../etc/passwd", "passwd"),
    ("..%2F..%2Fetc%2Fpasswd", "passwd"),      # так присылает aiohttp
    ("/absolute/path/file.log", "file.log"),
    ("отчёт за май.pdf", "отчёт_за_май.pdf"),
    ("", "file"),
    (None, "file"),
    ("...", "file"),
    ("a" * 200 + ".txt", ("a" * 80)),
])
def test_upload_filename_is_cleaned(raw, want):
    assert files._filename(raw) == want


async def test_store_survives_a_worker_thread(tmp_path, monkeypatch):
    """Часть работы webui уезжает в asyncio.to_thread, а sqlite не отдаёт соединение
    чужому потоку. Ловилось только в бою: 500 на /api/messages и пустая панель."""
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setattr(store, "_local", threading.local())
    store.put("ctxwin:claude-opus-5", "1000000")
    assert await asyncio.to_thread(store.get, "ctxwin:claude-opus-5") == "1000000"


async def test_stream_recovers_when_the_transcript_shrinks(client, tmp_path, monkeypatch):
    """Переписанный файл короче нашего оффсета, и `seek` за его конец молчал бы вечно —
    панель выглядит зависшей, хотя поток жив и ошибок нет."""
    monkeypatch.setattr(webui, "TAIL_TICK", 0.02)
    sid = "11111111-2222-3333-4444-555555555555"
    path = transcript.path_of(str(tmp_path / "proj"), sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"type": "user", "message": {"content": "раз"}}) + "\n"
    path.write_text(line * 3, encoding="utf-8")

    r = await client.get("/api/stream",
                         params={"project": str(tmp_path / "proj"), "id": sid, "from": "0"})
    off, _ = await _frame(r)
    assert off == path.stat().st_size

    path.write_text(json.dumps({"type": "user", "message": {"content": "два"}}) + "\n",
                    encoding="utf-8")
    _, data = await _frame(r)
    assert [i["text"] for i in data["items"]] == ["два"]
    assert data["reset"] is True  # панель обязана стереть показанное, иначе выйдет дубль
    r.close()


async def test_local_command_answer_reaches_the_panel(client, monkeypatch, tmp_path):
    """`/cost` и `/model` claude отвечает сам, до модели не доходя, и в транскрипт ответ
    не пишет — там остаются пометка клиента и имя команды. Поток его принести не может,
    поэтому текст едет через статус."""
    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        yield {"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "result", "result": "Current model: Opus 5", "total_cost_usd": 0,
               "usage": {"input_tokens": 0, "output_tokens": 0}}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    monkeypatch.setattr(webui, "_local", {})
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "/model"})
    await asyncio.sleep(0)

    got = await (await client.get("/api/status")).json()
    assert got["local"]["web:pane-1"] == "Current model: Opus 5"


async def test_normal_answer_does_not_ride_the_local_channel(client, monkeypatch, tmp_path):
    """Иначе обычный ответ встал бы в панель дважды: его же текст лежит в `result`,
    а из транскрипта панель его уже вытянула."""
    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        yield {"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "result", "result": "готово", "total_cost_usd": 0.02,
               "usage": {"output_tokens": 20}}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    monkeypatch.setattr(webui, "_local", {})
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "привет"})
    await asyncio.sleep(0)

    got = await (await client.get("/api/status")).json()
    assert got["local"] == {}


async def test_session_name_from_panel(client, tmp_path):
    """Имя из панели видно в списке, пустое его снимает, чужой id не принимается.

    Список сервер собирает в потоке, а имя лежит в sqlite — заодно проверяем, что
    чтение из рабочего потока не падает на чужом соединении.
    """
    proj = str(tmp_path / "proj")
    d = tmp_path / "transcripts" / sessions.slug(proj)
    d.mkdir(parents=True)
    sid = "11111111-2222-3333-4444-555555555555"
    (d / f"{sid}.jsonl").write_text(json.dumps({"type": "last-prompt", "lastPrompt": "ну ещё раз"}))
    url = "/api/sessions?project=" + proj

    assert (await client.post("/api/name", json={"session": sid, "name": "разбор логов"})).status == 200
    assert [r["title"] for r in await (await client.get(url)).json()] == ["разбор логов"]

    await client.post("/api/name", json={"session": sid, "name": "  "})
    assert [r["title"] for r in await (await client.get(url)).json()] == ["ну ещё раз"]

    bad = await client.post("/api/name", json={"session": "../../etc/passwd", "name": "x"})
    assert bad.status == 400


async def test_effort_reaches_the_cli_and_junk_does_not(client, tmp_path, fake_run):
    """Усилие выбирается в панели и уходит в `claude --effort`. Список закрытый: CLI на
    незнакомое значение не падает, а молча берёт своё — и панель показывала бы одно, а
    claude думал бы другим."""
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x", "effort": "xhigh"})
    await asyncio.sleep(0)
    assert fake_run[0]["effort"] == "xhigh"

    r = await client.post("/api/prompt", json={
        "pane": "pane-2", "project": str(tmp_path / "proj"), "prompt": "x", "effort": "бред"})
    assert r.status == 400
    assert len(fake_run) == 1


def test_run_puts_effort_next_to_model():
    """Флаг собирается в argv рядом с `--model`. Проверяем строку команды, а не вызов:
    ошибиться тут значит запустить claude без усилия и не заметить."""
    import inspect
    src = inspect.getsource(runner.run)
    assert 'argv += ["--effort", effort]' in src


async def test_projects_carry_session_counts(client, tmp_path, monkeypatch):
    """Число сессий у проекта отдаётся перечислением каталога. Оно нужно свёрнутой строке
    дерева: списки сессий панель берёт только у раскрытых, потому что там сервер читает
    транскрипт на каждую строку ради заголовка."""
    cwd = tmp_path / "proj"
    d = tmp_path / "transcripts" / sessions.slug(str(cwd))
    d.mkdir(parents=True)
    for sid in ("11111111", "22222222"):
        (d / f"{sid}-1111-4111-8111-111111111111.jsonl").write_text("{}\n")
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "transcripts")

    rows = await (await client.get("/api/projects")).json()
    # Каталог транскриптов в фикстуре лежит рядом с проектами и сам попадает в список —
    # смотрим только на нужную строку.
    assert {r["name"]: r["sessions"] for r in rows}["proj"] == 2


def test_auth_tells_refreshable_from_dead(tmp_path, monkeypatch):
    """Три состояния, а не два. Доступ живёт часы и меняется сам по refresh-токену;
    когда истекает и он, прогон отвечает «could not be refreshed», и помогает только
    новый вход. По одному `expiresAt` эти случаи неразличимы."""
    creds = tmp_path / "creds.json"
    monkeypatch.setattr(account, "CREDS", str(creds))
    soon, later = (time.time() + 600) * 1000, (time.time() + 5 * 86400) * 1000

    assert account.auth()["ok"] is False                      # файла нет

    creds.write_text(json.dumps({"claudeAiOauth": {"expiresAt": soon,
                                                   "refreshTokenExpiresAt": later}}))
    got = account.auth()
    assert (got["ok"], got["fresh"], got["renewable"]) == (True, True, True)

    creds.write_text(json.dumps({"claudeAiOauth": {"expiresAt": 0,
                                                   "refreshTokenExpiresAt": later}}))
    got = account.auth()
    assert (got["fresh"], got["renewable"]) == (False, True)   # обновится прогоном

    creds.write_text(json.dumps({"claudeAiOauth": {"expiresAt": 0,
                                                   "refreshTokenExpiresAt": 0}}))
    got = account.auth()
    assert (got["fresh"], got["renewable"]) == (False, False)  # только вход руками

    creds.write_text("не json")
    assert account.auth()["ok"] is False


async def test_login_code_without_a_started_flow_is_409(client):
    """Код без начатого входа принимать не за что: pty с `claude auth login` не поднят."""
    r = await client.post("/api/login/code", json={"code": "123"})
    assert r.status == 409




async def test_manual_stop_is_not_an_error(client, tmp_path, monkeypatch):
    """Стоп убивает claude с rc=143, и мусор из его stderr не должен выглядеть ошибкой."""
    async def fake(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
             tools=None, mode=None, job="", deny=None):
        yield {"type": "system", "session_id": "11111111-2222-3333-4444-555555555555"}
        webui._stopping.add(scope)  # нажали стоп посреди прогона
        yield {"type": "_bot", "kind": "error", "rc": 143, "text": "⚠ claude.ai connectors"}

    monkeypatch.setattr(runner, "run", fake)
    monkeypatch.setattr(runner, "busy", lambda scope: False)
    monkeypatch.setattr(webui, "_errors", {})
    await client.post("/api/prompt", json={
        "pane": "pane-1", "project": str(tmp_path / "proj"), "prompt": "x"})
    await asyncio.sleep(0)

    errors = (await (await client.get("/api/status")).json())["errors"]
    assert errors["web:pane-1"] == "остановлено"
