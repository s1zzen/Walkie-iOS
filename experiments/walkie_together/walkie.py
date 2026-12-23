"""Public command line interface for the research module."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from together import Together, POOLS
from reporting import export


def main():
    parser = argparse.ArgumentParser(
        description="Walkie Together | Модуль экспериментов"
    )
    parser.add_argument(
        "--db", default="together.sqlite", help="Путь к базе отдельной выборки"
    )
    cmds = parser.add_subparsers(dest="action", required=True)
    apply = cmds.add_parser("apply", help="Принять команду JSON из файла или stdin (-)")
    apply.add_argument("file")
    state = cmds.add_parser("routes", help="Выбор организатора и действующие голоса Г1")
    state.add_argument("assignment_id")
    dump = cmds.add_parser("export", help="Выгрузить снимок в ZIP/CSV")
    dump.add_argument("pool", choices=POOLS)
    dump.add_argument("output")
    dump.add_argument("--cutoff", help="Момент снимка с часовым поясом")
    demo = cmds.add_parser("demo", help="Создать изолированный проверочный прогон")
    demo.add_argument("directory")
    opts = parser.parse_args()
    if opts.action == "demo":
        from scenarios import demo_run

        return demo_run(Path(opts.directory))
    db = Together(opts.db)
    try:
        if opts.action == "apply":
            payload = (
                sys.stdin.read()
                if opts.file == "-"
                else Path(opts.file).read_text(encoding="utf-8")
            )
            result = db.run(json.loads(payload))
        elif opts.action == "routes":
            result = db.route_state(opts.assignment_id)
        else:
            result = export(db, opts.pool, opts.output, opts.cutoff)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        db.db.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
