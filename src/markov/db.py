from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from markov.models import Base

T = TypeVar("T", bound=Base)


class Database:
    def __init__(self, url: str) -> None:
        parsed = make_url(url)
        self.sqlite = parsed.get_backend_name() == "sqlite"
        kwargs: dict = {"pool_pre_ping": True, "hide_parameters": True}
        if self.sqlite:
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
            if parsed.database in (None, "", ":memory:"):
                kwargs["poolclass"] = StaticPool
            else:
                assert parsed.database is not None
                Path(parsed.database).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.engine: Engine = create_engine(url, **kwargs)
        if self.sqlite:
            event.listen(self.engine, "connect", self._configure_sqlite)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _configure_sqlite(connection: object, _: object) -> None:
        cursor = connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        # Rollback journal blocks writers while any reader holds a shared lock.
        # WAL lets readers proceed during a writer's commit and vice versa.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    @contextmanager
    def session(self, *, write: bool = False) -> Iterator[Session]:
        with self.factory() as session:
            try:
                if self.sqlite:
                    session.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))
                elif not write:
                    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                yield session
                if write:
                    session.commit()
            except BaseException:
                session.rollback()
                raise

    def close(self) -> None:
        self.engine.dispose()


def persist(session: Session, obj: T) -> T:
    session.add(obj)
    session.flush()
    return obj
