"""Доска: права, gate, очередь, вопрос-ответ, папки задач, новости, CLI `card`."""

import json
import os

import pytest

import board
import card

ME = board.HUMAN


def add(who, to, title="t", rights=None, **kw):
    w, h = board.apply(who, {"op": "add", "to": to, "title": title, **kw},
                       rights if rights is not None else {"to": [to]})
    return board.get(board.db().execute("SELECT MAX(id) FROM cards").fetchone()[0]), w, h


def do(who, op, **kw):
    return board.apply(who, {"op": op, **kw}, {})


def test_rights():
    with pytest.raises(board.Refused):
        add("a", "b", rights={})  # нет `to` — никому
    c, wake, human = add("a", "b")
    assert (c["author"], c["owner"], c["stage"], wake, human) == ("a", "b", "todo", {"b"}, set())
    with pytest.raises(board.Refused):
        do("a", "move", card=c["id"], stage="doing")  # двигает исполнитель, не автор
    with pytest.raises(board.Refused):
        do("b", "move", card=c["id"], stage="done")  # закрывают done, а не move
    do("b", "move", card=c["id"], stage="review")
    with pytest.raises(board.Refused):
        do("a", "drop", card=c["id"])  # взятую автор уже не снимает
    c2, *_ = add("a", "b")
    do("a", "drop", card=c2["id"], note="не нужно")
    assert board.get(c2["id"])["stage"] == "drop"
    with pytest.raises(board.Refused):
        do("x", "note", card=c["id"], text="чужая")


def test_gate_waits_for_human():
    c, wake, human = add("chats", "manager", rights={"to": ["manager"], "gate": True})
    assert c["stage"] == "new" and wake == set() and human == {c["id"]}
    assert board.news("manager", {}) == ""  # до «да» исполнитель её не видит
    assert board.act({"op": "approve", "card": c["id"]}, []) == {"manager"}
    news = board.news("manager", {})
    assert f"#{c['id']} todo" in news and "пропустил" in news


def test_pool_take_respects_after_and_busy():
    first, *_ = add(ME, "tickets", key="BASE-1")
    nxt, *_ = add(ME, "tickets", after="BASE-1")
    assert board.take("w1", "tickets")["id"] == first["id"]
    assert board.take("w1", "tickets") is None  # занят своей
    assert board.take("w2", "tickets") is None  # следующая ждёт основу
    do("w1", "done", card=first["id"])
    got = board.take("w2", "tickets")
    assert got["id"] == nxt["id"] and got["owner"] == "w2" and got["stage"] == "doing"


def test_ask_and_answer_releases_card():
    c, *_ = add(ME, "dev")
    do("dev", "move", card=c["id"], stage="doing")
    wake, _ = board.apply("dev", {"op": "ask", "to": "decide", "card": c["id"],
                                      "text": "какую ветку?\nподробности"}, {"to": ["decide"]})
    q = board.get(board.db().execute("SELECT MAX(id) FROM cards").fetchone()[0])
    assert q["title"] == "какую ветку?" and q["links"] == {"по": f"#{c['id']}"}
    assert board.get(c["id"])["wait"] == f"#{q['id']}" and wake == {"decide"}
    wake, _ = do("decide", "done", card=q["id"], note="develop")
    back = board.get(c["id"])
    assert back["stage"] == "doing" and back["wait"] is None and wake == {"dev"}
    assert "develop" in board.history(c["id"])[-1]["note"]


def test_wait_on_human_and_hop_limit():
    c, *_ = add(ME, "dev")
    _, human = do("dev", "wait", card=c["id"], on=ME, note="нужен доступ")
    assert human == {c["id"]} and board.get(c["id"])["stage"] == "wait"
    assert board.act({"op": "back", "card": c["id"], "note": "выдал"}, []) == {"dev"}
    assert board.get(c["id"])["stage"] == "todo"
    _, human = board.apply("a", {"op": "add", "to": "b", "title": "t"}, {"to": ["b"]},
                           hop=board.MAX_HOP)  # шестая пересылка подряд
    deep = board.get(max(human))
    assert deep["stage"] == "new" and deep["hop"] == board.MAX_HOP + 1


