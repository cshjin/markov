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
DEFAULT_PIN = "desktop/upstream.json"


def resolve_pin_path(pin_path: Path | None = None) -> Path:
    if pin_path is None:
        return ROOT / DEFAULT_PIN
    return pin_path if pin_path.is_absolute() else ROOT / pin_path


def load_pin(pin_path: Path | None = None) -> dict:
    path = resolve_pin_path(pin_path)
    return json.loads(path.read_text(encoding="utf-8"))


def pin_layout(pin: dict) -> dict[str, str | Path | None]:
    runtime = pin.get("desktop_runtime", "electron")
    if runtime not in {"electron", "rune"}:
        raise RuntimeError(f"Unsupported desktop_runtime in upstream pin: {runtime!r}")
    if runtime == "rune":
        for required in ("overlay", "upstream_dir", "lockfile"):
            value = pin.get(required)
            if not isinstance(value, str) or not value.strip():
                raise RuntimeError(
                    f"Rune upstream pin must explicitly declare non-empty {required!r}."
                )
        overlay_rel = pin["overlay"]
        upstream_rel = pin["upstream_dir"]
        lock_rel = pin["lockfile"]
    else:
        overlay_rel = pin.get("overlay", "desktop/overlay.json")
        upstream_rel = pin.get("upstream_dir", "desktop/upstream")
        lock_rel = pin.get("lockfile", "desktop/upstream.lock.json")
    plugin_rel = pin.get("plugin_dir")
    return {
        "runtime": runtime,
        "overlay_rel": overlay_rel,
        "overlay": ROOT / overlay_rel,
        "upstream_rel": upstream_rel,
        "upstream_dir": ROOT / upstream_rel,
        "lock_rel": lock_rel,
        "lockfile": ROOT / lock_rel,
        "plugin_dir": ROOT / plugin_rel if plugin_rel else None,
    }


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


def rebrand_json(text: str, rule: dict) -> tuple[str, int]:
    """Replace product mentions inside JSON string values only, never mutating keys."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON catalog for rebrand_json: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("rebrand_json requires a JSON object root.")
    pattern = re.compile(rule["pattern"])
    excluded = re.compile(rule["exclude_keys"]) if rule.get("exclude_keys") else None
    total = 0

    def walk(value: object, key_path: str) -> object:
        nonlocal total
        if isinstance(value, dict):
            updated: dict = {}
            for k, v in value.items():
                if not isinstance(k, str):
                    raise RuntimeError("rebrand_json requires string object keys.")
                child_key = f"{key_path}.{k}" if key_path else k
                updated[k] = walk(v, child_key)
            return updated
        if isinstance(value, list):
            return [walk(item, key_path) for item in value]
        if isinstance(value, str):
            if excluded and excluded.search(key_path):
                return value
            replaced, count = pattern.subn(rule["replacement"], value)
            total += count
            return replaced
        return value

    updated_root = walk(data, "")
    if total == 0:
        return text, 0
    return json.dumps(updated_root, ensure_ascii=False, indent=2) + "\n", total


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


def owned_replacements(upstream_dir: Path | None = None) -> dict[str, Path]:
    """Downstream files under desktop/upstream mirror the upstream path they replace or add."""
    base = upstream_dir if upstream_dir is not None else ROOT / "desktop/upstream"
    if not base.is_dir():
        return {}
    return {
        path.relative_to(base).as_posix(): path
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def replacement_lock(upstream: Upstream, upstream_dir: Path | None = None) -> dict[str, str | None]:
    lock: dict[str, str | None] = {}
    for relative in owned_replacements(upstream_dir):
        original = upstream.read(relative)
        lock[relative] = hashlib.sha256(original).hexdigest() if original is not None else None
    return lock


def rune_plugin_hash(files: dict[str, bytes]) -> str:
    """Match Rune's native plugin file hash for one staged plugin directory."""
    state = 0xCBF29CE484222325
    prime = 0x100000001B3
    for relative, content in sorted(files.items(), key=lambda item: item[0].encode("utf-8")):
        name = PurePosixPath(relative)
        is_script = name.suffix in {".js", ".jsx", ".tsx"} or (
            name.suffix == ".ts" and not name.name.endswith(".d.ts")
        )
        parent = name.parent.as_posix()
        under_locales = name.suffix == ".json" and (
            parent == "locales"
            or parent.endswith("/locales")
            or parent == "locales/fill"
            or parent.endswith("/locales/fill")
        )
        under_icons = name.suffix == ".svg" and (parent == "icons" or parent.endswith("/icons"))
        if not (is_script or name.name == "plugin.toml" or under_locales or under_icons):
            continue
        for byte in name.as_posix().encode("utf-8") + b"\0" + content + b"\0":
            state = ((state ^ byte) * prime) & 0xFFFFFFFFFFFFFFFF
    return f"{state:016x}"


