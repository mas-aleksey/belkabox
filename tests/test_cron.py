"""Расписание: разбор cron, файл без рестарта, запуск той же дорогой, что из панели."""

import asyncio
import itertools
import json
import os
from datetime import datetime

import pytest
from aiohttp.test_utils import TestClient, TestServer

os.environ.setdefault("TG_BOT_TOKEN", "x")  # app читает env на импорте

import board
import cron
import runner
import sessions
import store
import webui

# Отпечаток файла — mtime и размер. Две записи подряд одной длины могут попасть в одну
# и ту же mtime, поэтому тест двигает её сам.
_mtime = itertools.count(10**18, 10**9)


def write(path, data) -> None:
    path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
    os.utime(path, ns=(0, next(_mtime)))


@pytest.fixture(autouse=True)
def schedule(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    monkeypatch.setattr(sessions, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(cron, "SCHEDULE", tmp_path / "schedule.json")
    monkeypatch.setattr(cron, "_cache", {"stamp": None, "jobs": [], "error": None})
    monkeypatch.setattr(cron, "_running", set())
    monkeypatch.setattr(cron, "_keys", {})
    yield tmp_path / "schedule.json"
    for d in (runner._queues, runner._last, runner._runs):
        d.clear()


def test_tool_args():
    assert runner.tool_args(None) == ["--mcp-config", runner.MCP]
    assert runner.tool_args([]) == ["--tools", "", "--strict-mcp-config"]
    assert runner.tool_args(["Bash", "Read"]) == ["--tools", "Bash,Read", "--strict-mcp-config"]
    assert runner.tool_args(["Read", "mcp__playwright__browser_navigate"]) == [
        "--tools", "Read", "--mcp-config", runner.MCP]


@pytest.mark.parametrize("tools", ["Bash", ["Bash Read"], [1], ["--x"], {"Bash": 1}])
def test_check_tools_rejects(tools):
    with pytest.raises(ValueError):
        runner.check_tools(tools)


def test_parse():
    s = cron.parse("*/15 9-17 1,15 * 7")
    assert s.minutes == {0, 15, 30, 45}
    assert s.hours == set(range(9, 18))
    assert s.days == {1, 15}
    assert s.weekdays == {0}
    assert not s.any_day and not s.any_weekday
    assert cron.parse("5/20 * * * *").minutes == {5, 25, 45}


@pytest.mark.parametrize("expr", [None, "", "* * * *", "* * * * * *", "60 * * * *",
                                  "* 24 * * *", "* * 0 * *", "*/0 * * * *", "5-1 * * * *",
                                  "0 9 * * mon", "1,,2 * * * *"])
def test_parse_rejects(expr):
    with pytest.raises(ValueError):
        cron.parse(expr)


def test_matches_days_or():
    """Ограничены оба дневных поля — хватает любого, как в cron."""
    s = cron.parse("0 9 13 * 5")
    assert cron.matches(s, datetime(2026, 11, 13, 9, 0))  # пятница, 13-е
    assert cron.matches(s, datetime(2026, 11, 20, 9, 0))  # пятница
    assert cron.matches(s, datetime(2026, 12, 13, 9, 0))  # воскресенье, 13-е
    assert not cron.matches(s, datetime(2026, 11, 19, 9, 0))
    assert not cron.matches(s, datetime(2026, 11, 20, 9, 1))
    weekdays = cron.parse("0 9 * * 1-5")
    assert cron.matches(weekdays, datetime(2026, 11, 30, 9, 0))  # понедельник
    assert not cron.matches(weekdays, datetime(2026, 11, 29, 9, 0))  # воскресенье


def test_next_run():
    after = datetime(2026, 11, 30, 23, 59, 30)
    assert cron.next_run(cron.parse("* * * * *"), after) == datetime(2026, 12, 1, 0, 0)
    assert cron.next_run(cron.parse("30 8 * * 1"), after) == datetime(2026, 12, 7, 8, 30)
    assert cron.next_run(cron.parse("0 0 1 1 *"), after) == datetime(2027, 1, 1, 0, 0)
    assert cron.next_run(cron.parse("0 0 29 2 *"), after) == datetime(2028, 2, 29, 0, 0)
    assert cron.next_run(cron.parse("0 0 30 2 *"), after) is None
    # Строго после: текущая минута уже прошла.
    assert cron.next_run(cron.parse("0 9 * * *"), datetime(2026, 12, 1, 9, 0)) == \
        datetime(2026, 12, 2, 9, 0)


def test_load_without_restart(schedule):
    assert cron.load() == ([], None)
    write(schedule, "")
    assert cron.load() == ([], None)
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi"}])
    assert [j.name for j in cron.load()[0]] == ["a"]
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi"},
                     {"name": "b", "cron": "0 9 * * *", "prompt": "hi", "enabled": False}])
    assert [(j.name, j.enabled) for j in cron.load()[0]] == [("a", True), ("b", False)]
    schedule.unlink()
    assert cron.load() == ([], None)