def test_ingest_by_folder_and_symlinks(tmp_path):
    board.snapshot("a", "/nowhere", {})
    d = board.home("a", "/nowhere")
    (d / "out" / "1.json").write_text(json.dumps({"op": "add", "to": "b", "title": "x"}))
    (d / "out" / "2.json").write_text("{битый")
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"op": "add", "to": "b", "title": "чужой"}))
    os.symlink(secret, d / "out" / "3.json")
    os.mkfifo(d / "out" / "4.json")  # не должен повесить бота
    wake, _ = board.ingest("a", "/nowhere", {"to": ["b"]})
    cards = board._select("1")
    assert [(c["author"], c["title"]) for c in cards] == [("a", "x")] and wake == {"b"}
    assert not list((d / "out").iterdir()) and secret.exists()

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(elsewhere, board.DATA / "evil")
    assert board._dir("evil", "/nowhere") is None
    board.snapshot("evil", "/nowhere", {})
    board.ingest("evil", "/nowhere", {})
    assert not list(elsewhere.iterdir())


def test_refusals_reach_the_job_once():
    board.snapshot("a", "/nowhere", {})
    out = board.home("a", "/nowhere") / "out"
    (out / "1.json").write_text(json.dumps({"op": "add", "to": "zz", "title": "мимо"}))
    board.ingest("a", "/nowhere", {"to": ["b"]})
    assert "Не применено: card add мимо: a не ставит карточки для zz" in board.news("a", {})
    assert board.news("a", {}) == ""


def test_news_cursor_and_author_filter():
    c, *_ = add("a", "b", text="подробно")
    news = board.news("b", {})
    assert "подробно" in news and "создал" in news
    assert board.news("b", {}) == ""  # курсор сдвинулся
    do("b", "move", card=c["id"], stage="doing")
    assert board.news("a", {}) == ""  # автору статус не интересен
    do("b", "done", card=c["id"], note="готово")
    assert "готово" in board.news("a", {})


def test_cli_writes_op_and_checks_rights(monkeypatch, capsys):
    c, *_ = add(ME, "a")
    board.snapshot("a", "/nowhere", {"to": ["b"]})
    d = board.home("a", "/nowhere")
    monkeypatch.setenv("CARD_DIR", str(d))
    card.main(["list"])
    assert f"#{c['id']} todo" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        card.main(["add", "zzz", "t"])
    with pytest.raises(SystemExit):
        card.main(["move", "999", "doing"])
    card.main(["add", "b", "дальше", "--key", "k1"])
    card.main(["ask", ME, str(c["id"]), "можно?"])  # спросить человека — ждать его
    board.ingest("a", "/nowhere", {"to": ["b"]})
    assert board.find("k1")["author"] == "a"
    assert board.get(c["id"])["wait"] == ME


def test_review_fixes():
    # Карточка в new: исполнитель её не видит и в снимке, автор видит.
    c, *_ = add("chats", "manager", rights={"to": ["manager"], "gate": True})
    assert c["id"] not in [x["id"] for x in board.mine("manager", {})]
    assert c["id"] in [x["id"] for x in board.mine("chats", {})]
    # Текст задаче с gate другой задаче — только новой карточкой.
    with pytest.raises(board.Refused, match="gate"):
        board.apply("chats", {"op": "note", "card": c["id"], "text": "x"}, {"gate": True})
    # «да» человека обнуляет пересылки.
    _, human = board.apply("a", {"op": "add", "to": "b", "title": "t"}, {"to": ["b"]}, hop=board.MAX_HOP)
    deep = max(human)
    board.act({"op": "approve", "card": deep}, [])
    assert board.get(deep)["hop"] == 0
    # Заметка задачи задачу не будит, заметка человека будит.
    n, *_ = add("a", "b")
    assert do("a", "note", card=n["id"], text="к сведению") == (set(), set())
    assert board.act({"op": "note", "card": n["id"], "text": "срочно"}, []) == {"b"}
    # done будит автора-задачу.
    assert do("b", "done", card=n["id"])[0] == {"a"}
    # Ключ закрытой свободен, `after` по номеру — `#номер`.
    k1, *_ = add(ME, "b", key="K")
    do("b", "done", card=k1["id"])
    k2, *_ = add(ME, "b", key="K", after=str(k1["id"]))
    assert board.find("K")["id"] == k2["id"] and k2["after"] == f"#{k1['id']}"
    assert board.find(str(k2["id"]))["id"] == k2["id"]
    # Огромный номер — «нет карточки», а не падение.
    assert board.get(2 ** 70) is None
    with pytest.raises(board.Refused):
        do(ME, "note", card=2 ** 70, text="x")
