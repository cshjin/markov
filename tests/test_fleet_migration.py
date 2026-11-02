import pytest
from alembic import command
from sqlalchemy import MetaData, inspect, select, text
from sqlalchemy.exc import IntegrityError
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

from markov.db import Database
from markov.migration import migration_config, upgrade_database


def test_populated_sqlite_upgrade_preserves_tasks_artifacts_and_foreign_keys(
    client,
    team,
    database,
    tmp_path,
):
    # Build real history through the API, then load its original columns into a
    # separate revision-0001 database. No deployment database is modified.
    create_request(client, team).raise_for_status()
    runner = enroll(client, team)
    work = claim(client, runner)
    completed = client.post(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert completed.status_code == 200
    old = Database(f"sqlite:///{tmp_path / 'old.sqlite3'}")
    try:
        config = migration_config()
        with old.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0001")
        metadata = MetaData()
        metadata.reflect(old.engine)
        original = {}
        with database.engine.connect() as source, old.engine.begin() as destination:
            for table in metadata.sorted_tables:
                if table.name == "alembic_version":
                    continue
                rows = [dict(row) for row in source.execute(select(table)).mappings()]
                original[table.name] = rows
                if rows:
                    destination.execute(table.insert(), rows)
        upgrade_database(old.engine)
        upgrade_database(old.engine)  # Restart after a successful upgrade is harmless.
        with old.engine.connect() as connection:
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
            assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
            for table in metadata.sorted_tables:
                if table.name != "alembic_version":
                    rows = [dict(row) for row in connection.execute(select(table)).mappings()]
                    assert sorted(rows, key=lambda row: row["id"]) == sorted(
                        original[table.name], key=lambda row: row["id"]
                    )
        inspector = inspect(old.engine)
        for table in ["tasks", "work_requests"]:
            assert any(
                fk["constrained_columns"] == ["fleet_id"] and fk["referred_table"] == "fleets"
                for fk in inspector.get_foreign_keys(table)
            )
            with pytest.raises(IntegrityError), old.engine.begin() as connection:
                connection.execute(text(f"UPDATE {table} SET fleet_id='nonexistent'"))
        assert any(
            index["name"] == "ix_fleet_members_single_agent" and index["unique"]
            for index in inspector.get_indexes("fleet_members")
        )
        # Downgrading the feature also avoids dropping referenced history tables.
        with old.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0001")
        with old.engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
            assert connection.scalar(text("SELECT count(*) FROM tasks")) == 1
            assert connection.scalar(text("SELECT count(*) FROM artifact_versions")) == 2
    finally:
        old.close()
