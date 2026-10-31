import pytest
from sqlalchemy import update
from test_collaboration import create_request
from test_execution import claim, enroll

from markov.errors import Problem
from markov.models import Runner
from markov.tasks import check_lease


def test_cached_runner_cannot_keep_pre_revocation_authority(client, team, database):
    create_request(client, team)
    enrolled = enroll(client, team)
    work = claim(client, enrolled)
    with database.session(write=True) as db:
        cached = db.get(Runner, enrolled["runner"]["id"])
        assert cached.status == "active"
        db.execute(
            update(Runner).where(Runner.id == cached.id).values(status="revoked"),
            execution_options={"synchronize_session": False},
        )
        assert cached.status == "active"
        with pytest.raises(Problem) as denied:
            check_lease(
                db, cached, work["task"]["id"], work["attempt"]["id"], work["attempt"]["epoch"]
            )
        assert denied.value.code == "RUNNER_REVOKED"
