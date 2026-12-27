"""Inspect a persisted store without creating a database or running migrations."""

from contextlib import closing, contextmanager
import sqlite3


@contextmanager
def open_existing(path):
    """Yield None for a new installation. Other filesystem and schema errors must surface."""
    try:
        path.stat()
    except FileNotFoundError:
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        yield db
