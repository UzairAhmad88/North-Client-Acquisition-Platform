"""Give one existing account an explicit membership in the platform tenant.

Data routes require that membership; accounts created before this rule (the bootstrap owner in
particular) may not have one. Dry run unless ``--apply`` is given. Uses ``DATABASE_URL``, which must be PostgreSQL.

    python scripts/grant_platform_membership.py --email owner@example.com --role OWNER [--apply]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def grant(engine, *, email: str, role: str, apply: bool) -> str:
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from app.models.user import User
    from app.security.containment import grant_platform_membership

    with Session(engine) as session:
        user = session.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))
        if not user or not user.is_active:
            raise ValueError("No active account has that email.")
        added = grant_platform_membership(session, user, role)
        if not apply:
            session.rollback()
            return "Dry run: nothing was written." if added else "Already a member."
        session.commit()
        return "Membership added." if added else "Already a member."


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", required=True)
    parser.add_argument("--role", required=True, choices=["OWNER", "ADMIN", "MEMBER", "FINANCE"])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    from bootstrap_admin import BootstrapError, _default_engine

    try:
        # Same guard as the bootstrap script: never fall back to a local SQLite file.
        print(grant(_default_engine(), email=args.email, role=args.role, apply=args.apply))
    except (BootstrapError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
