"""Build the pinned native workbench on Linux or Windows x64, including its engine and personal service."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from prepare_opencode import DEFAULT_PIN, ROOT, host_target, load_pin, prepare


def run(command: list[str], directory: Path, env: dict[str, str] | None = None) -> None:
    # Windows npm is a .cmd shim. All npm arguments below are fixed build commands.
    subprocess.run(
        command,
        cwd=directory,
        env=env,
        check=True,
        shell=sys.platform == "win32" and command[0] == "npm",
    )


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(source: Path, output: Path, targets: list[str] | None = None) -> None:
    target_platform = host_target()
    windows = target_platform == "windows-x64"
    supported = ["zip"] if windows else ["tar.gz", "AppImage"]
    targets = targets or supported
    if any(target not in supported for target in targets):
        raise RuntimeError(
            f"{target_platform} supports these package targets: {', '.join(supported)}."
        )
    pin = json.loads((ROOT / "desktop/upstream.json").read_text(encoding="utf-8"))
    version = json.loads((ROOT / "desktop/package.json").read_text(encoding="utf-8"))["version"]
    bun = shutil.which("bun")
    if (
        not bun
        or subprocess.check_output([bun, "--version"], text=True).strip() != pin["bun_version"]
    ):
        raise RuntimeError(f"Put the pinned Bun {pin['bun_version']} on PATH before building.")
    prepare(source, download_cli=False)
    run(["npm", "--prefix", "web", "ci"], ROOT)
    run(["npm", "--prefix", "web", "run", "build"], ROOT)
    run(["npm", "--prefix", "desktop", "ci"], ROOT)
    run(["npm", "--prefix", "desktop", "run", "build"], ROOT)
    work = ROOT / ".markov/desktop-build"
    work.mkdir(parents=True, exist_ok=True)
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--onedir",
            "--name",
            "markov-core",
            "--distpath",
            str(work / "sidecar"),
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
            f"{ROOT / 'src/markov/migrations'}:markov/migrations",
            "--add-data",
            f"{ROOT / 'src/markov/domain_plugins.py'}:markov",
            "--add-data",
            f"{ROOT / 'web/dist'}:web/dist",
            str(ROOT / "desktop/markov_core.py"),
        ],
        ROOT,
    )
    resources = source / "packages/desktop/resources/markov"
    if resources.exists():
        marker = resources / "build.json"
        if (
            not marker.is_file()
            or json.loads(marker.read_text(encoding="utf-8")).get("producer")
            != "markovstudio-build/1"
        ):
            raise RuntimeError(
                "Preserving unowned desktop resources; choose a fresh source directory."
            )
        shutil.rmtree(resources)
    shutil.copytree(work / "sidecar/markov-core", resources)
    shutil.copyfile(ROOT / "LICENSE", resources / "MARKOV-LICENSE")
    shutil.copyfile(ROOT / "desktop/UPSTREAM-LICENSE", resources / "OPENCODE-LICENSE")
    manifest = {
        "producer": "markovstudio-build/1",
        "version": version,
        "upstream": pin["commit"],
        "sdk": pin["sdk_version"],
        "bun": pin["bun_version"],
        "electron": pin["electron_version"],
        "python": platform.python_version(),
        "platform": target_platform,
        "markov_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, encoding="utf-8"
        ).strip(),
        "working_tree_changes": bool(
            subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
        ),
        "lock_sha256": {
            name: sha256(ROOT / name)
            for name in ("uv.lock", "web/package-lock.json", "desktop/package-lock.json")
        },
        "source_sha256": {
            path.relative_to(ROOT).as_posix(): sha256(path)
            for directory in ("src/markov", "desktop/src")
            for path in sorted((ROOT / directory).rglob("*"))
            if path.suffix in {".py", ".ts", ".tsx", ".css"}
        },
    }
    (resources / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    run([bun, "install", "--frozen-lockfile"], source)
    # Bun may block Electron's install script. Run its pinned installer explicitly.
    run(
        ["node", "-e", "require(require.resolve('electron/install.js'))"],
        source / "packages/desktop",
    )
    # The engine is built from the pinned source so its Global.Path honours MARKOV_ENGINE_ROOT instead of
    # changing XDG or TMP for every command it starts. The desktop build then copies this exact binary.
    cli_target = "windows-x64-baseline" if windows else "linux-x64-baseline"
    cli_environment = {
        **os.environ,
        "OPENCODE_CHANNEL": "latest",
        "OPENCODE_VERSION": pin["sdk_version"],
        "OPENCODE_TARGET": cli_target,
    }
    run([bun, "run", "script/build.ts", "--skip-web-ui"], source / "packages/cli", cli_environment)
    cli_binary = (
        source
        / "packages/cli/dist"
        / f"cli-{cli_target}"
        / "bin"
        / ("opencode.exe" if windows else "opencode")
    )
    if not cli_binary.is_file():
        raise RuntimeError("The pinned engine build did not produce its executable.")
    manifest["cli_build"] = {
        "source": pin["commit"],
        "target": cli_target,
        "sha256": sha256(cli_binary),
    }
    (resources / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    environment = {
        **os.environ,
        "OPENCODE_CHANNEL": "prod",
        "OPENCODE_VERSION": pin["sdk_version"],
        "OPENCODE_TARGET": target_platform,
        "MARKOV_STUDIO_VERSION": version,
    }
    run([bun, "run", "build"], source / "packages/desktop", environment)
    run(
        [
            bun,
            "x",
            "electron-builder",
            "--config",
            "markov.config.ts",
            "--win" if windows else "--linux",
            *targets,
            "--x64",
            "--publish",
            "never",
        ],
        source / "packages/desktop",
        environment,
    )
    output.mkdir(parents=True, exist_ok=True)
    names = {
        "tar.gz": f"MarkovStudio-{version}-linux-x64.tar.gz",
        "AppImage": f"MarkovStudio-{version}-linux-x86_64.AppImage",
        "zip": f"MarkovStudio-{version}-win-x64.zip",
    }
    artifacts = [
        source / "packages/desktop/dist" / names[target] for target in dict.fromkeys(targets)
    ]
    if any(not artifact.is_file() for artifact in artifacts):
        raise RuntimeError("A requested native distribution artifact was not produced.")
    for artifact in artifacts:
        target = output / artifact.name
        shutil.copy2(artifact, target)
        (output / (artifact.name + ".sha256")).write_text(
            f"{sha256(target)}  {artifact.name}\n", encoding="utf-8"
        )
    (output / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {"artifacts": [str(output / path.name) for path in artifacts], "source": str(source)},
            indent=2,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--pin",
        type=Path,
        default=Path(DEFAULT_PIN),
        help="Upstream pin JSON (defaults to desktop/upstream.json; delegates Rune pins to build_rune_desktop.py).",
    )
    parser.add_argument(
        "--target",
        action="append",
        help="Repeatable output target (Electron: tar.gz, AppImage, zip; Rune: setup.exe, dmg, AppImage, deb, tar.zst).",
    )
    parser.add_argument("--profile", choices=["release", "release-thin", "dev"], default=None)
    parser.add_argument("--channel", choices=["local", "dev", "beta", "stable"], default=None)
    parser.add_argument("--browser-engine-dir", type=Path, default=None)
    parser.add_argument("--cli-bin", type=Path, default=None)
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args()
    pin = load_pin(args.pin)
    if pin.get("desktop_runtime") == "rune":
        import build_rune_desktop

        source = (args.source or (ROOT / ".markov/opencode-rune-source")).resolve()
        output = (args.output or (ROOT / ".markov/releases/rune")).resolve()
        build_rune_desktop.build(
            source,
            output,
            pin_path=args.pin,
            targets=args.target,
            profile=args.profile or "release-thin",
            channel=args.channel or "local",
            browser_engine_dir=args.browser_engine_dir,
            cli_bin=args.cli_bin,
            verify=not args.skip_smoke,
        )
        return
    if any(
        [
            args.profile is not None,
            args.channel is not None,
            args.browser_engine_dir is not None,
            args.cli_bin is not None,
            args.skip_smoke,
        ]
    ):
        parser.error(
            "--profile, --channel, --browser-engine-dir, --cli-bin, and --skip-smoke require a Rune --pin."
        )
    if args.pin != Path(DEFAULT_PIN):
        parser.error("Custom --pin is only supported for Rune pins (desktop/upstream.rune.json).")
    source = (args.source or (ROOT / ".markov/opencode-source")).resolve()
    output = (args.output or (ROOT / ".markov/releases/native")).resolve()
    build(source, output, args.target)


if __name__ == "__main__":
    main()
