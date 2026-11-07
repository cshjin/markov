"""Prepare the pinned native OpenCode fork without overwriting unrelated changes."""

import argparse
import contextlib
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(source: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(source), *args], encoding="utf-8").strip()


def host_target() -> str:
    if platform.machine().casefold() not in {"x86_64", "amd64"}:
        raise RuntimeError("Native desktop builds currently require an x64 host.")
    if sys.platform == "linux":
        return "linux-x64"
    if sys.platform == "win32":
        return "windows-x64"
    raise RuntimeError("Native desktop builds currently support Linux and Windows x64.")


def install_cli_asset(asset: dict[str, str], binary: Path) -> None:
    """Verify the archive and selected executable before publishing a local CLI asset."""
    if not binary.exists():
        with tempfile.TemporaryDirectory(
            prefix="markov-opencode-cli-",
            dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
        ) as temporary:
            archive = Path(temporary) / "cli.archive"
            urllib.request.urlretrieve(asset["url"], archive)
            if digest(archive) != asset["sha256"]:
                raise RuntimeError("Pinned upstream CLI checksum failed.")
            extracted = Path(temporary) / binary.name
            with contextlib.ExitStack() as stack:
                if zipfile.is_zipfile(archive):
                    bundle = stack.enter_context(zipfile.ZipFile(archive))
                    entries = [
                        item
                        for item in bundle.infolist()
                        if not item.is_dir() and Path(item.filename).name == binary.name
                    ]
                    if len(entries) != 1:
                        raise RuntimeError("Unexpected upstream CLI archive layout.")
                    payload = stack.enter_context(bundle.open(entries[0]))
                else:
                    tar = stack.enter_context(tarfile.open(archive, "r:gz"))
                    files = [
                        item
                        for item in tar.getmembers()
                        if item.isfile() and Path(item.name).name == binary.name
                    ]
                    if len(files) != 1:
                        raise RuntimeError("Unexpected upstream CLI archive layout.")
                    stream = tar.extractfile(files[0])
                    assert stream is not None
                    payload = stack.enter_context(stream)
                with extracted.open("wb") as output:
                    shutil.copyfileobj(payload, output)
            if digest(extracted) != asset["binary_sha256"]:
                raise RuntimeError(
                    "The prepared CLI binary checksum does not match the pinned asset."
                )
            binary.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(extracted, binary)
            binary.chmod(0o755)
    if digest(binary) != asset["binary_sha256"]:
        raise RuntimeError("The prepared CLI binary checksum does not match the pinned asset.")


def prepare(source: Path, *, download_cli: bool = False) -> dict:
    pin = json.loads((ROOT / "desktop/upstream.json").read_text(encoding="utf-8"))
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
    previous = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {"files": {}}
    for path, checksum in previous["files"].items():
        target = source / path
        if not target.is_file() or digest(target) != checksum:
            raise RuntimeError(f"Preserving changed downstream work: {path}")
    changes = git(source, "diff", "HEAD", "--name-only").splitlines()
    if any(path not in previous["files"] for path in changes):
        raise RuntimeError(
            "The checkout has unrelated tracked changes. Use a separate source directory."
        )
    overlays = json.loads((ROOT / "desktop/overlay.json").read_text(encoding="utf-8"))
    planned: dict[str, bytes] = {}
    for item in overlays:
        path = item["path"]
        original = subprocess.check_output(
            ["git", "-C", str(source), "show", f"{pin['commit']}:{path}"], encoding="utf-8"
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
                r"((?:from\s+|import\()[\"']\.[^\"']+)\.tsx?([\"'])",
                r"\1\2",
                path.read_text(encoding="utf-8"),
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
    marker.write_text(
        json.dumps({"upstream": pin["commit"], "files": owned}, indent=2) + "\n", encoding="utf-8"
    )
    if download_cli:
        target = host_target()
        asset = pin["windows_cli" if target == "windows-x64" else "linux_cli"]
        destination = source / "packages/cli/dist" / asset["package"]
        binary = destination / "bin" / ("opencode.exe" if target == "windows-x64" else "opencode")
        install_cli_asset(asset, binary)
        (destination / "package.json").write_text(
            json.dumps({"name": "@opencode/" + asset["package"], "version": pin["sdk_version"]})
            + "\n",
            encoding="utf-8",
        )
        version = subprocess.check_output([str(binary), "--version"], encoding="utf-8").strip()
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
    parser.add_argument(
        "--download-cli",
        "--download-linux-cli",
        dest="download_cli",
        action="store_true",
        help="Download the pinned CLI for this host (--download-linux-cli is a legacy alias).",
    )
    args = parser.parse_args()
    print(json.dumps(prepare(args.source.resolve(), download_cli=args.download_cli), indent=2))


if __name__ == "__main__":
    main()
