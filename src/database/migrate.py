"""Forward-only SQL migrations, each applied once inside its own transaction."""
from pathlib import Path

from .models import Db

DIR = Path(__file__).parent / "migrations"


def migrate(dsn: str) -> list[str]:
    applied = []
    with Db(dsn).connect() as c:
        c.execute("create table if not exists schema_migrations (name text primary key, at timestamptz default now())")
        c.execute("alter table schema_migrations enable row level security")
        c.commit()
        done = {r["name"] for r in c.execute("select name from schema_migrations")}
        c.commit()
        for f in sorted(DIR.glob("*.sql")):
            if f.name in done:
                continue
            with c.transaction():
                c.execute(f.read_text())
                c.execute("insert into schema_migrations(name) values (%s)", (f.name,))
            applied.append(f.name)
    return applied
