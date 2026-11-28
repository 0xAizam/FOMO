"""Account administration from the command line (the first admin is created here).

    python scripts/manage.py create-user alice --role admin      # asks for the password (or FOMO_NEW_PASSWORD)
    python scripts/manage.py list-users
    python scripts/manage.py reset-password alice
    python scripts/manage.py disable alice | enable alice

Passwords are never accepted as command-line arguments (they would stay in your shell history).
"""

from __future__ import annotations

import asyncio
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.database.migrate import ensure_schema  # noqa: E402
from app.database.models import User  # noqa: E402
from app.database.session import SessionLocal  # noqa: E402
from app.services import accounts  # noqa: E402


def _password() -> str:
    value = os.environ.get("FOMO_NEW_PASSWORD")
    if value:
        return value
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat: "):
        raise accounts.AccountError("passwords do not match")
    return first


async def run(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    command, rest = argv[0], argv[1:]
    await ensure_schema()
    async with SessionLocal() as session:
        if command == "list-users":
            for user in (await session.scalars(select(User).order_by(User.id))).all():
                print(f"{user.id}\t{user.username}\t{user.role}\t{'disabled' if user.disabled else 'active'}")
            return 0
        if not rest:
            print(__doc__)
            return 2
        name = rest[0]
        try:
            if command == "create-user":
                role = rest[rest.index("--role") + 1] if "--role" in rest else "user"
                user = await accounts.create_user(session, name, _password(), role)
                await accounts.audit(session, "cli", "user_created", target=user.username, detail=f"role={role}")
                print(f"created {user.username} ({user.role})")
                return 0
            user = await accounts.get_by_name(session, name)
            if user is None:
                print("unknown user")
                return 1
            if command == "reset-password":
                await accounts.set_password(session, user, _password())
                await accounts.audit(session, "cli", "user_changed", target=user.username, detail="password_reset")
                print("password changed; all sessions of that user ended")
            elif command in ("disable", "enable"):
                user.disabled = command == "disable"
                await session.commit()
                await accounts.audit(session, "cli", "user_changed", target=user.username, detail=command)
                print(f"{command}d {user.username}")
            else:
                print(__doc__)
                return 2
        except (accounts.AccountError, ValueError, IndexError) as exc:
            print(f"refused: {exc}")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run(sys.argv[1:])))
