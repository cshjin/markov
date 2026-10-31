import asyncio
import os
import sys

import pytest

from markov.capture import CaptureError, capture_snapshot
from markov.client import ClientError
from markov.runner import execute_recipe
from markov.security import canonical_hash, sha256


def test_capture_is_explicit_and_preserves_uncommitted_final_contents(tmp_path, config):
    (tmp_path / "selected.py").write_text("print('current, uncommitted contents')\n")
    (tmp_path / "private.txt").write_text("private session, never selected")
    (tmp_path / ".env").write_text("SECRET=not-shared")
    snapshot = capture_snapshot(
        tmp_path,
        ["selected.py"],
        title="Selected experiment",
        summary="A partial snapshot",
        settings=config,
    )
    assert [file.path for file in snapshot.files] == ["selected.py"]
    assert snapshot.files[0].content == (tmp_path / "selected.py").read_bytes().decode("utf-8")
    assert "private session" not in snapshot.model_dump_json()
    assert snapshot.coverage == "selected_files"


@pytest.mark.skipif(
    os.name == "nt", reason="Symlink creation may require Windows developer privileges"
)
def test_symlink_escape_is_rejected(tmp_path, config):
    outside = tmp_path.parent / "outside-private.txt"
    outside.write_text("not shared")
    (tmp_path / "link.txt").symlink_to(outside)
    with pytest.raises(CaptureError, match="Links"):
        capture_snapshot(
            tmp_path,
            ["link.txt"],
            title="Do not follow",
            summary="Bounded capture",
            settings=config,
        )


def test_mid_capture_modification_is_detected(tmp_path, config, monkeypatch):
    import markov.capture as module

    path = tmp_path / "file.txt"
    path.write_text("before")
    original = module.read_consistent
    counter = 0

    def racing_read(file, limit):
        nonlocal counter
        result = original(file, limit)
        counter += 1
        if counter == 1:
            file.write_text("after")
        return result

    monkeypatch.setattr(module, "read_consistent", racing_read)
    with pytest.raises(CaptureError, match="capture window"):
        capture_snapshot(
            tmp_path, ["file.txt"], title="Race", summary="Must reject mixed state", settings=config
        )


def test_recipe_executes_only_registered_argv_without_platform_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKOV_TOKEN", "must-not-reach-command")
    recipe = {
        "id": "check",
        "name": "Environment check",
        "workspace": str(tmp_path),
        "argv": [
            sys.executable,
            "-c",
            "import os; assert 'MARKOV_TOKEN' not in os.environ; print('recipe actually ran')",
        ],
        "description": "A real bounded test",
        "timeout_seconds": 10,
    }
    package = {
        "manifest": {
            "inputs": [],
            "operation": {"recipe": {**recipe, "sha256": canonical_hash(recipe)}},
        }
    }
    result = asyncio.run(execute_recipe(package, [recipe]))
    assert result.evidence["exit_code"] == 0
    assert result.evidence["stdout"].splitlines() == ["recipe actually ran"]
    assert result.evidence["argv"] == recipe["argv"]
    assert "independently" in result.unknowns[0]
    changed = {**recipe, "argv": [sys.executable, "-c", "raise RuntimeError('must never run')"]}
    with pytest.raises(ClientError, match="differs"):
        asyncio.run(execute_recipe(package, [changed]))


def test_recipe_refuses_changed_local_input_before_execution(tmp_path):
    path = tmp_path / "source.py"
    path.write_text("changed")
    recipe = {
        "id": "check",
        "name": "No stale execution",
        "workspace": str(tmp_path),
        "argv": [sys.executable, "-c", "raise RuntimeError('must never run')"],
        "description": "Check fixed inputs",
        "timeout_seconds": 10,
    }
    package = {
        "manifest": {
            "inputs": [{"path": "source.py", "sha256": sha256("original"), "size": 8}],
            "operation": {"recipe": {**recipe, "sha256": canonical_hash(recipe)}},
        }
    }
    with pytest.raises(ClientError, match="Local input changed"):
        asyncio.run(execute_recipe(package, [recipe]))
