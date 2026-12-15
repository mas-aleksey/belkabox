"""Подстраховка на все тесты: живой `/data/bot.db` трогать нельзя.

`sessions.title` читает имя сессии из `store`, а через него проходят все списки — то
есть в базу теперь лезут и тесты, которые про `store` ничего не знают. Без этой
фикстуры они создавали бы таблицы в боевом файле бота. Кто подменяет `DB_PATH` сам,
делает это после и ничего не теряет.
"""

import threading

import pytest

import store


@pytest.fixture(autouse=True)
def _tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "store.db"))
    monkeypatch.setattr(store, "_local", threading.local())


@pytest.fixture(autouse=True)
def _no_api_key(tmp_path, monkeypatch):
    """Ключ API из окружения или живого settings.json перевёл бы тесты подписки в режим
    ключа: бот в песочнице и сам ходит по ключу."""
    import account
    monkeypatch.setattr(account, "SETTINGS", str(tmp_path / "settings.json"))
    for k in account.KEY_VARS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(autouse=True)
def _no_root_only(monkeypatch):
    """У ассистента `ROOT_ONLY=1` в окружении: без этого тесты, запущенные в нём, видят
    один проект вместо списка и валятся пачкой. Кому он нужен, ставит его сам."""
    monkeypatch.delenv("ROOT_ONLY", raising=False)


@pytest.fixture(autouse=True)
def _no_tasks(monkeypatch):
    """У ассистента в окружении `TASKS_*`: без этого его папки задач попадают в списки
    проектов, а `TASKS_ANTHROPIC_*` — в окружение контейнера задачи. Кому нужно, ставит сам."""
    import os

    import sessions
    monkeypatch.setattr(sessions, "TASKS_DIR", "")
    for k in [k for k in os.environ if k.startswith("TASKS_")]:
        monkeypatch.delenv(k)


@pytest.fixture(autouse=True)
def _tmp_board(tmp_path_factory, monkeypatch):
    """Папки доски задач в боте — `/data/board`; тесты пишут во временную. Не в `tmp_path`:
    там корень проектов, и папка доски стала бы проектом по умолчанию."""
    import board
    monkeypatch.setattr(board, "DATA", tmp_path_factory.mktemp("data") / "board")
