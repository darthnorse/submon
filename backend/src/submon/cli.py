import argparse
import sqlite3
import sys

from submon.config import load_config
from submon.db.migrate import backup


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="submon")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backup", help="copy the database into the backups folder")
    parser.parse_args(argv)
    config = load_config(read_port=False)
    try:
        print(backup(config.database, config.backups))
    except (OSError, sqlite3.Error) as error:
        print(f"submon: {error}", file=sys.stderr)
        return 1
    return 0
