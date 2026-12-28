"""Build an unsigned, offline-capable Rune Windows x64 test package."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

from prepare_opencode import ROOT, load_pin, prepare


def run(command: list[str], directory: Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(
        command,
        cwd=directory,
        env=env,
        check=True,
        shell=sys.platform == "win32" and command[0].casefold() == "npm",
    )


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def add_data(source: Path, destination: str) -> str:
    """Use PyInstaller's platform-specific source/destination separator."""
    separator = ";" if os.name == "nt" else ":"
    return f"{source}{separator}{destination}"


def archive_directory(source: Path, archive: Path) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(
        (path for path in source.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(source).as_posix().encode("utf-8"),
    )
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for path in files:
            output.write(path, path.relative_to(source).as_posix())


def build(source: Path, output: Path) -> Path:
    if sys.platform != "win32" or platform.machine().casefold() not in {"amd64", "x86_64"}:
        raise RuntimeError("Rune Windows packages must be built on a Windows x64 runner.")
    if output.exists() and any(output.iterdir()):
        raise RuntimeError(f"Refusing to overwrite an existing output directory: {output}")

    pin_path = Path("desktop/upstream.rune.json")
    pin = load_pin(pin_path)
    if pin.get("desktop_runtime") != "rune":
        raise RuntimeError("The Rune Windows package requires desktop/upstream.rune.json.")
    version = pin["sdk_version"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    studio_version = project["project"]["version"]
    output.mkdir(parents=True, exist_ok=True)
    work = output / "build-work"
    work.mkdir()

    prepared = prepare(source, pin_path=pin_path)
    if prepared["version"] != version:
        raise RuntimeError("Prepared upstream version does not match the Rune pin.")

    web = ROOT / "web"
    desktop = source / "packages/desktop"
    cli = source / "packages/cli"
    target_dir = Path(os.environ.get("CARGO_TARGET_DIR") or source / "packages/desktop/target")
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    bun = shutil.which("bun")
    if not powershell:
        raise RuntimeError("PowerShell 7 (pwsh) is required on the Windows runner.")
    if (
        not bun
        or subprocess.check_output([bun, "--version"], text=True).strip() != pin["bun_version"]
    ):
        raise RuntimeError(f"Put the pinned Bun {pin['bun_version']} on PATH before building.")

    run(["npm", "--prefix", "web", "ci"], ROOT)
    run(["npm", "--prefix", "web", "run", "build"], ROOT)
    run([bun, "install", "--frozen-lockfile"], source)
    run([bun, "run", "tsc", "--noEmit", "-p", "plugins/tsconfig.json"], desktop)

    cli_env = {
        **os.environ,
        "OPENCODE_CHANNEL": "latest",
        "OPENCODE_VERSION": version,
        "OPENCODE_TARGET": "windows-x64-baseline",
    }
    run([bun, "run", "script/build.ts", "--skip-web-ui"], cli, cli_env)
    cli_binary = cli / "dist/cli-windows-x64-baseline/bin/opencode.exe"
    if not cli_binary.is_file():
        raise RuntimeError("The pinned patched CLI build did not produce opencode.exe.")

    sidecar_dir = work / "sidecar"
    pyinstaller = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--name",
        "markov-core",
        "--distpath",
        str(sidecar_dir),
        "--workpath",
        str(work / "pyinstaller"),
        "--specpath",
        str(work),
        "--paths",
        str(ROOT / "src"),
        "--collect-submodules",
        "markov",
        "--copy-metadata",
        "markov-collab",
        "--copy-metadata",
        "email-validator",
        "--add-data",
        add_data(ROOT / "src/markov/migrations", "markov/migrations"),
        "--add-data",
        add_data(ROOT / "src/markov/domain_plugins.py", "markov"),
        "--add-data",
        add_data(web / "dist", "web/dist"),
        str(ROOT / "desktop/markov_core.py"),
    ]
    run(pyinstaller, ROOT)
    sidecar_binary = sidecar_dir / "markov-core/markov-core.exe"
    if not sidecar_binary.is_file():
        raise RuntimeError("PyInstaller did not produce markov-core.exe.")

    engine_out = work / "browser-engine"
    engine_script = desktop / "apps/browser-engine/scripts/package-windows.ps1"
    engine_env = {
        **os.environ,
        "CARGO_TARGET_DIR": str(target_dir),
    }
    run(
        [
            powershell,
            "-NoProfile",
            "-File",
            str(engine_script),
            "-Arch",
            "x64",
            "-Component",
            "Combined",
            "-Out",
            str(engine_out),
            "-TargetDir",
            str(target_dir),
            "-StageOnly",
        ],
        desktop,
        engine_env,
    )
    engine_bundle = engine_out / "stage-x64/OpenCode Browser Engine"
    engine_binary = engine_bundle / "opencode-browser-engine.exe"
    if not engine_binary.is_file():
        raise RuntimeError(
            "The pinned CEF package did not produce a complete browser engine bundle."
        )

    package_out = work / "desktop-package"
    package_env = {
        **os.environ,
        "CARGO_TARGET_DIR": str(target_dir),
        "OPENCODE_RUNE_VERSION": version,
        "OPENCODE_RUNE_BUILD_CHANNEL": "local",
        "OPENCODE_RUNE_PACKAGED": "1",
        "OPENCODE_RUNE_WINDOW_TITLE": "MarkovStudio Rune Test",
        "OPENCODE_RUNE_BUNDLE_ID": "org.markovstudio.desktop.local",
        "OPENCODE_RUNE_URL_SCHEME": "markovstudio",
        "OPENCODE_RUNE_CLI_BIN": str(cli_binary),
        "OPENCODE_RUNE_BUNDLE_CLI": "1",
        "MARKOV_STUDIO_VERSION": studio_version,
    }
    run(
        [
            powershell,
            "-NoProfile",
            "-File",
            str(desktop / "apps/installer/scripts/package.ps1"),
            "-Out",
            str(package_out),
            "-Profile",
            "dev",
            "-Arch",
            "x64",
            "-StageOnly",
        ],
        desktop,
        package_env,
    )
    stage = package_out / "stage"
    executable = stage / "opencode-desktop.exe"
    if not executable.is_file():
        raise RuntimeError("Rune's Windows packager did not stage opencode-desktop.exe.")

    shutil.copytree(sidecar_dir / "markov-core", stage / "markov")
    shutil.copytree(engine_bundle, stage / "OpenCode Browser Engine")
    shutil.copyfile(ROOT / "LICENSE", stage / "MARKOV-LICENSE")
    shutil.copyfile(ROOT / "desktop/UPSTREAM-LICENSE", stage / "OPENCODE-LICENSE")

    version_output = subprocess.check_output([str(executable), "--version"], text=True).strip()
    expected_version = f"opencode-rune {version} (local)"
    if version_output != expected_version:
        raise RuntimeError(
            f"Packaged Rune reported {version_output!r}; expected {expected_version!r}."
        )

    source_revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    manifest = {
        "producer": "markovstudio-rune-windows-test/1",
        "markov_version": studio_version,
        "desktop_runtime": "rune",
        "upstream_version": version,
        "upstream_commit": pin["commit"],
        "cef_version": pin["cef_version"],
        "engine_revision": pin["cef_engine_revision"],
        "platform": "windows-x64",
        "channel": "local",
        "signed": False,
        "markov_commit": source_revision,
        "working_tree_changes": bool(
            subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
        ),
        "cli_sha256": sha256(cli_binary),
        "markov_core_sha256": sha256(sidecar_binary),
        "browser_engine_sha256": sha256(engine_binary),
    }
    (stage / "markovstudio-build.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (stage / "README-test.txt").write_text(
        "MarkovStudio Rune Windows x64 test build (unsigned)\n\n"
        "This is a test package, not a production release. It includes the pinned Rune engine, "
        "CEF browser engine, and Markov personal-service sidecar.\n\n"
        "Use a separate data home so this test does not open or migrate your normal "
        "%USERPROFILE%\\.markov data. From PowerShell in this folder run:\n\n"
        "  $env:MARKOV_HOME = Join-Path $env:LOCALAPPDATA 'MarkovStudio-Rune-Test'\n"
        "  .\\opencode-desktop.exe\n\n"
        "Do not point this build at an existing MarkovStudio profile unless you have made "
        "a complete backup and intend to test the one-way Rune migration. Build metadata "
        "and component checksums are in markovstudio-build.json.\n",
        encoding="utf-8",
    )

    archive = output / f"MarkovStudio-{studio_version}-Rune-{version}-win-x64.zip"
    archive_directory(stage, archive)
    digest = sha256(archive)
    (output / (archive.name + ".sha256")).write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8"
    )
    (output / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(work)
    print(json.dumps({"archive": str(archive), "sha256": digest, "version": version}, indent=2))
    return archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.source.resolve(), args.output.resolve())


if __name__ == "__main__":
    main()