def test_broken_file_keeps_jobs(schedule):
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi"}])
    cron.load()
    write(schedule, '[{"name": "a",')
    jobs, err = cron.load()
    assert [j.name for j in jobs] == ["a"]
    assert err.startswith("schedule.json:")
    write(schedule, {"name": "a"})
    assert [j.name for j in cron.load()[0]] == ["a"]
    write(schedule, [])
    assert cron.load() == ([], None)


def test_bad_entry_disables_only_itself(schedule):
    ok = {"cron": "0 9 * * *", "prompt": "hi"}
    write(schedule, [
        {"name": "ok", **ok, "tools": [], "model": "sonnet", "effort": "low"},
        {"name": "ok", **ok},
        {"name": "with space", **ok},
        {"name": "c", **ok, "cron": "0 9 * *"},
        {"name": "d", **ok, "tool": []},
        {"name": "e", **ok, "tools": "Bash"},
        {"name": "f", **ok, "prompt": "  "},
        {"name": "g", **ok, "effort": "huge"},
        {"name": "h", **ok, "enabled": "no"},
        {"name": "i", **ok, "deny": "Bash"},
        "строка",
    ])
    jobs, err = cron.load()
    assert err is None
    assert [(j.name, bool(j.error)) for j in jobs] == [
        ("ok", False), ("ok", True), ("#3", True), ("c", True), ("d", True), ("e", True),
        ("f", True), ("g", True), ("h", True), ("i", True), ("#11", True)]
    assert jobs[0].tools == [] and jobs[0].model == "sonnet"
    assert "tool" in jobs[4].error


def test_toggle(schedule):
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "привет"}])
    assert cron.toggle("a") is False
    saved = json.loads(schedule.read_text(encoding="utf-8"))
    assert saved == [{"name": "a", "cron": "* * * * *", "prompt": "привет", "enabled": False}]
    assert cron.find("a").enabled is False
    assert cron.toggle("a") is True
    with pytest.raises(ValueError):
        cron.toggle("nope")
    write(schedule, "[")
    with pytest.raises(ValueError):
        cron.toggle("a")


def fake_launch(calls, gate):
    def launch(pane, prompt, project, session_id, model, effort, tools, mode=None, job="",
               deny=None):
        calls.append({"pane": pane, "prompt": prompt, "project": project, "tools": tools,
                      "job": job, **({"deny": deny} if deny else {})})
        got = asyncio.get_running_loop().create_future()
        got.set_result("sid-1")

        async def run():
            await gate.wait()
            return ""
        return asyncio.create_task(run()), got, 0
    return launch


async def test_start_once_and_history(schedule, tmp_path):
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi", "tools": []}])
    calls, gate = [], asyncio.Event()
    launch = fake_launch(calls, gate)
    job = cron.find("a")
    assert cron.start(job, launch) == ""
    assert cron.start(job, launch) == "прошлый запуск ещё идёт"
    await asyncio.sleep(0.01)
    rec = cron.last("a")
    assert rec["session"] == "sid-1" and "end" not in rec
    assert cron.listing()["jobs"][0]["running"] is True
    gate.set()
    await asyncio.gather(*cron._tasks)
    rec = cron.last("a")
    assert rec["end"] >= rec["at"] and rec["error"] == ""
    assert calls == [{"pane": "cron-a", "prompt": "hi", "project": str(tmp_path / "proj"),
                      "tools": [], "job": "a"}]
    assert cron.start(job, launch) == ""  # прошлый закончился — снова можно
    await asyncio.gather(*cron._tasks)


