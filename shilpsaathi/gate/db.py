"""Opens the SQLite database that holds the gate."""

from pathlib import Path

from sqlalchemy import Engine, create_engine, event

SCHEMA = Path(__file__).with_name("schema.sql")


def open_database(path: Path | None = None) -> Engine:
    """Open (and create if needed) the database. With no path it lives in memory."""
    if path is not None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}" if path is not None else "sqlite://")

    @event.listens_for(engine, "connect")
    def on_connect(dbapi_connection, record):
        dbapi_connection.isolation_level = None  # BEGIN is issued below instead
        for pragma in ("foreign_keys=ON", "journal_mode=WAL", "busy_timeout=5000"):
            dbapi_connection.execute(f"PRAGMA {pragma}")

    @event.listens_for(engine, "begin")
    def on_begin(connection):
        # Take the write lock first, so a check and the write that follows cannot be
        # separated by another process.
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    raw = engine.raw_connection()
    try:
        raw.driver_connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    finally:
        raw.close()
    return engine
