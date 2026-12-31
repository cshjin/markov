"""Tests for cross-platform x64 zero-ZIP Rune desktop packaging."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import plistlib
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]
IS_LINUX_X64 = sys.platform == "linux" and platform.machine().casefold() in {"x86_64", "amd64"}


def load_module(name: str = "build_rune_desktop", rel_path: str = "scripts/build_rune_desktop.py"):
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.2.0a5", "0.2.0-alpha.5"),
        ("0.3.0b2", "0.3.0-beta.2"),
        ("1.0.0rc1", "1.0.0-rc.1"),
        ("1.2.3", "1.2.3"),
        ("0.2.0-alpha.5", "0.2.0-alpha.5"),
    ],
)
def test_npm_semver_converts_its_argument(raw, expected):
    module = load_module()
    assert module.npm_semver(raw) == expected


@pytest.mark.parametrize(
    ("target_platform", "expected_rel"),
    [
        ("linux-x64", "packages/cli/dist/cli-linux-x64-baseline/bin/opencode"),
        ("windows-x64", "packages/cli/dist/cli-windows-x64-baseline/bin/opencode.exe"),
        ("macos-x64", "packages/cli/dist/cli-darwin-x64-baseline/bin/opencode"),
    ],
)
def test_cli_dist_binary_matches_upstream_cli_target_prefix(
    tmp_path, target_platform, expected_rel
):
    module = load_module()
    assert module.cli_dist_binary(tmp_path, target_platform) == tmp_path / expected_rel


def test_build_patched_cli_invokes_bun_and_resolves_cli_prefixed_binary(tmp_path, monkeypatch):
    module = load_module()
    source = tmp_path / "opencode"
    (source / "packages/cli").mkdir(parents=True)
    calls: list[tuple[list[str], Path, dict | None]] = []

    def fake_run(cmd, directory, env=None):
        calls.append((list(cmd), directory, env))
        if "script/build.ts" in cmd:
            out_bin = module.cli_dist_binary(source, "linux-x64")
            out_bin.parent.mkdir(parents=True, exist_ok=True)
            out_bin.write_bytes(b"cli")

    monkeypatch.setattr(
        module.shutil, "which", lambda name: "/usr/bin/bun" if name == "bun" else None
    )
    monkeypatch.setattr(module.subprocess, "check_output", lambda *a, **kw: "1.4.4\n")
    monkeypatch.setattr(module, "run", fake_run)

    built = module.build_patched_cli(
        source,
        {"bun_version": "1.4.4", "sdk_version": "2.6.7"},
        "linux-x64",
    )
    assert built == source / "packages/cli/dist/cli-linux-x64-baseline/bin/opencode"
    assert built.is_file()
    assert calls[0][0] == ["/usr/bin/bun", "install", "--frozen-lockfile"]
    assert calls[1][0] == ["/usr/bin/bun", "run", "script/build.ts", "--skip-web-ui"]
    assert calls[1][2]["OPENCODE_TARGET"] == "linux-x64-baseline"
    assert calls[1][2]["OPENCODE_VERSION"] == "2.6.7"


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


def test_brand_macos_info_plist_stamps_markov_version_copyright_and_tcc_strings(tmp_path):
    module = load_module()
    app_plist = tmp_path / "Info.plist"
    raw = {
        "CFBundleName": "MarkovStudio",
        "CFBundleShortVersionString": "2.6.7",
        "CFBundleVersion": "20607",
        "NSHumanReadableCopyright": "Copyright © 2026 OpenCode",
        "NSCameraUsageDescription": "OpenCode Dev lets websites use your camera.",
        "NSMicrophoneUsageDescription": "OpenCode (Rune) Beta uses the microphone.",
        "NSDesktopFolderUsageDescription": "OpenCode uses files on your Desktop.",
    }
    with app_plist.open("wb") as fh:
        plistlib.dump(raw, fh, fmt=plistlib.FMT_XML)

    module._brand_macos_info_plist(app_plist, "0.2.0a5")
    with app_plist.open("rb") as fh:
        branded = plistlib.load(fh)
    assert branded["CFBundleShortVersionString"] == module.npm_semver("0.2.0a5")
    assert branded["CFBundleVersion"] == "200"
    assert "MarkovStudio" in branded["NSHumanReadableCopyright"]
    for key in (
        "NSCameraUsageDescription",
        "NSMicrophoneUsageDescription",
        "NSDesktopFolderUsageDescription",
    ):
        assert "OpenCode" not in branded[key]
        assert branded[key].startswith("MarkovStudio ")

    engine_plist = tmp_path / "EngineInfo.plist"
    with engine_plist.open("wb") as fh:
        plistlib.dump(
            {
                "CFBundleShortVersionString": "158.0.7.78",
                "NSCameraUsageDescription": "OpenCode lets websites use your camera.",
            },
            fh,
            fmt=plistlib.FMT_XML,
        )
    module._brand_macos_info_plist(engine_plist, "0.2.0a5", stamp_version=False)
    with engine_plist.open("rb") as fh:
        engine_branded = plistlib.load(fh)
    assert engine_branded["CFBundleShortVersionString"] == "158.0.7.78"
    assert engine_branded["NSCameraUsageDescription"].startswith("MarkovStudio ")


def test_package_macos_rejects_dev_profile(tmp_path):
    module = load_module()
    with pytest.raises(RuntimeError, match="not dev"):
        module.package_macos(
            desktop=tmp_path,
            work=tmp_path,
            output=tmp_path,
            target_dir=tmp_path,
            pin={"sdk_version": "2.6.7"},
            markov_ver="0.2.0a5",
            channel="local",
            profile="dev",
            targets=["tar.zst"],
            cli_binary=tmp_path / "cli",
            sidecar_root=tmp_path / "sidecar",
            engine_bundle=tmp_path / "engine",
            verify=False,
        )


def test_build_desktop_rejects_zip_and_delegates_all_flags_to_rune_packager(tmp_path, monkeypatch):
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_desktop.py"), "--target", "zip"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "Monolithic ZIP packaging is disabled" in res.stderr

    build_desktop = load_module("build_desktop", "scripts/build_desktop.py")
    captured: dict = {}

    def fake_build(source, output, **kwargs):
        captured["source"] = source
        captured["output"] = output
        captured.update(kwargs)
        return []

    monkeypatch.setattr(build_desktop.build_rune_desktop, "build", fake_build)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_desktop.py",
            "--source",
            str(tmp_path / "src"),
            "--output",
            str(tmp_path / "out"),
            "--pin",
            "desktop/upstream.json",
            "--target",
            "tar.zst",
            "--target",
            "AppImage",
            "--profile",
            "release",
            "--channel",
            "stable",
            "--browser-engine-dir",
            str(tmp_path / "cef"),
            "--cli-bin",
            str(tmp_path / "cli"),
            "--skip-smoke",
        ],
    )
    build_desktop.main()
    assert captured == {
        "source": (tmp_path / "src").resolve(),
        "output": (tmp_path / "out").resolve(),
        "pin_path": Path("desktop/upstream.json"),
        "targets": ["tar.zst", "AppImage"],
        "profile": "release",
        "channel": "stable",
        "browser_engine_dir": tmp_path / "cef",
        "cli_bin": tmp_path / "cli",
        "verify": False,
    }


@pytest.mark.skipif(not IS_LINUX_X64, reason="POSIX executable smoke test runs on Linux x64")
def test_verify_packaged_smoke_checks_version_cli_revocation_and_ignores_http_proxy(
    tmp_path, monkeypatch
):
    module = load_module()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    desktop_bin = tmp_path / "markovstudio"
    desktop_bin.write_text(
        '#!/bin/sh\necho "opencode-rune 0.2.0-alpha.5 (local)"\n', encoding="utf-8"
    )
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
        studio_semver="0.2.0-alpha.5",
        upstream_version="2.6.7",
        channel="local",
    )


@pytest.mark.skipif(
    not IS_LINUX_X64 or shutil.which("zstd") is None,
    reason="requires Linux x64 with zstd CLI",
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

    assert "plan" in parsed["jobs"]
    plan_run = parsed["jobs"]["plan"]["steps"][0]["run"]
    assert '"platform": "linux-x64"' in plan_run
    assert '"runner": "ubuntu-22.04"' in plan_run
    assert '"platform": "windows-x64"' in plan_run
    assert '"platform": "macos-x64"' in plan_run
    assert "--target zip" not in plan_run
    assert "arm64" not in plan_run
    assert "--target setup.exe" in plan_run
    assert "--target AppImage" in plan_run
    assert "--target dmg" in plan_run
    assert (
        parsed["jobs"]["package"]["strategy"]["matrix"]
        == "${{ fromJSON(needs.plan.outputs.matrix) }}"
    )

    for wf in (ROOT / ".github/workflows").glob("*.yml"):
        wf_parsed = yaml.safe_load(wf.read_text(encoding="utf-8"))
        for job_name, job in (wf_parsed.get("jobs") or {}).items():
            job_if = str(job.get("if") or "")
            assert "matrix." not in job_if, (
                f"{wf.name} job {job_name!r} uses matrix.* in job-level if: (invalid in GitHub Actions)"
            )

    assert "~/.cargo/bin" not in raw
    assert "scripts/versions.py --tag" in raw
    assert "-NoLaunch" not in raw
    assert "--method appimage" in raw
    assert "desktop/upstream.json" in raw
    assert "upstream.rune.json" not in raw
    assert "overlay.rune.json" not in raw
    assert "upstream-rune" not in raw
    assert "npm --prefix desktop run typecheck" in raw
    assert "npm --prefix desktop test" in raw

    ci_raw = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "npm --prefix desktop run typecheck" in ci_raw
    assert "npm --prefix desktop test" in ci_raw

    for job_name, job in parsed["jobs"].items():
        for step in job["steps"]:
            uses = step.get("uses")
            if uses:
                _, ref = uses.split("@", 1)
                assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref), (
                    f"Workflow action in {job_name} must be SHA-pinned: {uses}"
                )
    assert "publish-release" in parsed["jobs"]
    assert parsed["jobs"]["publish-release"]["permissions"]["contents"] == "write"
    assert os.access(ROOT / "scripts/install.sh", os.X_OK)
