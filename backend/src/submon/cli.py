import argparse
import logging
import sqlite3
import sys
from getpass import getpass

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from submon.config import load_config
from submon.db.engine import open_database
from submon.db.migrate import backup
from submon.db.models import Account


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="submon")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="run SubMon")
    commands.add_parser("backup", help="copy the database into the backups folder")
    commands.add_parser("reset-password", help="set a new password and sign out everywhere")
    run = {"serve": _serve, "backup": _backup, "reset-password": _reset_password}
    return run[parser.parse_args(argv).command]()


def _serve() -> int:
    # The other commands do not need all this.
    import uvicorn

    from submon.api.app import create_app
    from submon.downloads.permission import LibraryFiles

    config = load_config()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(
        create_app(config, files=LibraryFiles(config.journals)),
        # All addresses, IPv4 and IPv6.
        host="",
        port=config.port,
        ws="none",
        log_config=None,
        access_log=False,
        # Anybody else could choose their address with them, and so avoid the delay at sign-in.
        proxy_headers=bool(config.trusted_proxies),
        forwarded_allow_ips=list(config.trusted_proxies),
        server_header=False,
        # Together with the 20 seconds for the worker this stays under 30.
        timeout_graceful_shutdown=5,
    )
    return 0


def _backup() -> int:
    config = load_config(serving=False)
    try:
        print(backup(config.database, config.backups))
    except (OSError, sqlite3.Error) as error:
        return _failed(str(error))
    # Apart from the path, which a script may read.
    print(
        f"The key for stored credentials is not in it. Keep {config.key_path} too, "
        f"or sign in to the media server again after restoring.",
        file=sys.stderr,
    )
    return 0


def _reset_password() -> int:
    from submon.api.auth import PASSWORD_RULE, has_right_length, hash_password, replace_password

    config = load_config(serving=False)
    no_account = "No password is set yet. Open SubMon in a browser and use the setup page."
    if not config.database.is_file():
        return _failed(no_account)
    try:
        sessions = open_database(config.database)
        with sessions() as db:
            if db.scalar(select(Account.id)) is None:
                return _failed(no_account)
        password = _new_password()
        if password is None:
            return _failed("The two passwords are not the same. Nothing was changed.")
        if not has_right_length(password):
            return _failed(f"{PASSWORD_RULE} Nothing was changed.")
        password_hash = hash_password(password)
        with sessions.begin() as db:
            replace_password(db, password_hash)
    except EOFError, KeyboardInterrupt:
        return _failed("Nothing was changed.")
    except UnicodeError:
        return _failed("The password is not valid text. Nothing was changed.")
    except OSError as error:
        return _failed(str(error))
    except DBAPIError as error:
        return _failed(f"{error.orig}. Nothing was changed.")
    print("The new password is set, and all browsers are signed out.")
    return 0


def _new_password() -> str | None:
    """None when it was not the same twice. A script may give it once."""
    if sys.stdin.isatty():
        first, second = getpass("New password: "), getpass("Again: ")
    else:
        first = sys.stdin.readline().rstrip("\r\n")
        second = sys.stdin.readline().rstrip("\r\n") or first
    return first if first == second else None


def _failed(message: str) -> int:
    print(f"submon: {message}", file=sys.stderr)
    return 1