def plan(upstream: Upstream, *, pin_path: Path | None = None) -> dict[str, bytes]:
    pin = load_pin(pin_path) if pin_path is not None or (ROOT / DEFAULT_PIN).exists() else {}
    layout = pin_layout(pin)
    runtime = layout["runtime"]
    overlay_path = layout["overlay"]
    upstream_dir = layout["upstream_dir"]
    lock_path = layout["lockfile"]
    lock_rel = layout["lock_rel"]
    upstream_rel = layout["upstream_rel"]
    plugin_dir = layout["plugin_dir"]
    assert isinstance(overlay_path, Path)
    assert isinstance(upstream_dir, Path)
    assert isinstance(lock_path, Path)

    planned: dict[str, bytes] = {}

    def current(path: str) -> str:
        if path in planned:
            return planned[path].decode("utf-8")
        original = upstream.read(path)
        if original is None:
            raise RuntimeError(f"Upstream overlay path is missing: {path}")
        return original.decode("utf-8")

    overlays = json.loads(overlay_path.read_text(encoding="utf-8"))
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
        elif "rebrand_json" in item:
            total = 0
            excluded_files = set(item.get("exclude_files", []))
            for path in upstream.glob(item["glob"]):
                if path in excluded_files or PurePosixPath(path).name in excluded_files:
                    continue
                content, count = rebrand_json(current(path), item["rebrand_json"])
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
    lock = json.loads(lock_path.read_text(encoding="utf-8")) if lock_path.exists() else {}
    replacements = owned_replacements(upstream_dir)
    if set(lock) != set(replacements):
        raise RuntimeError(f"{lock_rel} must list exactly the files in {upstream_rel}.")
    for relative, path in replacements.items():
        original = upstream.read(relative)
        actual = hashlib.sha256(original).hexdigest() if original is not None else None
        if actual != lock[relative]:
            raise RuntimeError(f"Upstream changed under a downstream replacement: {relative}")
        planned[relative] = path.read_bytes()
    if runtime == "rune":
        if isinstance(plugin_dir, Path) and plugin_dir.is_dir():
            directory = "packages/desktop/plugins/markovstudio"
            for path in sorted(plugin_dir.rglob("*")):
                if not path.is_file():
                    continue
                relative_source = path.relative_to(plugin_dir).as_posix()
                # Rune resolves its SDK declarations from the shared plugins/opencode.d.ts.
                # Keep types/markov.d.ts so downstream host augmentations type-check cleanly
                # under upstream plugins/tsconfig.json, while excluding local SDK copies and
                # dev metadata that would duplicate ambient declarations.
                if relative_source in {
                    "types/opencode.d.ts",
                    "types/plugin.d.ts",
                    "types/ui.d.ts",
                    "tsconfig.json",
                    "dormant-record.json",
                }:
                    continue
                relative = f"{directory}/{relative_source}"
                planned[relative] = path.read_bytes()
            record_path = plugin_dir / "dormant-record.json"
            prebaked_path = "packages/desktop/apps/desktop/src/plugin_host/runtime/prebaked_en.json"
            prebaked_bytes = (
                planned[prebaked_path]
                if prebaked_path in planned
                else upstream.read(prebaked_path)
            )
            if record_path.is_file() and prebaked_bytes is not None:
                record = json.loads(record_path.read_text(encoding="utf-8"))
                if not isinstance(record, dict) or set(record) != {
                    "locale",
                    "window",
                    "app",
                    "events",
                    "signals",
                }:
                    raise RuntimeError("Rune dormant-record.json has an invalid record shape.")
                plugin_files = {
                    path.removeprefix(f"{directory}/"): content
                    for path, content in planned.items()
                    if path.startswith(f"{directory}/")
                }
                record["hash"] = rune_plugin_hash(plugin_files)
                prebaked = json.loads(prebaked_bytes)
                records = prebaked.setdefault("plugins", {})
                records["markovstudio"] = record

                plugin_root = "packages/desktop/plugins/"
                tree_paths = upstream.paths | planned.keys()
                plugin_ids = {
                    PurePosixPath(path).parent.name
                    for path in tree_paths
                    if path.startswith(plugin_root)
                    and PurePosixPath(path).name == "plugin.toml"
                    and len(PurePosixPath(path).parts) == 5
                }
                for plugin_id in plugin_ids:
                    plugin_prefix = f"{plugin_root}{plugin_id}/"
                    files = {}
                    for path in tree_paths:
                        if not path.startswith(plugin_prefix):
                            continue
                        content = planned.get(path)
                        if content is None:
                            content = upstream.read(path)
                        if content is not None:
                            files[path.removeprefix(plugin_prefix)] = content
                    existing = records.get(plugin_id)
                    if isinstance(existing, dict):
                        existing["hash"] = rune_plugin_hash(files)
                planned[prebaked_path] = json.dumps(
                    prebaked, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
    else:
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


def prepare(source: Path, *, download_cli: bool = False, pin_path: Path | None = None) -> dict:
    pin = load_pin(pin_path)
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
    planned = plan(upstream, pin_path=pin_path)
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
        "--pin",
        type=Path,
        default=None,
        help="Path to the upstream pin JSON (defaults to desktop/upstream.json).",
    )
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
        help="Record the pinned originals under every upstream replacement, then exit.",
    )
    args = parser.parse_args()
    if args.lock:
        pin = load_pin(args.pin)
        layout = pin_layout(pin)
        upstream_dir = layout["upstream_dir"]
        lock_path = layout["lockfile"]
        assert isinstance(upstream_dir, Path)
        assert isinstance(lock_path, Path)
        lock = replacement_lock(Upstream(args.source.resolve(), pin["commit"]), upstream_dir)
        lock_path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({"locked": len(lock)}, indent=2))
        return
    print(
        json.dumps(
            prepare(args.source.resolve(), download_cli=args.download_cli, pin_path=args.pin),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
