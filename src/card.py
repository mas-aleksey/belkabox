#!/usr/bin/env python3
"""card — доска задач песочницы изнутри задачи по расписанию.

Читает снимок своих карточек из `$CARD_DIR/cards.json` и пишет действия файлами в
`$CARD_DIR/out/`. Бот применяет их после запуска, проверив права ещё раз: номер новой
карточки появится только тогда. Связать две новые карточки — через `--key` и `--after`.

  card [list]                    мои карточки и очередь, где я участник
  card show #12                  карточка с текстом и историей
  card add КОМУ "заголовок" [текст|-] [--key K] [--after #12|K]
  card ask КОМУ #12 "вопрос"     вопрос карточкой; #12 ждёт ответа
  card wait #12 "причина" [--on #13|я]   без --on — своё условие, снимать `card back`
  card back #12 [заметка]        ожидание снято, работа продолжается
  card move #12 СТАТУС           todo, doing или свой: review, stand…
  card note #12 текст
  card link #12 k=v ...
  card done #12 [итог]
  card drop #12 [почему]

Текст `-` читается из stdin. КОМУ — задача, очередь или «я». «после #12» — карточка ждёт
закрытия #12, браться рано. Что бот отклонил, придёт в следующий запуск.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

HUMAN = "я"
STAGE_RE = re.compile(r"[a-z][a-z-]{1,19}\Z")


def fail(msg: str):
    sys.exit(f"card: {msg}")


def load() -> tuple[Path, dict]:
    d = os.environ.get("CARD_DIR")
    if not d:
        fail("работает только в задаче по расписанию: нет CARD_DIR")
    try:
        return Path(d), json.loads((Path(d) / "cards.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        fail("снимка доски нет — бот ещё не запускал эту задачу с доской")


def line(c: dict) -> str:
    wait = f" ждёт {c['wait'] or 'своё условие'}" if c["stage"] == "wait" else ""
    after = f" после {c['after']}" if c["after"] else ""  # бот кладёт сюда только незакрытую основу
    links = "".join(f" {k}={v}" for k, v in c["links"].items())
    return f"#{c['id']} {c['stage']}{wait}{after} «{c['title']}» от {c['author']} для {c['owner']}{links}"


def text(value: str | None) -> str:
    return sys.stdin.read() if value == "-" else value or ""


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="card", description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("show").add_argument("card")
    a = sub.add_parser("add")
    a.add_argument("to")
    a.add_argument("title")
    a.add_argument("text", nargs="?")
    a.add_argument("--key")
    a.add_argument("--after")
    a = sub.add_parser("ask")
    a.add_argument("to")
    a.add_argument("card")
    a.add_argument("text")
    a = sub.add_parser("wait")
    a.add_argument("card")
    a.add_argument("text")
    a.add_argument("--on", default="")
    for name in ("back", "done", "drop"):
        sub.add_parser(name).add_argument("card")
        sub.choices[name].add_argument("text", nargs="?")
    a = sub.add_parser("move")
    a.add_argument("card")
    a.add_argument("stage")
    a = sub.add_parser("note")
    a.add_argument("card")
    a.add_argument("text")
    a = sub.add_parser("link")
    a.add_argument("card")
    a.add_argument("pairs", nargs="+")
    args = p.parse_args(argv)
    d, snap = load()
    job, cards = snap["job"], {f"#{c['id']}": c for c in snap["cards"]}
    cmd = args.cmd or "list"

    if cmd == "list":
        for c in cards.values():
            print(line(c))
        if not cards:
            print("карточек нет")
        return
    ref = getattr(args, "card", None)
    if ref is not None:
        ref = "#" + ref.lstrip("#")
        if ref not in cards:
            fail(f"{ref} не твоя или закрыта — `card list`")
        c = cards[ref]
    if cmd == "show":
        print(line(c))
        if c["body"]:
            print("\n" + c["body"] + "\n")
        for e in c["log"]:
            print(time.strftime("%m-%d %H:%M", time.localtime(e["ts"])),
                  f"{e['who']}: {e['what']}" + (f" — {e['note']}" if e["note"] else ""))
        return

    if cmd == "ask" and args.to == HUMAN:  # спросить человека — это ждать его
        cmd, args.on = "wait", HUMAN
    owner = cmd == "add" or c["owner"] == job
    if cmd == "add" and len(args.title) > 200:
        fail("заголовок — до 200 знаков, подробности — текстом")
    if cmd in ("add", "ask") and args.to not in snap["to"]:
        fail(f"тебе нельзя ставить карточки для {args.to}; можно: {', '.join(snap['to']) or 'никому'}")
    if cmd == "drop" and not owner and not (c["author"] == job and c["stage"] in ("new", "todo")):
        fail(f"{ref}: снять можно свою невзятую карточку или ту, что делаешь сам")
    if cmd not in ("add", "drop", "note", "link") and not owner:
        fail(f"{ref} делает {c['owner']}, не ты")
    if cmd == "back" and c["stage"] != "wait":
        fail(f"{ref} не ждёт")
    if cmd == "move" and (not STAGE_RE.match(args.stage) or args.stage in ("new", "wait", "done", "drop")):
        fail("статус — todo, doing или свой латиницей; закрыть — done/drop, ждать — wait")

    n = int(ref[1:]) if ref else None
    op = {"add": lambda: {"op": "add", "to": args.to, "title": args.title, "text": text(args.text),
                          "key": args.key, "after": args.after},
          "ask": lambda: {"op": "ask", "to": args.to, "card": n, "text": text(args.text)},
          "wait": lambda: {"op": "wait", "card": n, "on": args.on, "note": text(args.text)},
          "move": lambda: {"op": "move", "card": n, "stage": args.stage},
          "note": lambda: {"op": "note", "card": n, "text": text(args.text)},
          "link": lambda: {"op": "link", "card": n,
                           "links": dict(kv.split("=", 1) for kv in args.pairs if "=" in kv)},
          }.get(cmd, lambda: {"op": cmd, "card": n, "note": text(args.text)})()
    if cmd == "link" and len(op["links"]) != len(args.pairs):
        fail("ссылки — ключ=значение")
    out = d / "out"
    name = f"{time.time_ns()}-{os.getpid()}"
    tmp = out / f".{name}.tmp"
    tmp.write_text(json.dumps(op, ensure_ascii=False), encoding="utf-8")
    tmp.rename(out / f"{name}.json")
    print("записано, бот применит после запуска")


if __name__ == "__main__":
    main()
