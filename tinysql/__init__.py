"""tinysql: a small relational database engine written from scratch."""
from .engine import Database, Result
from .lexer import SQLError

__all__ = ["Database", "Result", "SQLError", "connect"]
__version__ = "0.1.0"


def connect(path: str | None = None) -> Database:
    """Open a database. With no path it lives only in memory."""
    return Database(path)