async def test_deny_reaches_launch_and_cli(schedule):
    """Запрет только планового запуска: строка расписания → `launch` → `--disallowedTools`."""
    rule = "Bash(python3 x.py send:*)"
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi", "deny": [rule]}])
    calls, gate = [], asyncio.Event()
    gate.set()
    assert cron.start(cron.find("a"), fake_launch(calls, gate)) == ""
    await asyncio.gather(*cron._tasks)
    assert calls[0]["deny"] == [rule]
    import inspect
    assert 'argv += ["--disallowedTools", *deny]' in inspect.getsource(runner.run)


async def test_tick_skips_disabled_and_broken(schedule):
    write(schedule, [{"name": "on", "cron": "0 9 * * *", "prompt": "hi"},
                     {"name": "off", "cron": "0 9 * * *", "prompt": "hi", "enabled": False},
                     {"name": "bad", "cron": "0 9 * * *", "prompt": ""},
                     {"name": "later", "cron": "0 10 * * *", "prompt": "hi"}])
    calls, gate = [], asyncio.Event()
    gate.set()
    cron.tick(datetime(2026, 12, 1, 9, 0), fake_launch(calls, gate))
    await asyncio.gather(*cron._tasks)
    assert [c["pane"] for c in calls] == ["cron-on"]


async def test_unknown_project_is_recorded(schedule):
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi", "project": "nope"}])
    assert cron.start(cron.find("a"), None) == "нет такого проекта: nope"
    assert cron.last("a")["error"] == "нет такого проекта: nope"


async def test_api(schedule, monkeypatch):
    async def fake_run(prompt, cwd, session_id=None, model=None, scope="0", effort=None,
                       tools=None, mode=None, job="", deny=None):
        assert scope == "web:cron-a" and tools == [] and session_id is None
        yield {"type": "system", "subtype": "init",
               "session_id": "11111111-2222-3333-4444-555555555555"}
        yield {"type": "result", "result": "готово"}

    monkeypatch.setattr(runner, "run", fake_run)
    write(schedule, [{"name": "a", "cron": "0 9 * * *", "prompt": "hi", "tools": []},
                     {"name": "b", "cron": "bad", "prompt": "hi"}])
    c = TestClient(TestServer(webui.build()))
    await c.start_server()
    try:
        data = await (await c.get("/api/cron")).json()
        assert data["exists"] and data["error"] is None
        a, b = data["jobs"]
        assert a["next"] and not a["error"] and a["last"] is None
        assert b["error"] and b["next"] is None

        assert (await c.post("/api/cron/run", json={"name": "zz"})).status == 404
        assert (await c.post("/api/cron/run", json={"name": "b"})).status == 400
        assert (await c.post("/api/cron/run", json={"name": "a"})).status == 200
        await asyncio.gather(*cron._tasks)
        last = (await (await c.get("/api/cron")).json())["jobs"][0]["last"]
        assert last["session"] == "11111111-2222-3333-4444-555555555555"
        assert last["error"] == ""

        r = await c.post("/api/cron/toggle", json={"name": "a"})
        assert await r.json() == {"enabled": False}
        data = await (await c.get("/api/cron")).json()
        assert data["jobs"][0]["enabled"] is False and data["jobs"][0]["next"] is None
        assert (await c.post("/api/cron/toggle", json={"name": "zz"})).status == 400

        write(schedule, "{")
        data = await (await c.get("/api/cron")).json()
        assert data["error"] and len(data["jobs"]) == 2
    finally:
        await c.close()


async def test_check_and_notify(schedule, tmp_path, monkeypatch):
    """Пустой check — ни модели, ни записи в истории; непустой едет в промпт, а итог
    разговора — в notify. «-» в конце разговора — тишина."""
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi", "check": "x",
                      "notify": True, "mode": "dontAsk"}])
    out = {"text": ""}

    async def fake_check(cmd, cwd, job=""):
        return 0, out["text"]
    monkeypatch.setattr(runner, "check", fake_check)
    sent = []

    async def fake_notify(*args):
        sent.append(args)
    monkeypatch.setattr(cron, "NOTIFY", fake_notify)
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "t")
    project = str(tmp_path / "proj")
    talk = tmp_path / "t" / sessions.slug(project) / "sid-1.jsonl"
    talk.parent.mkdir(parents=True)
    calls, gate = [], asyncio.Event()
    gate.set()
    job = cron.find("a")

    assert cron.start(job, fake_launch(calls, gate)) == ""
    await asyncio.gather(*cron._tasks)
    assert calls == [] and cron.last("a") is None and sent == []

    for said, expect in (("готово", "готово"), ("-", None)):
        talk.write_text(json.dumps({"type": "assistant", "message": {
            "content": [{"type": "text", "text": said}]}}) + "\n")
        out["text"] = "новое письмо"
        sent.clear()
        assert cron.start(job, fake_launch(calls, gate)) == ""
        await asyncio.gather(*cron._tasks)
        assert calls[-1]["prompt"] == "hi\n\nновое письмо"
        assert sent == ([("a", expect, project, "sid-1")] if expect else [])


