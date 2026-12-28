import hashlib
import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def builder():
    script = Path(__file__).parents[1] / "scripts/build_rune_desktop.py"
    specification = importlib.util.spec_from_file_location("build_rune_desktop", script)
    assert specification and specification.loader
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    sys.path.insert(0, str(script.parent))
    try:
        specification.loader.exec_module(module)
    finally:
        sys.path.remove(str(script.parent))
    return module


def test_windows_build_refuses_to_make_a_host_mismatched_package(builder, tmp_path, monkeypatch):
    monkeypatch.setattr(builder.sys, "platform", "linux")
    monkeypatch.setattr(builder.platform, "machine", lambda: "x86_64")

    with pytest.raises(RuntimeError, match="must be built on a Windows x64 runner"):
        builder.build(tmp_path / "source", tmp_path / "output")

    assert not (tmp_path / "output").exists()


def test_archive_contains_only_relative_files_and_has_a_stable_digest(builder, tmp_path):
    source = tmp_path / "stage"
    source.mkdir()
    (source / "MarkovStudio.exe").write_bytes(b"stub executable")
    nested = source / "markov"
    nested.mkdir()
    (nested / "markov-core.exe").write_bytes(b"stub sidecar")
    archive = tmp_path / "release" / "test.zip"

    builder.archive_directory(source, archive)

    with zipfile.ZipFile(archive) as result:
        assert result.namelist() == ["MarkovStudio.exe", "markov/markov-core.exe"]
        assert result.read("MarkovStudio.exe") == b"stub executable"
        assert result.read("markov/markov-core.exe") == b"stub sidecar"
    assert builder.sha256(archive) == hashlib.sha256(archive.read_bytes()).hexdigest()
