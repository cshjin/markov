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
from pathlib import Path, PurePosixPath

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


KEY = re.compile(r"""^\s*(?:"([^"]+)"|'([^']+)'|([A-Za-z_$][\w$]*))\s*:""")


def rebrand(text: str, rule: dict) -> tuple[str, int]:
    """Replace product mentions line by line, skipping values whose key is excluded.

    Locale modules are object literals. A value may start on the line after its key,
    so a line without a key keeps the most recent one.
    """
    pattern = re.compile(rule["pattern"])
    excluded = re.compile(rule["exclude_keys"]) if rule.get("exclude_keys") else None
    key = ""
    total = 0
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = KEY.match(line)
        if match:
            key = next(group for group in match.groups() if group is not None)
        if excluded and excluded.search(key):
            continue
        lines[index], count = pattern.subn(rule["replacement"], line)
        total += count
    return "".join(lines), total


class Upstream:
    """Read-only access to the exact pinned upstream tree, independent of the worktree."""

    def __init__(self, source: Path, commit: str) -> None:
        self.source = source
        self.commit = commit
        self.paths = set(
            subprocess.check_output(
                ["git", "-C", str(source), "ls-tree", "-r", "--name-only", commit],
                encoding="utf-8",
            ).splitlines()
        )

    def read(self, path: str) -> bytes | None:
        if path not in self.paths:
            return None
        return subprocess.check_output(
            ["git", "-C", str(self.source), "show", f"{self.commit}:{path}"]
        )

    def glob(self, patterns: list[str]) -> list[str]:
        return sorted(
            path
            for path in self.paths
            if any(PurePosixPath(path).match(pattern) for pattern in patterns)
        )


def owned_replacements() -> dict[str, Path]:
    """Downstream files under desktop/upstream mirror the upstream path they replace or add."""
    base = ROOT / "desktop/upstream"
    if not base.is_dir():
        return {}
    return {
        path.relative_to(base).as_posix(): path
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def replacement_lock(upstream: Upstream) -> dict[str, str | None]:
    lock: dict[str, str | None] = {}
    for relative in owned_replacements():
        original = upstream.read(relative)
        lock[relative] = hashlib.sha256(original).hexdigest() if original is not None else None
    return lock


def plan(upstream: Upstream) -> dict[str, bytes]:
    planned: dict[str, bytes] = {}

    def current(path: str) -> str:
        if path in planned:
            return planned[path].decode("utf-8")
        original = upstream.read(path)
        if original is None:
            raise RuntimeError(f"Upstream overlay path is missing: {path}")
        return original.decode("utf-8")

    overlays = json.loads((ROOT / "desktop/overlay.json").read_text(encoding="utf-8"))
    for item in overlays:
        if "replacements" in item:
            path = item["path"]
            content = current(path)
            for before, after in item["replacements"]:
                if before not in content:
                    raise RuntimeError(f"Upstream overlay anchor changed: {path}")
                content = content.replace(before, after)
            planned[path] = content.encode("utf-8")
        elif "rebrand" in item:
            total = 0
            for path in upstream.glob(item["glob"]):
                content, count = rebrand(current(path), item["rebrand"])
                if count:
                    planned[path] = content.encode("utf-8")
                total += count
            if total != item["expected"]:
                raise RuntimeError(
                    f"Upstream rebrand count changed for {item['name']}: "
                    f"{total} instead of {item['expected']}"
                )
        else:
            raise RuntimeError("Unknown overlay entry.")
    lock_path = ROOT / "desktop/upstream.lock.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {}
    replacements = owned_replacements()
    if set(lock) != set(replacements):
        raise RuntimeError(
            "desktop/upstream.lock.json must list exactly the files in desktop/upstream."
        )
    for relative, path in replacements.items():
        original = upstream.read(relative)
        actual = hashlib.sha256(original).hexdigest() if original is not None else None
        if actual != lock[relative]:
            raise RuntimeError(f"Upstream changed under a downstream replacement: {relative}")
        planned[relative] = path.read_bytes()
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
    return planned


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
    upstream = Upstream(source, pin["commit"])
    planned = plan(upstream)
    for relative, content in planned.items():
        target = source / relative
        # Tracked upstream files are pristine here (checked above). Anything else that
        # already exists is someone's untracked work unless this preparation owns it.
        if (
            target.exists()
            and relative not in previous["files"]
            and relative not in upstream.paths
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
        # A released replacement restores the pinned original instead of deleting it.
        original = upstream.read(relative)
        if original is None:
            (source / relative).unlink()
        else:
            (source / relative).write_bytes(original)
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
    parser.add_argument(
        "--lock",
        action="store_true",
        help="Record the pinned originals under every desktop/upstream replacement, then exit.",
    )
    args = parser.parse_args()
    if args.lock:
        pin = json.loads((ROOT / "desktop/upstream.json").read_text(encoding="utf-8"))
        lock = replacement_lock(Upstream(args.source.resolve(), pin["commit"]))
        (ROOT / "desktop/upstream.lock.json").write_text(
            json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps({"locked": len(lock)}, indent=2))
        return
    print(json.dumps(prepare(args.source.resolve(), download_cli=args.download_cli), indent=2))


if __name__ == "__main__":
    main()