async def test_failed_run_keeps_check_output(schedule, monkeypatch):
    """Check уже отметил вывод увиденным. Упал запуск — вывод едет в следующий вместе с
    новым, даже при пустом check. Удачный запуск его забывает. После `TRIES` неудач вывод
    уходит в уведомление как есть и больше не повторяется."""
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi", "check": "x",
                      "notify": True}])
    outs = iter(["письмо 1", "письмо 2", "", "", "письмо 3", "письмо 4", ""])
    errors = iter(["лимит", "лимит", "лимит", "", "лимит", ""])

    async def fake_check(cmd, cwd, job=""):
        return 0, next(outs)
    monkeypatch.setattr(runner, "check", fake_check)
    sent = []

    async def fake_notify(name, text, project, sid):
        sent.append(text)
    monkeypatch.setattr(cron, "NOTIFY", fake_notify)
    calls = []

    def launch(pane, prompt, *args, **kw):
        # Хранится до запуска: рестарт бота посреди прогона ошибки не даст.
        assert store.get(cron._held_key("a"))
        calls.append(prompt.removeprefix("hi\n\n"))
        got = asyncio.get_running_loop().create_future()
        got.set_result(None)

        async def run():
            return next(errors)
        return asyncio.create_task(run()), got, 0

    for _ in range(7):
        assert cron.start(cron.find("a"), launch) == ""
        await asyncio.gather(*cron._tasks)
    both = "письмо 1\n\nписьмо 2"
    assert calls == ["письмо 1", both, both, "письмо 3", "письмо 4", "письмо 4"]
    assert len(sent) == 4 and sent[0].endswith("попытка 1 из 3.")
    assert "больше не повторю" in sent[2] and sent[2].endswith(both)
    assert store.get(cron._held_key("a")) is None


