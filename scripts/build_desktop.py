"""Build the pinned Linux x64 native workbench with its standalone personal service."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from prepare_opencode import ROOT, prepare


def run(command: list[str], directory: Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, cwd=directory, env=env, check=True)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(source: Path, output: Path, targets: list[str]) -> None:
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "amd64"}:
        raise RuntimeError("The pinned distribution workflow currently targets Linux x64.")
    pin = json.loads((ROOT / "desktop/upstream.json").read_text())
    version = json.loads((ROOT / "desktop/package.json").read_text())["version"]
    bun = shutil.which("bun")
    if (
        not bun
        or subprocess.check_output([bun, "--version"], text=True).strip() != pin["bun_version"]
    ):
        raise RuntimeError(f"Put the pinned Bun {pin['bun_version']} on PATH before building.")
    prepare(source, download_cli=True)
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
            or json.loads(marker.read_text()).get("producer") != "markovstudio-build/1"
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
        "platform": "linux-x64",
        "markov_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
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
    (resources / "build.json").write_text(json.dumps(manifest, indent=2) + "\n")
    run([bun, "install", "--frozen-lockfile"], source)
    # Bun may block Electron's install script. Run its pinned installer explicitly.
    run(
        ["node", "-e", "require(require.resolve('electron/install.js'))"],
        source / "packages/desktop",
    )
    environment = {
        **os.environ,
        "OPENCODE_CHANNEL": "prod",
        "OPENCODE_VERSION": pin["sdk_version"],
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
            "--linux",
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
    }
    artifacts = [
        source / "packages/desktop/dist" / names[target] for target in dict.fromkeys(targets)
    ]
    if any(not artifact.is_file() for artifact in artifacts):
        raise RuntimeError("A requested native distribution artifact was not produced.")
    for artifact in artifacts:
        target = output / artifact.name
        shutil.copy2(artifact, target)
        (output / (artifact.name + ".sha256")).write_text(f"{sha256(target)}  {artifact.name}\n")
    (output / "build.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        json.dumps(
            {"artifacts": [str(output / path.name) for path in artifacts], "source": str(source)},
            indent=2,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / ".markov/opencode-source")
    parser.add_argument("--output", type=Path, default=ROOT / ".markov/releases/native")
    parser.add_argument("--target", choices=["tar.gz", "AppImage"], action="append")
    args = parser.parse_args()
    build(args.source.resolve(), args.output.resolve(), args.target or ["tar.gz", "AppImage"])


if __name__ == "__main__":
    main()
