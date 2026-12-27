from typing import Any

from alembic import context
from sqlalchemy import engine_from_config, event, pool
from sqlalchemy.engine import Connection

from markov.models import Base

config = context.config
target_metadata = Base.metadata


# SQLite cannot drop a table referenced by foreign keys while enforcement is on,
# and batch migrations recreate tables, so enforcement is relaxed for this
# connection only and restored afterwards OUTSIDE any SQLite transaction (SQLite
# silently ignores PRAGMA foreign_keys changes inside a transaction). Integrity
# is asserted afterwards with PRAGMA foreign_key_check by the upgrade caller and
# the migration tests.


def _exec_sqlite_fk(dbapi_conn: Any, enabled: bool) -> None:
    if dbapi_conn is None or getattr(dbapi_conn, "in_transaction", False):
        return
    cursor = dbapi_conn.cursor()
    try:
        cursor.execute(f"PRAGMA foreign_keys={'ON' if enabled else 'OFF'}")
    finally:
        cursor.close()


def _on_sqlite_checkin(dbapi_conn: Any, connection_record: Any) -> None:
    if connection_record is not None and connection_record.info.pop("markov_restore_fk", False):
        _exec_sqlite_fk(dbapi_conn, True)


def migrate(connection: Connection) -> None:
    is_sqlite = connection.dialect.name == "sqlite"
    outer_tx = connection.in_transaction()
    if is_sqlite:
        dbapi_conn = connection.connection.dbapi_connection
        if dbapi_conn is not None and not getattr(dbapi_conn, "in_transaction", False):
            _exec_sqlite_fk(dbapi_conn, False)
        else:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        render_as_batch=is_sqlite,
        transactional_ddl=True,
    )
    try:
        with context.begin_transaction():
            if is_sqlite:
                dbapi_conn = connection.connection.dbapi_connection
                if dbapi_conn is not None and not getattr(dbapi_conn, "in_transaction", False):
                    connection.exec_driver_sql("BEGIN")
            context.run_migrations()
            if is_sqlite:
                violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError(f"Migration left foreign key violations: {violations[:5]}")
        if not outer_tx and connection.in_transaction():
            connection.commit()
    except BaseException:
        if not outer_tx and connection.in_transaction():
            connection.rollback()
        raise
    finally:
        if is_sqlite:
            if outer_tx:
                # Caller owns the outer transaction; restore PRAGMA foreign_keys=ON as soon
                # as that transaction finishes and the DBAPI connection returns to the pool.
                record = getattr(connection.connection, "_connection_record", None)
                if record is not None:
                    record.info["markov_restore_fk"] = True
                if not event.contains(connection.engine, "checkin", _on_sqlite_checkin):
                    event.listen(connection.engine, "checkin", _on_sqlite_checkin)
            else:
                _exec_sqlite_fk(connection.connection.dbapi_connection, True)


if context.is_offline_mode():
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
elif config.attributes.get("connection") is not None:
    migrate(config.attributes["connection"])
else:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        migrate(connection)
