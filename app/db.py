"""SQLite now, Postgres-ready later. Mirrors the WAL/pragma setup in mrai."""
import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DB_PATH

# Set REUP_DATABASE_URL to a Postgres DSN at scale; SQLite otherwise.
DATABASE_URL = os.getenv("REUP_DATABASE_URL", f"sqlite:///{DB_PATH}")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30}
    if DATABASE_URL.startswith("sqlite")
    else {},
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _configure_sqlite(connection, _):
    if not DATABASE_URL.startswith("sqlite"):
        return
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


class Base(DeclarativeBase):
    pass


Session = sessionmaker(engine, expire_on_commit=False)


# Columns added after the first release. `create_all()` only creates missing
# *tables*, so existing SQLite databases need these added by hand (idempotent).
_ADDED_COLUMNS = {
    "video": {
        "publish_scheduled_at": "DATETIME",
    },
}


def _migrate_sqlite() -> None:
    if not DATABASE_URL.startswith("sqlite"):
        return
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if not inspector.has_table(table):
                continue
            existing = {col["name"] for col in inspector.get_columns(table)}
            for name, ddl_type in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))


def init_db():
    from . import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(engine)
    _migrate_sqlite()
