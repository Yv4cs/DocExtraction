"""Admin command line, for the person who installs the system at a client.

    docextract-admin create-user boss@client.com --role admin     # asks for the password
    docextract-admin list-users
    docextract-admin reset-password boss@client.com
    docextract-admin unlock boss@client.com

In Docker:  docker compose exec api docextract-admin create-user boss@client.com --role admin

There is no sign-up page on purpose: in an internal system an admin decides who gets in.
"""

import argparse
import getpass
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from fastapi import HTTPException

from . import auth
from .store import Store


def _password() -> str:
    first = getpass.getpass(f"Password (at least {auth.MIN_PASSWORD_LENGTH} characters): ")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    return first


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="docextract-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("email")
    c.add_argument("--role", choices=auth.ROLES, default="reviewer")
    c.add_argument("--name")
    sub.add_parser("list-users")
    for name in ("reset-password", "unlock", "disable", "enable"):
        sub.add_parser(name).add_argument("email")
    args = parser.parse_args()

    store = Store(Path(os.getenv("DOCEXTRACT_DATA_DIR", "data/app")) / "documents.db")
    try:
        if args.cmd == "create-user":
            if store.get_user(email=args.email):
                sys.exit("A user with this email already exists.")
            store.create_user(args.email, auth.hash_password(_password()), args.role, args.name)
            store.audit("cli", "user_created", args.email, args.role)
            print(f"Created {args.role} {args.email}")
        elif args.cmd == "list-users":
            for u in store.list_users():
                print(f"{u['email']:<35} {u['role']:<9} {'active' if u['active'] else 'disabled'}")
        else:
            user = store.get_user(email=args.email) or sys.exit("No such user.")
            fields = {
                "reset-password": lambda: {"password_hash": auth.hash_password(_password()),
                                           "failed_logins": 0, "locked_until": None},
                "unlock": lambda: {"failed_logins": 0, "locked_until": None},
                "disable": lambda: {"active": 0},
                "enable": lambda: {"active": 1},
            }[args.cmd]()
            store.update_user(user["id"], **fields)
            store.audit("cli", args.cmd, args.email)
            print(f"{args.cmd}: {args.email}")
    except HTTPException as e:  # password policy
        sys.exit(e.detail)


if __name__ == "__main__":
    main()
