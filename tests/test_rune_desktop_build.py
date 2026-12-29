"""Tests for cross-platform x64 zero-ZIP Rune desktop packaging."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]


def load_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    spec = importlib.util.spec_from_file_location(
        "build_rune_desktop", ROOT / "scripts/build_rune_desktop.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("linux", "x86_64", "linux-x64"),
        ("win32", "AMD64", "windows-x64"),
        ("darwin", "x86_64", "macos-x64"),
        ("linux", "aarch64", None),
        ("darwin", "arm64", None),
        ("win32", "ARM64", None),
        ("freebsd14", "x86_64", None),
    ],
)
def test_rune_host_target_supports_all_three_x64_platforms_only(
    monkeypatch, system, machine, expected
):
    module = load_module()
    monkeypatch.setattr(module.sys, "platform", system)
    monkeypatch.setattr(module.platform, "machine", lambda: machine)
    if expected:
        assert module.rune_host_target() == expected
    else:
        with pytest.raises(RuntimeError):
            module.rune_host_target()


def test_resolve_targets_rejects_zip_and_validates_per_platform():
    module = load_module()
    assert module.resolve_targets("windows-x64", None) == ["setup.exe", "tar.zst"]
    assert module.resolve_targets("linux-x64", None) == ["tar.zst", "AppImage"]
    assert module.resolve_targets("linux-x64", ["tar.zst", "AppImage", "deb"]) == [
        "tar.zst",
        "AppImage",
        "deb",
    ]
    assert module.resolve_targets("macos-x64", None) == ["dmg", "tar.zst"]

    for platform_name in ("windows-x64", "linux-x64", "macos-x64"):
        with pytest.raises(RuntimeError, match="Monolithic ZIP packaging is disabled"):
            module.resolve_targets(platform_name, ["zip"])
    with pytest.raises(RuntimeError, match="supports these targets"):
        module.resolve_targets("windows-x64", ["dmg"])


@pytest.mark.parametrize("target_platform", ["windows-x64", "linux-x64", "macos-x64"])
def test_verify_browser_engine_bundle_enforces_completeness_and_rejects_symlinks(
    tmp_path, target_platform
):
    module = load_module()
    bundle = tmp_path / "OpenCode Browser Engine"
    bundle.mkdir()
    required = module.browser_engine_required_files(target_platform)
    with pytest.raises(RuntimeError, match="Incomplete"):
        module.verify_browser_engine_bundle(bundle, target_platform)

    for rel in required:
        path = bundle / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"binary")
    entry = module.verify_browser_engine_bundle(bundle, target_platform)
    assert entry == bundle / required[0]

    link = tmp_path / "symlinked-engine"
    link.symlink_to(bundle)
    with pytest.raises(RuntimeError, match="symlink"):
        module.verify_browser_engine_bundle(link, target_platform)


def test_allowlisted_personal_env_drops_user_and_markov_secrets():
    module = load_module()
    filtered = module.allowlisted_personal_env(
        {
            "PATH": "/usr/bin",
            "USERPROFILE": r"C:\Users\alice",
            "USERNAME": "alice",
            "USER": "alice",
            "LOGNAME": "alice",
            "MARKOV_MODEL_API_KEY": "secret",
            "OPENCODE_CONFIG": "/tmp/evil",
            "TEMP": "/tmp",
        }
    )
    assert filtered == {"PATH": "/usr/bin", "USERPROFILE": r"C:\Users\alice", "TEMP": "/tmp"}


def test_write_sha256_uses_lf_and_matches_digest(tmp_path):
    module = load_module()
    artifact = tmp_path / "MarkovStudio-0.2.0-linux-x64.tar.zst"
    artifact.write_bytes(b"deterministic-payload")
    digest = module.write_sha256(artifact)
    sidecar = (tmp_path / f"{artifact.name}.sha256").read_bytes()
    assert b"\r" not in sidecar
    assert sidecar.decode("utf-8") == f"{digest}  {artifact.name}\n"


@pytest.mark.skipif(sys.platform != "linux", reason="POSIX executable smoke test runs on Linux")
def test_verify_packaged_smoke_checks_version_cli_and_real_markov_core_under_allowlisted_env(
    tmp_path,
):
    module = load_module()
    desktop_bin = tmp_path / "markovstudio"
    desktop_bin.write_text('#!/bin/sh\necho "opencode-rune 2.6.7 (local)"\n', encoding="utf-8")
    desktop_bin.chmod(0o755)

    cli_bin = tmp_path / "opencode-cli"
    cli_bin.write_text(
        '#!/bin/sh\n[ -n "$MARKOV_ENGINE_ROOT" ] || exit 2\necho "2.6.7"\n', encoding="utf-8"
    )
    cli_bin.chmod(0o755)

    core_wrapper = tmp_path / "markov-core"
    core_wrapper.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -m markov.desktop_service --data-dir "$3"\n',
        encoding="utf-8",
    )
    core_wrapper.chmod(0o755)

    engine_dir = tmp_path / "OpenCode Browser Engine"
    engine_dir.mkdir()
    for rel in module.browser_engine_required_files("linux-x64"):
        p = engine_dir / rel
        p.write_bytes(b"elf")
        p.chmod(p.stat().st_mode | stat.S_IXUSR)

    module.verify_packaged_smoke(
        desktop_bin=desktop_bin,
        cli_bin=cli_bin,
        markov_core_bin=core_wrapper,
        browser_engine_bundle=engine_dir,
        target_platform="linux-x64",
        upstream_version="2.6.7",
        channel="local",
    )


@pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("zstd") is None,
    reason="requires Linux with zstd CLI",
)
def test_create_tar_zst_round_trips_stage_tree(tmp_path):
    module = load_module()
    stage = tmp_path / "usr"
    (stage / "bin").mkdir(parents=True)
    (stage / "share/markovstudio").mkdir(parents=True)
    (stage / "bin/markovstudio").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (stage / "bin/markovstudio").chmod(0o755)
    (stage / "share/markovstudio/build.json").write_text(json.dumps({"ok": True}), encoding="utf-8")

    archive = tmp_path / "out.tar.zst"
    module.create_tar_zst(stage, ["bin", "share"], archive, level=3)
    assert archive.is_file() and archive.stat().st_size > 0

    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    subprocess.run(
        ["sh", "-c", f'zstd -dc "{archive}" | tar -xf - -C "{unpacked}"'],
        check=True,
    )
    assert (unpacked / "bin/markovstudio").is_file()
    assert json.loads((unpacked / "share/markovstudio/build.json").read_text()) == {"ok": True}


def test_desktop_rune_workflow_is_valid_zero_zip_three_platform_x64_and_sha_pinned():
    workflow_path = ROOT / ".github/workflows/desktop-rune.yml"
    raw = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    triggers = parsed.get("on") or parsed.get(True)
    assert "workflow_dispatch" in triggers
    assert "pull_request" not in triggers
    assert triggers["push"]["tags"] == ["v*"]

    matrix = parsed["jobs"]["package"]["strategy"]["matrix"]["include"]
    platforms = {item["platform"]: item for item in matrix}
    assert set(platforms) == {"linux-x64", "windows-x64", "macos-x64"}
    for item in matrix:
        assert "--target zip" not in item["targets"]
        assert "arm64" not in item["platform"]
    assert "--target setup.exe" in platforms["windows-x64"]["targets"]
    assert "--target AppImage" in platforms["linux-x64"]["targets"]
    assert "--target dmg" in platforms["macos-x64"]["targets"]

    for step in parsed["jobs"]["package"]["steps"]:
        uses = step.get("uses")
        if uses:
            _, ref = uses.split("@", 1)
            assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref), (
                f"Workflow action must be SHA-pinned: {uses}"
            )
    assert os.access(ROOT / "scripts/install.sh", os.X_OK)