def test_project_of_task(tmp_path, monkeypatch):
    """Строка расписания находит папку задачи по пути от `/projects`: `tasks/<имя>`."""
    monkeypatch.setattr(sessions, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sessions, "TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("ROOT_ONLY", "1")
    (tmp_path / "tasks" / "probe").mkdir(parents=True)
    want = str(tmp_path / "tasks" / "probe")
    assert cron.project_of("tasks/probe") == want == cron.project_of(want + "/")
    assert cron.project_of("") == str(tmp_path)
    for bad in ("tasks", "/etc", str(tmp_path / "nope")):
        with pytest.raises(ValueError):
            cron.project_of(bad)


def test_notify_topic(monkeypatch):
    """Итог задачи — в её топик группы, топик привязан к проекту и разговору задачи.
    Удалённый в клиенте топик заводится заново."""
    import asyncio

    from aiogram.exceptions import TelegramBadRequest

    import app

    sent, made = [], []

    class Bot:
        async def create_forum_topic(self, chat, name):
            made.append(name)
            return type("T", (), {"message_thread_id": 40 + len(made)})()

        async def send_message(self, chat, text, message_thread_id=None, **kw):
            if message_thread_id == 41 and len(made) == 1 and sent:
                raise TelegramBadRequest(method=None, message="message thread not found")
            sent.append((chat, message_thread_id))

    monkeypatch.setenv("TG_NOTIFY_CHAT", "-100")
    monkeypatch.delenv("WEB_SELF", raising=False)
    asyncio.run(app.notify(Bot(), "probe", "итог", "/p/tasks/probe", "sid-1"))
    assert sent == [("-100", 41)] and made == ["probe"]
    assert store.get("41:cwd") == "/p/tasks/probe" and store.session_of("41", "/p/tasks/probe") == "sid-1"
    asyncio.run(app.notify(Bot(), "probe", "итог", "/p/tasks/probe", "sid-2"))
    assert made == ["probe", "probe"] and sent[-1] == ("-100", 42)
    assert store.session_of("42", "/p/tasks/probe") == "sid-2"
    # Длинный итог — сводка — уходит целиком, несколькими сообщениями в тот же топик.
    sent.clear()
    asyncio.run(app.notify(Bot(), "probe", "строка сводки\n" * 600, "/p/tasks/probe", "sid-3"))
    assert len(sent) > 1 and set(sent) == {("-100", 42)}


async def test_hook(schedule, monkeypatch):
    """Сигнал: токен, только задачи с `hook`, пачка сигналов — один запуск, сигнал во время
    запуска — один повтор после него, вне часов — тишина. Задача без cron — только сигналы."""
    monkeypatch.setattr(cron, "HOOK_DELAY", 0.01)
    monkeypatch.setattr(cron, "_waiting", set())
    monkeypatch.setattr(cron, "_again", set())
    monkeypatch.setenv("HOOK_TOKEN", "t")
    now = datetime.now().hour
    write(schedule, [{"name": "a", "hook": True, "prompt": "hi"},
                     {"name": "night", "hook": f"{(now + 1) % 24}", "prompt": "hi"},
                     {"name": "plain", "cron": "0 9 * * *", "prompt": "hi"},
                     {"name": "bad", "hook": "25", "prompt": "hi"}])
    assert cron.find("a").spec is None and not cron.find("a").error
    assert cron.find("bad").error.startswith("hook")
    calls, gate = [], asyncio.Event()
    monkeypatch.setattr(webui, "launch", fake_launch(calls, gate))
    c = TestClient(TestServer(webui.build()))
    await c.start_server()
    try:
        def hook(name, token="t"):
            return c.post(f"/hook/{name}", headers={"Authorization": f"Bearer {token}"})
        assert (await hook("a", "x")).status == 401
        assert (await hook("plain")).status == 404
        assert (await hook("bad")).status == 404
        assert (await (await hook("night")).json())["note"].startswith("вне часов")

        for _ in range(5):
            assert (await hook("a")).status == 202
        await asyncio.sleep(0.05)
        assert len(calls) == 1  # пачка склеилась
        for _ in range(3):
            assert (await (await hook("a")).json())["note"] == "идёт запуск, повтор после него"
        gate.set()
        await asyncio.gather(*cron._tasks)
        await asyncio.sleep(0.05)
        await asyncio.gather(*cron._tasks)
        assert len(calls) == 2  # три сигнала во время запуска — один повтор
        assert not cron._again and not cron._waiting
    finally:
        await c.close()
    monkeypatch.delenv("HOOK_TOKEN")
    c = TestClient(TestServer(webui.build()))
    await c.start_server()
    try:
        assert (await c.post("/hook/a", headers={"Authorization": "Bearer "})).status == 401
    finally:
        await c.close()


async def test_cards_rights_news_and_ingest(schedule):
    """`cards` проверяется при загрузке, очередь не может зваться как задача. Карточка для
    задачи едет в её промпт, а записанное ею во время запуска бот применяет после него."""
    write(schedule, [{"name": "a", "cron": "* * * * *", "prompt": "hi",
                      "cards": {"to": ["b"], "pool": "q"}},
                     {"name": "b", "cron": "* * * * *", "prompt": "hi", "cards": {"pool": "a"}},
                     {"name": "c", "cron": "* * * * *", "prompt": "hi", "cards": {"to": "b"}}])
    assert cron.find("a").cards == {"to": ["b"], "pool": "q"} and not cron.find("a").error
    assert "pool" in cron.find("b").error and cron.find("c").error.startswith("cards")
    assert cron.names() == ["a", "q", board.HUMAN]
    with pytest.raises(board.Refused):  # опечатка в имени из панели
        board.act({"op": "add", "to": "zz", "title": "t"}, cron.names())
    board.act({"op": "add", "to": "a", "title": "сделай", "text": "подробно"}, cron.names())
    with pytest.raises(board.Refused, match="zz"):
        board.act({"op": "give", "card": 1, "to": "zz"}, cron.names())
    calls = []

    def launch(pane, prompt, project, *args, job="", **kw):
        calls.append(prompt)
        out = board.home(job, project) / "out"
        (out / "1.json").write_text(json.dumps({"op": "add", "to": "b", "title": "дальше"}))
        got = asyncio.get_running_loop().create_future()
        got.set_result("sid-1")

        async def run():
            return ""
        return asyncio.create_task(run()), got, 0

    assert cron.start(cron.find("a"), launch) == ""
    await asyncio.gather(*cron._tasks)
    assert "## Доска" in calls[0] and "подробно" in calls[0]
    assert [(c["author"], c["owner"]) for c in board.listing()][-1] == ("a", "b")


def test_poke_pool_wakes_as_many_free_as_ready(schedule, monkeypatch):
    write(schedule, [{"name": f"w{i}", "hook": True, "prompt": "hi", "cards": {"pool": "q"}}
                     for i in range(3)])
    woken = []
    monkeypatch.setattr(cron, "_launch", object())
    monkeypatch.setattr(cron, "wake", lambda j, launch: woken.append(j.name) or "")
    for _ in range(2):
        board.act({"op": "add", "to": "q", "title": "t"}, ["q"])
    board.take("w0", "q")  # w0 занят, в очереди осталась одна
    cron.poke({"q"})
    assert woken == ["w1"]


async def test_each_runs_a_session_per_key(schedule, tmp_path, monkeypatch):
    """`each`: прогон на ключ, не больше `each` сразу, лишний ключ ждёт места. Идущие ключи
    check видит в `EACH_BUSY`, следующий текст ключа продолжает его сессию без промпта задачи.
    Из очереди задача берёт до `each` карточек."""
    write(schedule, [{"name": "t", "cron": "* * * * *", "prompt": "hi", "check": "x", "each": 2,
                      "cards": {"pool": "q"}},
                     {"name": "bad", "cron": "* * * * *", "prompt": "hi", "each": 2}])
    assert cron.find("t").each == 2 and "each" in cron.find("bad").error
    for i in range(3):
        board.act({"op": "add", "to": "q", "title": f"k{i}"}, ["q"])
    out, seen = {"text": ""}, []

    async def fake_check(cmd, cwd, job=""):
        seen.append(cmd.split(";")[0])
        return 0, out["text"]
    monkeypatch.setattr(runner, "check", fake_check)
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path / "t")
    talk = tmp_path / "t" / sessions.slug(str(tmp_path / "proj"))
    talk.mkdir(parents=True)
    gates, calls = {}, []

    def launch(pane, prompt, project, sid, *args, **kw):
        calls.append((pane, prompt, sid))
        got = asyncio.get_running_loop().create_future()
        got.set_result(sid or f"s-{pane}")
        (talk / f"{got.result()}.jsonl").touch()
        gates[pane] = asyncio.Event()

        async def run():
            await gates[pane].wait()
            return ""
        return asyncio.create_task(run()), got, 0

    job = cron.find("t")
    line = lambda k, t: json.dumps({"key": k, "text": t})  # noqa: E731
    out["text"] = "\n".join([line("A", "a1"), line("B", "b1"), line("C", "c1")])
    assert cron.start(job, launch) == ""
    await asyncio.sleep(0.01)
    assert board.busy("t") == 2  # взяла две из трёх
    assert calls == [("cron-t-A", "hi\n\nслот 0\na1", None), ("cron-t-B", "hi\n\nслот 1\nb1", None)]
    assert cron.listing()["jobs"][0]["running"] is True

    out["text"] = line("C", "c2")
    assert cron.start(job, launch) == ""  # check идёт, пока ключи работают
    await asyncio.sleep(0.01)
    assert seen[-1] == "export EACH_BUSY='A B'" and len(calls) == 2  # места нет, C ждёт

    gates["cron-t-A"].set()
    await asyncio.sleep(0.01)
    out["text"] = line("A", "a2")
    assert cron.start(job, launch) == ""
    await asyncio.sleep(0.01)
    assert calls[2:] == [("cron-t-C", "hi\n\nслот 0\nc1\n\nc2", None)]  # ждавший первым, A ждёт места

    gates["cron-t-B"].set()
    await asyncio.sleep(0.01)
    out["text"] = ""
    assert cron.start(job, launch) == ""
    await asyncio.sleep(0.01)
    assert calls[3:] == [("cron-t-A", "слот 1\na2", "s-cron-t-A")]  # та же сессия, без промпта задачи
    for g in gates.values():
        g.set()
    await asyncio.gather(*cron._tasks)
