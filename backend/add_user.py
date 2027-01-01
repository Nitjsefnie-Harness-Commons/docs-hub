"""Create a user who can sign in: `python -m backend.add_user ID` asks for the password."""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from backend import auth, db
from backend.settings import required


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.add_user", description=__doc__)
    parser.add_argument("user_id", type=int, help="the number the user signs in with, 1 or more")
    user_id = parser.parse_args(argv).user_id
    if user_id < 1:
        parser.error("the user ID must be 1 or more")
    db.load_dotenv(str(Path(__file__).resolve().parent.parent / ".env"))
    password = getpass.getpass("Password: ")
    if not password or getpass.getpass("Again: ") != password:
        print("ERROR: the password is empty or the two differ", file=sys.stderr)
        return 1
    config: dict[str, str] = {}
    auth.set_web_password(config, password)
    try:
        with psycopg.connect(required("DATABASE_URL_AUTH")) as conn:
            added = conn.execute("INSERT INTO users (user_id, config) VALUES (%s, %s) "
                                 "ON CONFLICT (user_id) DO NOTHING",
                                 (user_id, Jsonb(config))).rowcount
    except psycopg.Error as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if not added:
        print(f"ERROR: user {user_id} exists already", file=sys.stderr)
        return 1
    print(f"user {user_id} can sign in")
    return 0


if __name__ == "__main__":
    sys.exit(main())
