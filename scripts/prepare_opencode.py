"""Prepare the pinned native OpenCode fork without overwriting unrelated changes."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(source: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(source), *args], text=True).strip()


def prepare(source: Path, *, download_cli: bool = False) -> dict:
    pin = json.loads((ROOT / "desktop/upstream.json").read_text())
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                pin["tag"],
                "--single-branch",
                pin["repository"],
                str(source),
            ],
            check=True,
        )
    if git(source, "rev-parse", "HEAD") != pin["commit"]:
        raise RuntimeError(
            "The checkout is not the pinned OpenCode revision; use a new checkout directory."
        )
    marker = Path(git(source, "rev-parse", "--git-path", "markovstudio-overlay.json"))
    if not marker.is_absolute():
        marker = source / marker
    previous = json.loads(marker.read_text()) if marker.exists() else {"files": {}}
    for path, checksum in previous["files"].items():
        target = source / path
        if not target.is_file() or digest(target) != checksum:
            raise RuntimeError(f"Preserving changed downstream work: {path}")
    changes = git(source, "diff", "HEAD", "--name-only").splitlines()
    if any(path not in previous["files"] for path in changes):
        raise RuntimeError(
            "The checkout has unrelated tracked changes. Use a separate source directory."
        )
    overlays = json.loads((ROOT / "desktop/overlay.json").read_text())
    planned: dict[str, bytes] = {}
    for item in overlays:
        path = item["path"]
        original = subprocess.check_output(
            ["git", "-C", str(source), "show", f"{pin['commit']}:{path}"], text=True
        )
        content = original
        for before, after in item["replacements"]:
            if before not in content:
                raise RuntimeError(f"Upstream overlay anchor changed: {path}")
            content = content.replace(before, after)
        planned[path] = content.encode("utf-8")
    directory = "packages/gui-plugins/src/markovstudio"
    for path in (ROOT / "desktop/src/native").rglob("*"):
        if not path.is_file():
            continue
        relative = f"{directory}/{path.relative_to(ROOT / 'desktop/src/native').as_posix()}"
        # Node's source-level contract tests need explicit TS extensions. The pinned
        # upstream package uses extensionless imports and emits declarations.
        planned[relative] = (
            re.sub(
                r"((?:from\s+|import\()[\"']\.[^\"']+)\.tsx?([\"'])", r"\1\2", path.read_text()
            ).encode()
            if path.suffix in {".ts", ".tsx"}
            else path.read_bytes()
        )
    planned["packages/desktop/markov.config.ts"] = (
        ROOT / "desktop/packaging.config.ts"
    ).read_bytes()
    for relative, content in planned.items():
        target = source / relative
        if (
            target.exists()
            and relative not in previous["files"]
            and relative not in {item["path"] for item in overlays}
            and target.read_bytes() != content
        ):
            raise RuntimeError(f"Preserving an unowned native source: {relative}")
    owned: dict[str, str] = {}
    for relative, content in planned.items():
        target = source / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        owned[relative] = digest(target)
    for relative in previous["files"].keys() - owned.keys():
        (source / relative).unlink()
    marker.write_text(json.dumps({"upstream": pin["commit"], "files": owned}, indent=2) + "\n")
    if download_cli:
        asset = pin["linux_cli"]
        destination = source / "packages/cli/dist" / asset["package"]
        binary = destination / "bin/opencode"
        if not binary.exists():
            with tempfile.TemporaryDirectory(
                prefix="markov-opencode-cli-",
                dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
            ) as temporary:
                archive = Path(temporary) / "cli.tar.gz"
                urllib.request.urlretrieve(asset["url"], archive)
                if digest(archive) != asset["sha256"]:
                    raise RuntimeError("Pinned upstream CLI checksum failed.")
                with tarfile.open(archive, "r:gz") as bundle:
                    files = [
                        entry
                        for entry in bundle.getmembers()
                        if entry.isfile() and Path(entry.name).name == "opencode"
                    ]
                    if len(files) != 1:
                        raise RuntimeError("Unexpected upstream CLI archive layout.")
                    payload = bundle.extractfile(files[0])
                    assert payload is not None
                    binary.parent.mkdir(parents=True, exist_ok=True)
                    with binary.open("wb") as output:
                        shutil.copyfileobj(payload, output)
                    binary.chmod(0o755)
            (destination / "package.json").write_text(
                json.dumps({"name": "@opencode/" + asset["package"], "version": pin["sdk_version"]})
                + "\n"
            )
        if digest(binary) != asset["binary_sha256"]:
            raise RuntimeError("The prepared CLI binary checksum does not match the pinned asset.")
        version = subprocess.check_output([str(binary), "--version"], text=True).strip()
        if version != f"opencode v{pin['sdk_version']}":
            raise RuntimeError("The prepared CLI reports a different upstream version.")
    return {
        "source": str(source),
        "upstream": pin["commit"],
        "version": pin["sdk_version"],
        "overlay_files": len(owned),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / ".markov/opencode-source")
    parser.add_argument("--download-linux-cli", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(prepare(args.source.resolve(), download_cli=args.download_linux_cli), indent=2)
    )


if __name__ == "__main__":
    main()
