import json
import os

import pytest

import sessions
import store


@pytest.fixture
def transcripts(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "TRANSCRIPTS", tmp_path)
    return tmp_path


def write(dir_, sid, *events):
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / f"{sid}.jsonl").write_text("\n".join(json.dumps(e) for e in events))


def test_slug_replaces_every_non_alnum():
    # Не только `/`: подчёркивание в пути ломало поиск папки и давало пустой список.
    # Хвост, а не всю строку: на macOS realpath дописывает /System/Volumes/Data.
    assert sessions.slug("/home/user_1/my.proj").endswith("-home-user-1-my-proj")


def test_recent_title_and_order(transcripts, tmp_path):
    cwd = tmp_path / "proj"
    cwd.mkdir()
    d = transcripts / sessions.slug(str(cwd))
    write(d, "old", {"type": "last-prompt", "lastPrompt": "первый"})
    write(d, "new", {"type": "last-prompt", "lastPrompt": "второй"},
          {"type": "ai-title", "aiTitle": "Заголовок"})
    # Время задаём явно, а не через touch(): overlayfs в контейнере огрубляет метки, и
    # у обоих файлов st_mtime_ns выходил одинаковым — тест падал не на сортировке, а на
    # том, что «свежее» не наступило.
    os.utime(d / "new.jsonl", (1000, 1000))
    os.utime(d / "old.jsonl", (2000, 2000))

    got = sessions.recent(str(cwd))
    assert [(sid, name) for sid, name, _ in got] == [("old", "первый"), ("new", "Заголовок")]
    assert all(age >= 0 for _, _, age in got)


@pytest.mark.parametrize(
    ("seconds", "want"),
    [(5, "5с"), (60, "1м"), (3599, "59м"), (3600, "1ч"), (86400, "1д"), (86400 * 400, "1г")],
)
def test_ago(seconds, want):
    assert sessions.ago(seconds) == want


def test_recent_missing_project(transcripts, tmp_path):
    assert sessions.recent(str(tmp_path / "nope")) == []


def test_title_prefers_ai_title_over_prompt(transcripts, tmp_path):
    # headless-запуски бота пишут только last-prompt, интерактивные — ещё и ai-title
    cwd = tmp_path / "p"
    cwd.mkdir()
    d = transcripts / sessions.slug(str(cwd))
    write(d, "s", {"type": "last-prompt", "lastPrompt": "промпт"})
    assert sessions.title(d / "s.jsonl") == "промпт"


def test_title_prefers_saved_name(transcripts, tmp_path):
    # Имя, заданное человеком, старше вычисленного заголовка: за этим его и задают.
    cwd = tmp_path / "p"
    cwd.mkdir()
    d = transcripts / sessions.slug(str(cwd))
    write(d, "s", {"type": "last-prompt", "lastPrompt": "ну попробуй ещё раз"})
    store.set_name("s", "разбор логов")
    assert sessions.title(d / "s.jsonl") == "разбор логов"
    store.set_name("s", None)  # снятое имя возвращает прежний заголовок
    assert sessions.title(d / "s.jsonl") == "ну попробуй ещё раз"


def test_forget_sessions_drops_name():
    # Иначе ключи имён копятся вечно: транскрипта уже нет, и искать их будет не по чему.
    store.save_session("0", "/projects/p", "sid-1")
    store.set_name("sid-1", "разбор логов")
    assert store.forget_sessions(["sid-1"]) == 1
    assert store.name_of("sid-1") is None


def test_stat_is_last_run_only_and_forgotten_with_session():
    # Панели нужен итог одного, последнего прогона: новый перезаписывает старый.
    store.set_stat("sid-1", 72.0)
    store.set_stat("sid-1", 4.2)
    assert store.stat_of("sid-1")["secs"] == 4.2
    store.set_stat("sid-1", None)  # новый промпт стирает итог прошлого
    assert store.stat_of("sid-1") is None
    store.save_session("0", "/projects/p", "sid-1")
    store.set_stat("sid-1", 10.0)
    store.forget_sessions(["sid-1"])
    assert store.stat_of("sid-1") is None


def msg(role, *blocks):
    return {"type": role, "message": {"content": list(blocks)}}


def test_last_message_takes_last_assistant_text(transcripts, tmp_path):
    # Последний ответ, а не последнее событие: сессия часто обрывается на инструменте,
    # и тогда показываем предыдущий текст, а не пустоту.
    d = transcripts / "p"
    write(
        d, "s",
        msg("assistant", {"type": "text", "text": "первый"}),
        msg("user", {"type": "text", "text": "вопрос"}),
        msg("assistant", {"type": "thinking", "thinking": "мысли"},
            {"type": "text", "text": "второй"}),
        msg("assistant", {"type": "tool_use", "name": "Bash", "input": {}}),
    )
    assert sessions.last_message(d / "s.jsonl") == "второй"


def test_last_message_empty_session(transcripts, tmp_path):
    d = transcripts / "p"
    write(d, "s", {"type": "user", "message": {"content": "привет"}})
    assert sessions.last_message(d / "s.jsonl") == ""


def test_root_only_lists_projects_dir_itself(tmp_path, monkeypatch):
    # У ассистента проект один — сам корень, подкаталоги в список не попадают.
    (tmp_path / "careers").mkdir()
    monkeypatch.setattr(sessions, "PROJECTS_DIR", tmp_path)
    assert sessions.projects() == [tmp_path / "careers"]
    monkeypatch.setenv("ROOT_ONLY", "1")
    assert sessions.projects() == [tmp_path]


def test_purge_jobs_only_marked_and_old(transcripts, monkeypatch):
    # Сессии задач старше порога уходят, разговор человека той же давности остаётся.
    import asyncio
    d = transcripts / "-projects-jobs"
    for sid in ("job-old", "job-new", "human-old"):
        write(d, sid, {"type": "last-prompt", "lastPrompt": sid})
    old = os.path.getmtime(d / "job-new.jsonl") - 2 * 86400
    for sid in ("job-old", "human-old"):
        os.utime(d / f"{sid}.jsonl", (old, old))
    store.mark_job_session("job-old")
    store.mark_job_session("job-new")
    monkeypatch.setattr(sessions, "JOB_SESSIONS_DAYS", "1")
    killed = asyncio.run(sessions.purge_jobs())
    assert killed["sessions"] == 1
    assert sorted(p.stem for p in d.glob("*.jsonl")) == ["human-old", "job-new"]
    assert store.job_sessions() >= {"job-new"} and "job-old" not in store.job_sessions()
