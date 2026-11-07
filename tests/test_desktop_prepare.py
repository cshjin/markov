"""The downstream builder must preserve manual work before applying any overlay."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def prepared_source(tmp_path, monkeypatch):
    specification = importlib.util.spec_from_file_location(
        "prepare_opencode", Path(__file__).parents[1] / "scripts/prepare_opencode.py"
    )
    assert specification and specification.loader
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    author = tmp_path / "author"
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    (source / "config.ts").write_text('export const name = "upstream"\n')
    (source / "other.txt").write_text("Unrelated source.\n")
    subprocess.run(["git", "-C", str(source), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=Build fixture",
            "-c",
            "user.email=fixture@example.org",
            "commit",
            "-qm",
            "Pinned fixture",
        ],
        check=True,
    )
    native = author / "desktop/src/native"
    native.mkdir(parents=True)
    (native / "bridge.ts").write_text('import { shared } from "./contract.ts"\nexport { shared }\n')
    (native / "contract.ts").write_text("export const shared = 1\n")
    (author / "desktop/packaging.config.ts").write_text("export default {}\n")
    (author / "desktop/upstream.json").write_text(
        json.dumps(
            {
                "commit": module.git(source, "rev-parse", "HEAD"),
                "sdk_version": "2.2.5",
            }
        )
    )
    (author / "desktop/overlay.json").write_text(
        json.dumps(
            [
                {"path": "config.ts", "replacements": [["upstream", "MarkovStudio"]]},
            ]
        )
    )
    monkeypatch.setattr(module, "ROOT", author)
    return module, source, native


@pytest.mark.parametrize("change", ["owned", "unrelated", "staged", "collision"])
def test_preparation_refuses_to_overwrite_work_before_writing_any_other_file(
    prepared_source, change
):
    module, source, native = prepared_source
    if change != "collision":
        module.prepare(source)
    path = source / "other.txt"
    if change in {"owned", "collision"}:
        path = source / "packages/gui-plugins/src/markovstudio/bridge.ts"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Manually edited downstream work.\n")
    if change == "staged":
        subprocess.run(["git", "-C", str(source), "add", "other.txt"], check=True)
    (native / "contract.ts").write_text("export const shared = 2\n")
    before = {
        p.relative_to(source): p.read_bytes()
        for p in source.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }
    with pytest.raises(RuntimeError, match="Preserving|unrelated tracked changes"):
        module.prepare(source)
    after = {
        p.relative_to(source): p.read_bytes()
        for p in source.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }
    assert after == before


def test_repreparation_is_repeatable_and_updates_only_verified_owned_sources(prepared_source):
    module, source, native = prepared_source
    module.prepare(source)
    module.prepare(source)
    assert (source / "config.ts").read_text() == 'export const name = "MarkovStudio"\n'
    target = source / "packages/gui-plugins/src/markovstudio"
    assert (
        target / "bridge.ts"
    ).read_text() == 'import { shared } from "./contract"\nexport { shared }\n'
    (native / "contract.ts").write_text("export const shared = 2\n")
    (native / "bridge.ts").unlink()
    module.prepare(source)
    assert (target / "contract.ts").read_text() == "export const shared = 2\n"
    assert not (target / "bridge.ts").exists()
    assert (source / "other.txt").read_text() == "Unrelated source.\n"
