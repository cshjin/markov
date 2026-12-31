"""Build zero-ZIP cross-platform x64 MarkovStudio Rune packages (Linux, Windows, macOS).

Produces native installers and compact `.tar.zst` archives with SHA-256 sidecars — never a
monolithic manual-extraction `.zip`:
  - windows-x64: `MarkovStudio-<ver>-windows-x64-setup.exe` + `.tar.zst`
  - linux-x64:   `MarkovStudio-<ver>-linux-x64.AppImage` + `.tar.zst` (+ `.deb` when requested)
  - macos-x64:   `MarkovStudio-<ver>-macos-x64.dmg` + `.tar.zst`

Supports reusing cached `--browser-engine-dir` and `--cli-bin` artifacts so rebuilds skip
compiling CEF (~30 min) and the patched CLI when those pins have not changed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import plistlib
import queue
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.request
from pathlib import Path

from prepare_opencode import ROOT, load_pin, prepare

DEFAULT_RUNE_PIN = Path("desktop/upstream.json")
SUPPORTED_TARGETS: dict[str, tuple[str, ...]] = {
    "windows-x64": ("setup.exe", "tar.zst"),
    "linux-x64": ("tar.zst", "AppImage", "deb"),
    "macos-x64": ("dmg", "tar.zst"),
}
DEFAULT_TARGETS: dict[str, tuple[str, ...]] = {
    "windows-x64": ("setup.exe", "tar.zst"),
    "linux-x64": ("tar.zst", "AppImage"),
    "macos-x64": ("dmg", "tar.zst"),
}
APPIMAGE_RUNTIME_URL = (
    "https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64"
)
APPIMAGE_RUNTIME_API_URL = (
    "https://api.github.com/repos/AppImage/type2-runtime/releases/assets/326011592"
)
APPIMAGE_RUNTIME_SHA256 = "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"
# Exact 12-key allowlist matching `markov_home.rs::PERSONAL_ENV_ALLOWLIST` (no USERNAME/USER).
PERSONAL_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "LANG",
        "LC_ALL",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "PATHEXT",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
    }
)


def rune_host_target() -> str:
    """Return the supported x64 target triple for the current host OS."""
    machine = platform.machine().casefold()
    if machine not in {"x86_64", "amd64"}:
        raise RuntimeError(
            f"MarkovStudio Rune packaging currently supports x64 hosts only (got {platform.machine()!r})."
        )
    if sys.platform == "linux":
        return "linux-x64"
    if sys.platform == "win32":
        return "windows-x64"
    if sys.platform == "darwin":
        return "macos-x64"
    raise RuntimeError(
        f"MarkovStudio Rune packaging supports Linux, Windows, and macOS x64 (got {sys.platform!r})."
    )


def resolve_targets(target_platform: str, requested: list[str] | None) -> list[str]:
    if target_platform not in SUPPORTED_TARGETS:
        raise RuntimeError(f"Unsupported Rune target platform: {target_platform!r}")
    allowed = SUPPORTED_TARGETS[target_platform]
    chosen = list(requested) if requested else list(DEFAULT_TARGETS[target_platform])
    if any(item.lower() == "zip" for item in chosen):
        raise RuntimeError(
            "Monolithic ZIP packaging is disabled for MarkovStudio Rune; use native installers or .tar.zst."
        )
    invalid = [item for item in chosen if item not in allowed]
    if invalid:
        raise RuntimeError(
            f"{target_platform} supports these targets: {', '.join(allowed)} (got: {', '.join(invalid)})."
        )
    return list(dict.fromkeys(chosen))


def run(command: list[str], directory: Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(
        command,
        cwd=directory,
        env=env,
        check=True,
        shell=sys.platform == "win32" and command[0] in {"npm", "npx"},
    )


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_sha256(artifact: Path) -> str:
    digest = sha256(artifact)
    # Always write LF line endings so `sha256sum -c` works across Linux, macOS, and Windows.
    (artifact.parent / f"{artifact.name}.sha256").write_text(
        f"{digest}  {artifact.name}\n", encoding="utf-8", newline="\n"
    )
    return digest


def add_data(source: Path, destination: str) -> str:
    """Use PyInstaller's platform-specific source/destination separator."""
    return f"{source}{os.pathsep}{destination}"


def studio_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


PEP440_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?")
SEMVER_LABELS = {"a": "alpha", "b": "beta", "rc": "rc"}


def npm_semver(version: str) -> str:
    """Convert PEP 440 Markov versions (`0.2.0a5`) to npm semver (`0.2.0-alpha.5`)."""
    match = PEP440_VERSION.fullmatch(version)
    if match:
        major, minor, patch, label, number = match.groups()
        core = f"{major}.{minor}.{patch}"
        return f"{core}-{SEMVER_LABELS[label]}.{number}" if label else core
    return version


def browser_engine_required_files(target_platform: str) -> tuple[str, ...]:
    """Match `crates/browser-pane/src/bundled.rs::complete_bundle` on every OS."""
    if target_platform == "windows-x64":
        return (
            "opencode-browser-engine.exe",
            "opencode-browser-engine.dll",
            "chrome_elf.dll",
            "libcef.dll",
        )
    if target_platform == "linux-x64":
        return (
            "opencode-browser-engine",
            "opencode-browser-engine-helper",
            "libcef.so",
        )
    if target_platform == "macos-x64":
        return (
            "Contents/MacOS/opencode-browser-engine",
            "Contents/Frameworks/Chromium Embedded Framework.framework/Chromium Embedded Framework",
            "Contents/Frameworks/Chromium Embedded Framework.framework/Libraries/libcef_sandbox.dylib",
        )
    raise RuntimeError(f"Unsupported platform for browser engine check: {target_platform!r}")


def verify_browser_engine_bundle(bundle: Path, target_platform: str) -> Path:
    if not bundle.is_dir() or bundle.is_symlink():
        raise RuntimeError(f"Browser engine bundle is missing or a symlink: {bundle}")
    required = browser_engine_required_files(target_platform)
    missing = [rel for rel in required if not (bundle / rel).is_file()]
    if missing:
        raise RuntimeError(
            f"Incomplete {target_platform} browser engine bundle at {bundle}; missing: {', '.join(missing)}"
        )
    return bundle / required[0]


def allowlisted_personal_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Build the exact 12-key allowlisted environment forwarded to `markov-core`."""
    source = os.environ if base is None else base
    return {k: v for k, v in source.items() if k.upper() in PERSONAL_ENV_ALLOWLIST}


def build_web_dist() -> Path:
    web = ROOT / "web"
    run(["npm", "--prefix", "web", "ci"], ROOT)
    run(["npm", "--prefix", "web", "run", "build"], ROOT)
    dist = web / "dist"
    if not (dist / "index.html").is_file():
        raise RuntimeError("Web build did not produce web/dist/index.html.")
    return dist


def cli_dist_binary(source: Path, target_platform: str) -> Path:
    """Resolve the patched CLI binary produced by `packages/cli/script/build.ts` (`cli-<target>`)."""
    cli_map = {
        "windows-x64": ("windows-x64-baseline", "opencode.exe"),
        "linux-x64": ("linux-x64-baseline", "opencode"),
        "macos-x64": ("darwin-x64-baseline", "opencode"),
    }
    cli_target, bin_name = cli_map[target_platform]
    return source / "packages/cli/dist" / f"cli-{cli_target}" / "bin" / bin_name


def build_patched_cli(source: Path, pin: dict, target_platform: str) -> Path:
    bun = shutil.which("bun")
    if (
        not bun
        or subprocess.check_output([bun, "--version"], text=True).strip() != pin["bun_version"]
    ):
        raise RuntimeError(f"Put the pinned Bun {pin['bun_version']} on PATH before building.")
    run([bun, "install", "--frozen-lockfile"], source)
    version = pin["sdk_version"]
    cli_target = {
        "windows-x64": "windows-x64-baseline",
        "linux-x64": "linux-x64-baseline",
        "macos-x64": "darwin-x64-baseline",
    }[target_platform]
    env = {
        **os.environ,
        "OPENCODE_CHANNEL": "latest",
        "OPENCODE_VERSION": version,
        "OPENCODE_TARGET": cli_target,
    }
    run([bun, "run", "script/build.ts", "--skip-web-ui"], source / "packages/cli", env)
    binary = cli_dist_binary(source, target_platform)
    if not binary.is_file():
        raise RuntimeError(f"The pinned patched CLI build did not produce {binary}.")
    return binary


def build_markov_core(work: Path, web_dist: Path, target_platform: str) -> Path:
    sidecar_dir = work / "sidecar"
    cmd = [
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
        "--exclude-module",
        "mypy",
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "ruff",
        "--copy-metadata",
        "markov-collab",
        "--copy-metadata",
        "email-validator",
        "--add-data",
        add_data(ROOT / "src/markov/migrations", "markov/migrations"),
        "--add-data",
        add_data(ROOT / "src/markov/domain_plugins.py", "markov"),
        "--add-data",
        add_data(web_dist, "web/dist"),
        str(ROOT / "desktop/markov_core.py"),
    ]
    run(cmd, ROOT)
    bin_name = "markov-core.exe" if target_platform == "windows-x64" else "markov-core"
    sidecar_root = sidecar_dir / "markov-core"
    if not (sidecar_root / bin_name).is_file():
        raise RuntimeError(f"PyInstaller did not produce {bin_name}.")
    return sidecar_root


def build_browser_engine(desktop: Path, work: Path, target_dir: Path, target_platform: str) -> Path:
    engine_out = work / "browser-engine"
    engine_out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    if target_platform == "windows-x64":
        powershell = shutil.which("pwsh") or shutil.which("powershell")
        if not powershell:
            raise RuntimeError("PowerShell is required to build the Windows browser engine.")
        run(
            [
                powershell,
                "-NoProfile",
                "-File",
                str(desktop / "apps/browser-engine/scripts/package-windows.ps1"),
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
            env,
        )
        bundle = engine_out / "stage-x64/OpenCode Browser Engine"
    elif target_platform == "linux-x64":
        run(
            [
                "bash",
                str(desktop / "apps/browser-engine/scripts/package-linux.sh"),
                "--arch",
                "x64",
                "--component",
                "combined",
                str(engine_out),
            ],
            desktop,
            env,
        )
        archives = sorted(engine_out.glob("OpenCode-Browser-Engine-*-linux-x64.tar.zst"))
        if len(archives) != 1:
            raise RuntimeError(f"Expected one Linux browser engine archive, found: {archives}")
        unpack = engine_out / "unpacked"
        unpack.mkdir(parents=True, exist_ok=True)
        run(["tar", "--zstd", "-xf", str(archives[0]), "-C", str(unpack)], engine_out)
        bundle = unpack / "OpenCode Browser Engine"
    elif target_platform == "macos-x64":
        temp_archive = engine_out / "browser-engine-unsigned.tmp.zip"
        run(
            [
                "bash",
                str(desktop / "apps/browser-engine/scripts/package-release.sh"),
                "--arch",
                "x64",
                "--component",
                "combined",
                "--assemble-only",
                str(temp_archive),
            ],
            desktop,
            env,
        )
        unpack = engine_out / "unpacked"
        unpack.mkdir(parents=True, exist_ok=True)
        run(["/usr/bin/ditto", "-x", "-k", str(temp_archive), str(unpack)], engine_out)
        temp_archive.unlink(missing_ok=True)
        bundle = unpack / "OpenCode Browser Engine.app"
    else:
        raise RuntimeError(f"Unsupported platform: {target_platform}")
    verify_browser_engine_bundle(bundle, target_platform)
    return bundle


def verify_packaged_smoke(
    *,
    desktop_bin: Path,
    cli_bin: Path,
    markov_core_bin: Path,
    browser_engine_bundle: Path,
    target_platform: str,
    studio_semver: str,
    upstream_version: str,
    channel: str,
) -> None:
    """Run fresh-MARKOV_HOME isolation, sidecar handshake, and credential revocation checks."""
    verify_browser_engine_bundle(browser_engine_bundle, target_platform)

    reported = subprocess.check_output(
        [str(desktop_bin), "--version"], text=True, timeout=30
    ).strip()
    expected = f"opencode-rune {studio_semver} ({channel})"
    if reported != expected:
        raise RuntimeError(f"Packaged Rune reported {reported!r}; expected {expected!r}.")

    # Bypass any ambient HTTP_PROXY/HTTPS_PROXY when probing loopback 127.0.0.1.
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    with tempfile.TemporaryDirectory(
        prefix="markov-rune-smoke-",
        dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
        ignore_cleanup_errors=True,
    ) as tmp:
        smoke_root = Path(tmp)
        personal_dir = smoke_root / "personal"
        engine_root = smoke_root / "engine"
        engine_root.mkdir(parents=True, exist_ok=True)

        # 1. Verify bundled CLI runs under isolated MARKOV_ENGINE_ROOT without host pollution.
        version_sidecar = cli_bin.parent / "opencode-cli.version"
        if version_sidecar.is_file():
            sidecar_ver = version_sidecar.read_text(encoding="utf-8").strip()
            if sidecar_ver != upstream_version:
                raise RuntimeError(
                    f"Bundled {version_sidecar.name} recorded {sidecar_ver!r}; "
                    f"expected {upstream_version!r}."
                )
        cli_env = {
            **allowlisted_personal_env(),
            "MARKOV_ENGINE_ROOT": str(engine_root),
        }
        cli_ver = subprocess.check_output(
            [str(cli_bin), "--version"], env=cli_env, text=True, timeout=30
        ).strip()
        if upstream_version not in cli_ver:
            raise RuntimeError(
                f"Bundled CLI reported {cli_ver!r}; expected version containing {upstream_version!r}."
            )

        # 2. Verify bundled markov-core starts under the exact 12-key allowlisted environment
        # (no USERNAME/USER/MARKOV_*), completes handshake within timeout, serves /v1/me,
        # exits cleanly on stdin EOF, and revokes its issued credential in SQLite.
        proc = subprocess.Popen(
            [str(markov_core_bin), "desktop-service", "--data-dir", str(personal_dir)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=allowlisted_personal_env(),
            text=True,
        )
        assert proc.stdout is not None and proc.stdin is not None and proc.stderr is not None
        stdout_q: queue.Queue[str] = queue.Queue()
        stderr_chunks: list[str] = []

        def drain_stdout() -> None:
            assert proc.stdout is not None
            stdout_q.put(proc.stdout.readline())

        def drain_stderr() -> None:
            assert proc.stderr is not None
            kept = 0
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                if kept < 8192:
                    stderr_chunks.append(chunk[: 8192 - kept])
                    kept += len(chunk)

        t_out = threading.Thread(target=drain_stdout, daemon=True)
        t_err = threading.Thread(target=drain_stderr, daemon=True)
        t_out.start()
        t_err.start()

        try:
            try:
                line = stdout_q.get(timeout=25)
            except queue.Empty:
                proc.kill()
                t_err.join(timeout=2)
                raise RuntimeError(
                    f"Bundled markov-core handshake timed out: {''.join(stderr_chunks)}"
                ) from None
            if not line:
                t_err.join(timeout=2)
                raise RuntimeError(
                    f"Bundled markov-core exited before ready handshake: {''.join(stderr_chunks)}"
                )
            ready = json.loads(line)
            if ready.get("protocol") != "markov.desktop/1":
                raise RuntimeError(f"Unexpected markov-core protocol: {ready.get('protocol')!r}")
            req = urllib.request.Request(
                f"{ready['url']}/v1/me",
                headers={
                    "Authorization": f"Bearer {ready['token']}",
                    "X-Markov-Client": "markovstudio",
                },
            )
            with direct_opener.open(req, timeout=10) as resp:
                me = json.loads(resp.read().decode("utf-8"))
            if me.get("user", {}).get("id") != ready.get("user_id"):
                raise RuntimeError("Bundled markov-core /v1/me identity mismatch.")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
                raise RuntimeError(
                    "Bundled markov-core did not exit cleanly on stdin EOF."
                ) from None
            t_err.join(timeout=2)
        if proc.returncode != 0:
            raise RuntimeError(
                f"Bundled markov-core exited with code {proc.returncode}: {''.join(stderr_chunks)}"
            )

        db_path = personal_dir / "personal.sqlite3"
        if not db_path.is_file():
            raise RuntimeError("Bundled markov-core did not create personal.sqlite3.")
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            rows = conn.execute("SELECT revoked_at FROM credentials").fetchall()
        if not rows or any(row[0] is None for row in rows):
            raise RuntimeError(
                "Bundled markov-core did not revoke its temporary credential on stdin EOF shutdown."
            )


def fetch_appimage_runtime(dest: Path) -> Path:
    cache_env = os.environ.get("OPENCODE_RUNE_APPIMAGE_RUNTIME")
    cache_file = (
        Path(cache_env)
        if cache_env
        else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        / "markovstudio/appimage-runtime/20251108/runtime-x86_64"
    )
    if cache_file.is_file() and sha256(cache_file) == APPIMAGE_RUNTIME_SHA256:
        shutil.copyfile(cache_file, dest)
        return dest

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    candidates: list[tuple[str, dict[str, str]]] = [
        (APPIMAGE_RUNTIME_URL, {"User-Agent": "markovstudio-rune-packager"}),
        (
            APPIMAGE_RUNTIME_API_URL,
            {
                "User-Agent": "markovstudio-rune-packager",
                "Accept": "application/octet-stream",
                **({"Authorization": f"Bearer {token}"} if token else {}),
            },
        ),
    ]
    last_error: Exception | None = None
    tmp = dest.with_suffix(".part")
    for url, headers in candidates:
        for attempt in range(1, 4):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=30) as resp, tmp.open("wb") as out_fh:
                    shutil.copyfileobj(resp, out_fh)
                if sha256(tmp) != APPIMAGE_RUNTIME_SHA256:
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError("AppImage type2 runtime SHA-256 verification failed.")
                os.replace(tmp, dest)
                try:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_tmp = cache_file.with_suffix(f".{os.getpid()}.tmp")
                    shutil.copyfile(dest, cache_tmp)
                    os.replace(cache_tmp, cache_file)
                except OSError:
                    pass
                return dest
            except Exception as err:  # noqa: BLE001
                last_error = err
                tmp.unlink(missing_ok=True)
                if attempt < 3:
                    time.sleep(attempt)
    raise RuntimeError(f"Failed to download verified AppImage runtime: {last_error}")


def create_tar_zst(stage_dir: Path, entries: list[str], dest: Path, *, level: int = 9) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    if sys.platform == "win32":
        tar_exe = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32/tar.exe"
        run(
            [
                str(tar_exe),
                "--format",
                "paxr",
                "--zstd",
                "--options",
                f"zstd:compression-level={level},zstd:threads=0",
                "-cf",
                str(dest),
                "-C",
                str(stage_dir),
                "--",
                *entries,
            ],
            stage_dir,
        )
        return dest

    zstd = shutil.which("zstd")
    if not zstd:
        raise RuntimeError("`zstd` CLI is required to build deterministic .tar.zst archives.")
    tar_cmd = ["tar"]
    if sys.platform == "linux":
        tar_cmd.extend(
            [
                "--format=pax",
                "--sort=name",
                "--owner=0",
                "--group=0",
                "--numeric-owner",
                f"--mtime=@{os.environ.get('SOURCE_DATE_EPOCH', '0')}",
            ]
        )
    elif sys.platform == "darwin":
        tar_cmd.extend(["--no-xattrs", "--uid", "0", "--gid", "0"])
    tar_cmd.extend(["-C", str(stage_dir), "-cf", "-", *entries])
    env = {**os.environ, "LC_ALL": "C"}
    if sys.platform == "darwin":
        env["COPYFILE_DISABLE"] = "1"
    tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE, env=env)
    assert tar_proc.stdout is not None
    zstd_proc = subprocess.Popen(
        [zstd, "-f", "-T0", f"-{level}", "-q", "-o", str(dest)],
        stdin=tar_proc.stdout,
        env=env,
    )
    tar_proc.stdout.close()
    zstd_rc = zstd_proc.wait()
    tar_rc = tar_proc.wait()
    if tar_rc != 0 or zstd_rc != 0:
        raise RuntimeError(f"Creating {dest.name} failed (tar={tar_rc}, zstd={zstd_rc}).")
    return dest


def write_build_manifest(
    *,
    pin: dict,
    markov_ver: str,
    target_platform: str,
    channel: str,
    profile: str,
    cli_binary: Path,
    sidecar_binary: Path,
    engine_binary: Path,
    artifacts: dict[str, dict[str, str | int]] | None = None,
) -> dict:
    source_revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    manifest: dict = {
        "producer": "markovstudio-rune-build/1",
        "markov_version": markov_ver,
        "markov_semver": npm_semver(markov_ver),
        "desktop_runtime": "rune",
        "upstream_version": pin["sdk_version"],
        "upstream_commit": pin["commit"],
        "cef_version": pin["cef_version"],
        "engine_revision": pin["cef_engine_revision"],
        "platform": target_platform,
        "channel": channel,
        "profile": profile,
        "signed": False,
        "markov_commit": source_revision,
        "working_tree_changes": bool(
            subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)
        ),
        "cli_sha256": sha256(cli_binary),
        "markov_core_sha256": sha256(sidecar_binary),
        "browser_engine_sha256": sha256(engine_binary),
    }
    if artifacts is not None:
        manifest["artifacts"] = artifacts
    return manifest


def package_windows(
    *,
    desktop: Path,
    work: Path,
    output: Path,
    target_dir: Path,
    pin: dict,
    markov_ver: str,
    channel: str,
    profile: str,
    targets: list[str],
    cli_binary: Path,
    sidecar_root: Path,
    engine_bundle: Path,
    verify: bool,
) -> tuple[list[Path], dict]:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if not powershell:
        raise RuntimeError("PowerShell is required to package Windows Rune installers.")
    upstream_version = pin["sdk_version"]
    studio_semver = npm_semver(markov_ver)
    package_out = work / "desktop-package"
    # Stamp MarkovStudio's version into `OPENCODE_RUNE_VERSION` and `MARKOV_STUDIO_VERSION` so PE
    # metadata, the setup wizard, and Windows Apps & Features `DisplayVersion` show MarkovStudio's
    # version, while `OPENCODE_ENGINE_VERSION` and `OPENCODE_CLI_VERSION` keep the OpenCode engine
    # version (`2.6.7`) for About attribution and bundled CLI verification.
    package_env = {
        **os.environ,
        "CARGO_TARGET_DIR": str(target_dir),
        "OPENCODE_RUNE_VERSION": studio_semver,
        "OPENCODE_RUNE_BUILD_CHANNEL": channel,
        "OPENCODE_RUNE_PACKAGED": "1",
        "OPENCODE_RUNE_APP_NAME": "MarkovStudio",
        "OPENCODE_RUNE_WINDOW_TITLE": "MarkovStudio",
        "OPENCODE_RUNE_BUNDLE_ID": "org.markovstudio.desktop",
        "OPENCODE_RUNE_URL_SCHEME": "markovstudio",
        "OPENCODE_RUNE_CLI_BIN": str(cli_binary),
        "OPENCODE_CLI_VERSION": upstream_version,
        "OPENCODE_ENGINE_VERSION": upstream_version,
        "OPENCODE_RUNE_BUNDLE_CLI": "1",
        "MARKOV_STUDIO_VERSION": studio_semver,
    }
    ps_args = [
        powershell,
        "-NoProfile",
        "-File",
        str(desktop / "apps/installer/scripts/package.ps1"),
        "-Out",
        str(package_out),
        "-Profile",
        profile,
        "-Arch",
        "x64",
        "-StageOnly",
    ]
    if profile != "dev":
        ps_args.append("-NoPgo")
    run(ps_args, desktop, package_env)

    stage = package_out / "stage"
    executable = stage / "opencode-desktop.exe"
    if not executable.is_file():
        raise RuntimeError("Rune's Windows packager did not stage opencode-desktop.exe.")

    shutil.copytree(sidecar_root, stage / "markov")
    shutil.copytree(engine_bundle, stage / "OpenCode Browser Engine")
    shutil.copyfile(ROOT / "LICENSE", stage / "MARKOV-LICENSE")
    shutil.copyfile(ROOT / "desktop/UPSTREAM-LICENSE", stage / "OPENCODE-LICENSE")

    engine_binary = verify_browser_engine_bundle(stage / "OpenCode Browser Engine", "windows-x64")
    staged_cli = stage / "opencode-cli.exe"
    staged_core = stage / "markov/markov-core.exe"
    if verify:
        verify_packaged_smoke(
            desktop_bin=executable,
            cli_bin=staged_cli,
            markov_core_bin=staged_core,
            browser_engine_bundle=stage / "OpenCode Browser Engine",
            target_platform="windows-x64",
            studio_semver=studio_semver,
            upstream_version=upstream_version,
            channel=channel,
        )

    stage_manifest = write_build_manifest(
        pin=pin,
        markov_ver=markov_ver,
        target_platform="windows-x64",
        channel=channel,
        profile=profile,
        cli_binary=staged_cli,
        sidecar_binary=staged_core,
        engine_binary=engine_binary,
    )
    (stage / "markovstudio-build.json").write_text(
        json.dumps(stage_manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    stem = f"MarkovStudio-{npm_semver(markov_ver)}-windows-x64"
    zst_level = 19 if profile == "release" else 3
    tar_zst = output / f"{stem}.tar.zst"
    entries = sorted(p.name for p in stage.iterdir())
    create_tar_zst(stage, entries, tar_zst, level=zst_level)

    emitted: list[Path] = []
    if "tar.zst" in targets:
        emitted.append(tar_zst)

    if "setup.exe" in targets:
        setup_out = work / "setup-out"
        setup_args = [
            powershell,
            "-NoProfile",
            "-File",
            str(desktop / "apps/installer/scripts/package.ps1"),
            "-Out",
            str(setup_out),
            "-Profile",
            profile,
            "-Arch",
            "x64",
            "-Payload",
            str(tar_zst),
        ]
        run(setup_args, desktop, package_env)
        built_setups = sorted(setup_out.glob("*-windows-x64-setup.exe"))
        if len(built_setups) != 1:
            raise RuntimeError(f"Expected one Windows setup.exe, found: {built_setups}")
        setup_dest = output / f"{stem}-setup.exe"
        shutil.copyfile(built_setups[0], setup_dest)
        emitted.append(setup_dest)

    if "tar.zst" not in targets:
        tar_zst.unlink(missing_ok=True)
    return emitted, stage_manifest


def package_linux(
    *,
    desktop: Path,
    work: Path,
    output: Path,
    target_dir: Path,
    pin: dict,
    markov_ver: str,
    channel: str,
    profile: str,
    targets: list[str],
    cli_binary: Path,
    sidecar_root: Path,
    engine_bundle: Path,
    verify: bool,
) -> tuple[list[Path], dict]:
    upstream_version = pin["sdk_version"]
    studio_semver = npm_semver(markov_ver)
    cargo = shutil.which("cargo")
    if not cargo:
        raise RuntimeError("`cargo` is required on PATH to build the Linux Rune desktop binary.")

    profile_dir = {"release": "release", "release-thin": "release-thin", "dev": "debug"}[profile]
    cargo_cmd = [cargo, "build", "--locked", "-p", "opencode-desktop"]
    if profile != "dev":
        # Omit internal storybook scenes while keeping Windows/macOS feature parity.
        cargo_cmd.extend(
            [
                "--no-default-features",
                "--features",
                "embed-plugins,office,knobs,perf-monitor",
            ]
        )
    if profile == "release":
        cargo_cmd.append("--release")
    elif profile == "release-thin":
        cargo_cmd.extend(["--profile", "release-thin"])

    build_env = {
        **os.environ,
        "CARGO_TARGET_DIR": str(target_dir),
        "OPENCODE_RUNE_VERSION": studio_semver,
        "OPENCODE_RUNE_BUILD_CHANNEL": channel,
        "OPENCODE_RUNE_PACKAGED": "1",
        "OPENCODE_RUNE_BUNDLE_ASSETS": "1",
        "OPENCODE_RUNE_APP_NAME": "MarkovStudio",
        "OPENCODE_RUNE_WINDOW_TITLE": "MarkovStudio",
        "OPENCODE_RUNE_BUNDLE_ID": "org.markovstudio.desktop",
        "OPENCODE_RUNE_URL_SCHEME": "markovstudio",
        "OPENCODE_ENGINE_VERSION": upstream_version,
        "MARKOV_STUDIO_VERSION": studio_semver,
    }
    run(cargo_cmd, desktop, build_env)

    bin_dir = target_dir / profile_dir
    built_bin = bin_dir / "opencode-desktop"
    if not built_bin.is_file():
        raise RuntimeError(f"Cargo did not produce {built_bin}.")

    slug = "markovstudio"
    bundle_id = "org.markovstudio.desktop"
    root = work / "linux-root"
    usr = root / "usr"
    share = usr / "share" / slug
    (usr / "bin").mkdir(parents=True, exist_ok=True)
    share.mkdir(parents=True, exist_ok=True)

    staged_bin = usr / "bin" / slug
    shutil.copyfile(built_bin, staged_bin)
    staged_bin.chmod(0o755)
    strip = shutil.which("strip")
    if strip and profile != "dev":
        run([strip, "--strip-unneeded", str(staged_bin)], work)

    staged_cli = share / "opencode-cli"
    shutil.copyfile(cli_binary, staged_cli)
    staged_cli.chmod(0o755)
    (share / "opencode-cli.version").write_text(
        f"{upstream_version}\n", encoding="utf-8", newline="\n"
    )

    i18n_src = bin_dir / "i18n"
    txt_stems = sorted(p.stem for p in i18n_src.glob("*.txt")) if i18n_src.is_dir() else []
    span_stems = sorted(p.stem for p in i18n_src.glob("*.spans")) if i18n_src.is_dir() else []
    if not txt_stems or txt_stems != span_stems:
        raise RuntimeError(
            f"Missing or mismatched externalized i18n catalogs in {i18n_src} "
            f"(txt={len(txt_stems)}, spans={len(span_stems)})."
        )
    shutil.copytree(i18n_src, share / "i18n")

    shutil.copytree(sidecar_root, share / "markov", symlinks=True)
    (share / "browser-engine").mkdir(parents=True, exist_ok=True)
    shutil.copytree(engine_bundle, share / "browser-engine/OpenCode Browser Engine", symlinks=True)

    # Ship an AppArmor 4.0 userns profile for Ubuntu 24.04+ so Chromium's Linux sandbox works.
    apparmor_profile = share / "apparmor-profile"
    apparmor_profile.write_text(
        "abi <abi/4.0>,\n"
        "include <tunables/global>\n\n"
        'profile markovstudio-browser-engine "/usr/share/markovstudio/browser-engine/OpenCode Browser Engine/opencode-browser-engine{,-helper}" flags=(unconfined) {\n'
        "  userns,\n"
        "  include if exists <local/markovstudio-browser-engine>\n"
        "}\n",
        encoding="utf-8",
        newline="\n",
    )

    icon_assets = desktop / "apps/desktop/assets/icon-prod"
    for size in (16, 22, 24, 32, 48, 64, 128, 256):
        src_icon = icon_assets / "linux" / f"{size}.png"
        if src_icon.is_file():
            dst = usr / f"share/icons/hicolor/{size}x{size}/apps/{slug}.png"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_icon, dst)
    art_512 = icon_assets / "art-512.png"
    if art_512.is_file():
        dst_512 = usr / f"share/icons/hicolor/512x512/apps/{slug}.png"
        dst_512.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(art_512, dst_512)

    desktop_file = usr / f"share/applications/{bundle_id}.desktop"
    desktop_file.parent.mkdir(parents=True, exist_ok=True)
    desktop_file.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=MarkovStudio\n"
        f"Exec=/usr/bin/{slug} %u\n"
        f"Icon={slug}\n"
        f"StartupWMClass={bundle_id}\n"
        "Categories=Science;Development;\n"
        "Terminal=false\n"
        "MimeType=x-scheme-handler/markovstudio;\n",
        encoding="utf-8",
        newline="\n",
    )

    doc_dir = usr / f"share/doc/{slug}"
    doc_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "LICENSE", doc_dir / "MARKOV-LICENSE")
    shutil.copyfile(ROOT / "desktop/UPSTREAM-LICENSE", doc_dir / "OPENCODE-LICENSE")

    engine_binary = verify_browser_engine_bundle(
        share / "browser-engine/OpenCode Browser Engine", "linux-x64"
    )
    staged_core = share / "markov/markov-core"
    if verify:
        verify_packaged_smoke(
            desktop_bin=staged_bin,
            cli_bin=staged_cli,
            markov_core_bin=staged_core,
            browser_engine_bundle=share / "browser-engine/OpenCode Browser Engine",
            target_platform="linux-x64",
            studio_semver=studio_semver,
            upstream_version=upstream_version,
            channel=channel,
        )

    stage_manifest = write_build_manifest(
        pin=pin,
        markov_ver=markov_ver,
        target_platform="linux-x64",
        channel=channel,
        profile=profile,
        cli_binary=staged_cli,
        sidecar_binary=staged_core,
        engine_binary=engine_binary,
    )
    (share / "markovstudio-build.json").write_text(
        json.dumps(stage_manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    for dirpath, _, _ in os.walk(usr):
        Path(dirpath).chmod(0o755)

    stem = f"MarkovStudio-{npm_semver(markov_ver)}-linux-x64"
    zst_level = 19 if profile == "release" else 3
    emitted: list[Path] = []

    if "tar.zst" in targets:
        tar_zst = output / f"{stem}.tar.zst"
        create_tar_zst(usr, ["bin", "share"], tar_zst, level=zst_level)
        emitted.append(tar_zst)

    if "AppImage" in targets:
        mksquashfs = shutil.which("mksquashfs")
        if not mksquashfs:
            raise RuntimeError("`mksquashfs` (squashfs-tools) is required to build AppImage.")
        appdir = work / "AppDir"
        shutil.copytree(usr, appdir / "usr", symlinks=True)
        app_desktop = appdir / f"usr/share/applications/{bundle_id}.desktop"
        app_desktop.write_text(
            desktop_file.read_text(encoding="utf-8").replace(
                f"Exec=/usr/bin/{slug} ", f"Exec={slug} "
            ),
            encoding="utf-8",
            newline="\n",
        )
        os.symlink(f"usr/bin/{slug}", appdir / "AppRun")
        if (appdir / f"usr/share/icons/hicolor/512x512/apps/{slug}.png").is_file():
            os.symlink(f"usr/share/icons/hicolor/512x512/apps/{slug}.png", appdir / f"{slug}.png")
            os.symlink(f"usr/share/icons/hicolor/512x512/apps/{slug}.png", appdir / ".DirIcon")
        os.symlink(f"usr/share/applications/{bundle_id}.desktop", appdir / f"{bundle_id}.desktop")

        runtime_bin = fetch_appimage_runtime(work / "appimage-runtime")
        squashfs = work / "app.squashfs"
        run(
            [
                mksquashfs,
                str(appdir),
                str(squashfs),
                "-root-owned",
                "-no-xattrs",
                "-noappend",
                "-comp",
                "zstd",
                "-Xcompression-level",
                str(zst_level),
                "-no-progress",
            ],
            work,
        )
        appimage = output / f"{stem}.AppImage"
        with appimage.open("wb") as out_fh:
            out_fh.write(runtime_bin.read_bytes())
            with squashfs.open("rb") as sq_fh:
                shutil.copyfileobj(sq_fh, out_fh)
        appimage.chmod(appimage.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        if verify:
            ver_out = subprocess.check_output(
                [str(appimage), "--appimage-extract-and-run", "--version"],
                cwd=work,
                text=True,
                timeout=60,
            ).strip()
            expected = f"opencode-rune {studio_semver} ({channel})"
            if ver_out != expected:
                raise RuntimeError(f"AppImage reported {ver_out!r}; expected {expected!r}.")
        emitted.append(appimage)

    if "deb" in targets:
        dpkg_deb = shutil.which("dpkg-deb")
        if not dpkg_deb:
            raise RuntimeError("`dpkg-deb` is required to build the .deb package.")
        deb_root = work / "deb-root"
        shutil.copytree(usr, deb_root / "usr", symlinks=True)
        debian = deb_root / "DEBIAN"
        debian.mkdir(mode=0o755)
        deb_ver = npm_semver(markov_ver).replace("-", "~")
        (debian / "control").write_text(
            f"Package: {slug}\n"
            f"Version: {deb_ver}\n"
            "Architecture: amd64\n"
            "Maintainer: MarkovStudio Contributors\n"
            "Depends: libc6, libgcc-s1, libstdc++6, libasound2t64 | libasound2, libfontconfig1, "
            "libxkbcommon0, libwayland-client0, libx11-6, libnss3, libnspr4, "
            "libatk1.0-0t64 | libatk1.0-0, libatk-bridge2.0-0t64 | libatk-bridge2.0-0, "
            "libcups2t64 | libcups2, libdrm2, libdbus-1-3, libxcomposite1, libxdamage1, "
            "libxfixes3, libxrandr2, libgbm1, libpango-1.0-0, libcairo2\n"
            "Description: MarkovStudio native research desktop client\n",
            encoding="utf-8",
            newline="\n",
        )
        postinst = debian / "postinst"
        postinst.write_text(
            "#!/bin/sh\n"
            "set -e\n"
            'if [ "${1:-}" = "configure" ]; then\n'
            f"  SRC=/usr/share/{slug}/apparmor-profile\n"
            "  DST=/etc/apparmor.d/markovstudio-browser-engine\n"
            '  if [ -f "$SRC" ] && command -v apparmor_status >/dev/null 2>&1 && apparmor_status --enabled >/dev/null 2>&1; then\n'
            '    if command -v apparmor_parser >/dev/null 2>&1 && apparmor_parser --skip-kernel-load --debug "$SRC" >/dev/null 2>&1; then\n'
            '      install -Dm644 "$SRC" "$DST"\n'
            "      if ! { [ -x /usr/bin/ischroot ] && /usr/bin/ischroot; }; then\n"
            '        apparmor_parser --replace --write-cache --skip-read-cache "$DST" || true\n'
            "      fi\n"
            "    fi\n"
            "  fi\n"
            "  if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications || true; fi\n"
            "  if [ -d /usr/share/icons/hicolor ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then\n"
            "    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true\n"
            "  fi\n"
            "fi\n",
            encoding="utf-8",
            newline="\n",
        )
        postinst.chmod(0o755)
        postrm = debian / "postrm"
        postrm.write_text(
            "#!/bin/sh\n"
            "set -e\n"
            'if [ "${1:-}" = "remove" ] || [ "${1:-}" = "purge" ]; then\n'
            "  DST=/etc/apparmor.d/markovstudio-browser-engine\n"
            '  if [ -f "$DST" ]; then\n'
            "    if command -v apparmor_parser >/dev/null 2>&1 && ! { [ -x /usr/bin/ischroot ] && /usr/bin/ischroot; }; then\n"
            '      apparmor_parser --remove "$DST" >/dev/null 2>&1 || true\n'
            "    fi\n"
            '    rm -f "$DST"\n'
            "  fi\n"
            "  if command -v update-desktop-database >/dev/null 2>&1; then update-desktop-database -q /usr/share/applications || true; fi\n"
            "  if [ -d /usr/share/icons/hicolor ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then\n"
            "    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true\n"
            "  fi\n"
            "fi\n",
            encoding="utf-8",
            newline="\n",
        )
        postrm.chmod(0o755)
        deb_path = output / f"{stem}.deb"
        run([dpkg_deb, "--root-owner-group", "-Zxz", "-b", str(deb_root), str(deb_path)], work)
        emitted.append(deb_path)

    return emitted, stage_manifest


def _sign_macos_nested_binaries(app_bundle: Path, entitlements: Path, work: Path) -> None:
    """Ad-hoc sign nested CEF/helper/sidecar Mach-O binaries inside-out before sealing the app."""
    browser_app = app_bundle / "Contents/Frameworks/OpenCode Browser Engine.app"
    cef_fw = browser_app / "Contents/Frameworks/Chromium Embedded Framework.framework"
    if cef_fw.is_dir():
        for file_path in sorted(cef_fw.rglob("*")):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            if file_path.name == "Chromium Embedded Framework":
                continue
            info = subprocess.check_output(["file", "-b", str(file_path)], text=True)
            if "Mach-O" in info:
                cmd = ["codesign", "--force", "--sign", "-"]
                if "executable" in info:
                    cmd.extend(["--entitlements", str(entitlements)])
                cmd.append(str(file_path))
                run(cmd, work)
        run(["codesign", "--force", "--sign", "-", str(cef_fw)], work)

    if browser_app.is_dir():
        for helper_app in sorted((browser_app / "Contents/Frameworks").glob("*.app")):
            run(
                [
                    "codesign",
                    "--force",
                    "--sign",
                    "-",
                    "--entitlements",
                    str(entitlements),
                    str(helper_app),
                ],
                work,
            )
        run(
            [
                "codesign",
                "--force",
                "--sign",
                "-",
                "--entitlements",
                str(entitlements),
                str(browser_app),
            ],
            work,
        )

    markov_dir = app_bundle / "Contents/Resources/markov"
    if markov_dir.is_dir():
        for file_path in sorted(markov_dir.rglob("*")):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            info = subprocess.check_output(["file", "-b", str(file_path)], text=True)
            if "Mach-O" in info:
                run(["codesign", "--force", "--sign", "-", str(file_path)], work)

    cli_path = app_bundle / "Contents/Resources/opencode-cli"
    if cli_path.is_file():
        run(["codesign", "--force", "--sign", "-", str(cli_path)], work)


def _seal_and_verify_macos_app(app_bundle: Path, work: Path) -> None:
    """Sign the outer MarkovStudio.app bundle after all resources are final and verify strictly."""
    run(["codesign", "--force", "--sign", "-", str(app_bundle)], work)
    run(["codesign", "--verify", "--deep", "--strict", str(app_bundle)], work)


def _brand_macos_info_plist(
    plist_path: Path, markov_ver: str, *, stamp_version: bool = True
) -> None:
    """Stamp MarkovStudio's version, copyright, and TCC usage descriptions in Info.plist."""
    with plist_path.open("rb") as fh:
        plist = plistlib.load(fh)
    if stamp_version:
        semver = npm_semver(markov_ver)
        plist["CFBundleShortVersionString"] = semver
        core = semver.split("-", 1)[0].split(".")
        if len(core) == 3 and all(part.isdigit() for part in core):
            plist["CFBundleVersion"] = str(int(core[0]) * 10000 + int(core[1]) * 100 + int(core[2]))
        plist["NSHumanReadableCopyright"] = (
            "Copyright © MarkovStudio Contributors (includes OpenCode, MIT)"
        )
    for key, value in list(plist.items()):
        if key.startswith("NS") and key.endswith("UsageDescription") and isinstance(value, str):
            updated = value
            for needle in ("OpenCode (Rune) Beta", "OpenCode Dev", "OpenCode"):
                updated = updated.replace(needle, "MarkovStudio")
            plist[key] = updated
    with plist_path.open("wb") as fh:
        plistlib.dump(plist, fh, fmt=plistlib.FMT_XML)


def package_macos(
    *,
    desktop: Path,
    work: Path,
    output: Path,
    target_dir: Path,
    pin: dict,
    markov_ver: str,
    channel: str,
    profile: str,
    targets: list[str],
    cli_binary: Path,
    sidecar_root: Path,
    engine_bundle: Path,
    verify: bool,
) -> tuple[list[Path], dict]:
    if profile == "dev":
        raise RuntimeError(
            "macOS packaging uses build-app.sh and supports --profile release or release-thin (not dev)."
        )
    upstream_version = pin["sdk_version"]
    studio_semver = npm_semver(markov_ver)
    app_out = work / "macos-app"
    app_out.mkdir(parents=True, exist_ok=True)
    prod_icon = desktop / "apps/desktop/assets/icon-prod/icon.icns"
    build_env = {
        **os.environ,
        "CARGO_TARGET_DIR": str(target_dir),
        "OPENCODE_RUNE_VERSION": studio_semver,
        "OPENCODE_RUNE_BUILD_CHANNEL": channel,
        "OPENCODE_RUNE_PACKAGED": "1",
        "OPENCODE_RUNE_APP_NAME": "MarkovStudio",
        "OPENCODE_RUNE_EXECUTABLE": "MarkovStudio",
        "OPENCODE_RUNE_WINDOW_TITLE": "MarkovStudio",
        "OPENCODE_RUNE_BUNDLE_ID": "org.markovstudio.desktop",
        "OPENCODE_RUNE_URL_SCHEME": "markovstudio",
        "OPENCODE_RUNE_ICON": str(prod_icon),
        "OPENCODE_RUNE_TARGET": "x86_64-apple-darwin",
        "OPENCODE_RUNE_PROFILE": profile,
        "OPENCODE_RUNE_PGO_USE": "0",
        "OPENCODE_RUNE_LAYERS": "0",
        "OPENCODE_RUNE_SQUIRREL_BRIDGE": "0",
        "OPENCODE_RUNE_LEGACY_MACOS_TRAMPOLINE": "0",
        "OPENCODE_RUNE_CLI_BIN": str(cli_binary),
        "OPENCODE_CLI_VERSION": upstream_version,
        "OPENCODE_ENGINE_VERSION": upstream_version,
        "OPENCODE_RUNE_BUNDLE_CLI": "1",
        "MARKOV_STUDIO_VERSION": studio_semver,
    }
    run(
        ["bash", str(desktop / "apps/desktop/scripts/build-app.sh"), str(app_out)],
        desktop,
        build_env,
    )

    app_bundle = app_out / "MarkovStudio.app"
    if not app_bundle.is_dir():
        apps = sorted(app_out.glob("*.app"))
        if len(apps) != 1:
            raise RuntimeError(f"Expected one macOS .app bundle in {app_out}, found: {apps}")
        apps[0].rename(app_bundle)

    resources = app_bundle / "Contents/Resources"
    frameworks = app_bundle / "Contents/Frameworks"
    frameworks.mkdir(parents=True, exist_ok=True)
    shutil.copytree(sidecar_root, resources / "markov", symlinks=True)
    # Place OpenCode Browser Engine.app inside Contents/Frameworks/ (discovered by bundled.rs:53)
    # so codesign treats nested Mach-O code cleanly outside Contents/Resources/.
    shutil.copytree(engine_bundle, frameworks / "OpenCode Browser Engine.app", symlinks=True)
    shutil.copyfile(ROOT / "LICENSE", resources / "MARKOV-LICENSE")
    shutil.copyfile(ROOT / "desktop/UPSTREAM-LICENSE", resources / "OPENCODE-LICENSE")

    _brand_macos_info_plist(app_bundle / "Contents/Info.plist", markov_ver)
    engine_plist = frameworks / "OpenCode Browser Engine.app/Contents/Info.plist"
    if engine_plist.is_file():
        _brand_macos_info_plist(engine_plist, markov_ver, stamp_version=False)

    engine_binary = verify_browser_engine_bundle(
        frameworks / "OpenCode Browser Engine.app", "macos-x64"
    )
    staged_cli = resources / "opencode-cli"
    staged_core = resources / "markov/markov-core"
    staged_bin = app_bundle / "Contents/MacOS/MarkovStudio"

    # Sign all nested Mach-O binaries BEFORE computing SHA-256 hashes for markovstudio-build.json,
    # then seal and strictly verify the outer MarkovStudio.app bundle.
    entitlements = desktop / "apps/browser-engine/entitlements.plist"
    _sign_macos_nested_binaries(app_bundle, entitlements, work)

    stage_manifest = write_build_manifest(
        pin=pin,
        markov_ver=markov_ver,
        target_platform="macos-x64",
        channel=channel,
        profile=profile,
        cli_binary=staged_cli,
        sidecar_binary=staged_core,
        engine_binary=engine_binary,
    )
    (resources / "markovstudio-build.json").write_text(
        json.dumps(stage_manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    _seal_and_verify_macos_app(app_bundle, work)
    if verify:
        verify_packaged_smoke(
            desktop_bin=staged_bin,
            cli_bin=staged_cli,
            markov_core_bin=staged_core,
            browser_engine_bundle=frameworks / "OpenCode Browser Engine.app",
            target_platform="macos-x64",
            studio_semver=studio_semver,
            upstream_version=upstream_version,
            channel=channel,
        )

    stem = f"MarkovStudio-{npm_semver(markov_ver)}-macos-x64"
    zst_level = 19 if profile == "release" else 3
    emitted: list[Path] = []

    if "tar.zst" in targets:
        tar_zst = output / f"{stem}.tar.zst"
        create_tar_zst(app_out, ["MarkovStudio.app"], tar_zst, level=zst_level)
        emitted.append(tar_zst)

    if "dmg" in targets:
        dmg_stage = work / "dmg-stage"
        dmg_stage.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_bundle, dmg_stage / "MarkovStudio.app", symlinks=True)
        os.symlink("/Applications", dmg_stage / "Applications")
        dmg_path = output / f"{stem}.dmg"
        # Retry `hdiutil create` because macOS Spotlight (`mds` / `diskimages-help`) on hosted
        # runners intermittently returns "Resource busy" when detaching the temporary volume.
        last_err: Exception | None = None
        for attempt in range(1, 6):
            dmg_path.unlink(missing_ok=True)
            subprocess.run(
                ["hdiutil", "detach", "/Volumes/MarkovStudio", "-force"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            try:
                run(
                    [
                        "hdiutil",
                        "create",
                        "-volname",
                        "MarkovStudio",
                        "-srcfolder",
                        str(dmg_stage),
                        "-ov",
                        "-fs",
                        "HFS+",
                        "-format",
                        "UDZO",
                        str(dmg_path),
                    ],
                    work,
                )
                last_err = None
                break
            except subprocess.CalledProcessError as err:
                last_err = err
                if attempt < 5:
                    time.sleep(attempt * 3)
        if last_err is not None:
            raise last_err
        emitted.append(dmg_path)

    return emitted, stage_manifest


def build(
    source: Path,
    output: Path,
    *,
    pin_path: Path = DEFAULT_RUNE_PIN,
    targets: list[str] | None = None,
    profile: str = "release-thin",
    channel: str = "local",
    browser_engine_dir: Path | None = None,
    cli_bin: Path | None = None,
    verify: bool = True,
) -> list[Path]:
    target_platform = rune_host_target()
    chosen_targets = resolve_targets(target_platform, targets)
    pin = load_pin(pin_path)
    if pin.get("desktop_runtime") != "rune":
        raise RuntimeError(f"{pin_path} is not a Rune upstream pin.")
    markov_ver = studio_version()

    output.mkdir(parents=True, exist_ok=True)
    work = Path(
        tempfile.mkdtemp(
            prefix=f"markov-rune-{target_platform}-",
            dir="/tmp/opencode" if Path("/tmp/opencode").is_dir() else None,
        )
    )
    try:
        prepare(source, download_cli=False, pin_path=pin_path)
        desktop = source / "packages/desktop"
        target_dir = Path(os.environ.get("CARGO_TARGET_DIR") or (work / "cargo-target")).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)

        web_dist = build_web_dist()
        sidecar_root = build_markov_core(work, web_dist, target_platform)
        resolved_cli = (
            cli_bin.resolve()
            if cli_bin is not None
            else build_patched_cli(source, pin, target_platform)
        )
        if not resolved_cli.is_file():
            raise RuntimeError(f"Patched CLI binary does not exist: {resolved_cli}")

        if browser_engine_dir is not None:
            engine_bundle = browser_engine_dir.resolve()
            verify_browser_engine_bundle(engine_bundle, target_platform)
        else:
            cef_target = Path(
                os.environ.get("MARKOV_CEF_TARGET_DIR") or (work / "cef-target")
            ).resolve()
            cef_target.mkdir(parents=True, exist_ok=True)
            engine_bundle = build_browser_engine(desktop, work, cef_target, target_platform)

        common = dict(
            desktop=desktop,
            work=work,
            output=output,
            target_dir=target_dir,
            pin=pin,
            markov_ver=markov_ver,
            channel=channel,
            profile=profile,
            targets=chosen_targets,
            cli_binary=resolved_cli,
            sidecar_root=sidecar_root,
            engine_bundle=engine_bundle,
            verify=verify,
        )
        if target_platform == "windows-x64":
            emitted, stage_manifest = package_windows(**common)
        elif target_platform == "linux-x64":
            emitted, stage_manifest = package_linux(**common)
        elif target_platform == "macos-x64":
            emitted, stage_manifest = package_macos(**common)
        else:
            raise RuntimeError(f"Unsupported target platform: {target_platform}")

        artifacts_meta: dict[str, dict[str, str | int]] = {}
        for artifact in emitted:
            digest = write_sha256(artifact)
            artifacts_meta[artifact.name] = {
                "sha256": digest,
                "bytes": artifact.stat().st_size,
            }

        manifest = {**stage_manifest, "artifacts": artifacts_meta}
        (output / "build.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        print(json.dumps({"platform": target_platform, "artifacts": artifacts_meta}, indent=2))
        return emitted
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".markov/releases/rune")
    parser.add_argument("--pin", type=Path, default=DEFAULT_RUNE_PIN)
    parser.add_argument(
        "--target",
        action="append",
        dest="targets",
        help="Repeatable output target (Windows: setup.exe, tar.zst; Linux: tar.zst, AppImage, deb; macOS: dmg, tar.zst). ZIP is disabled.",
    )
    parser.add_argument(
        "--profile",
        choices=("release", "release-thin", "dev"),
        default="release-thin",
    )
    parser.add_argument(
        "--channel",
        choices=("local", "dev", "beta", "stable"),
        default="local",
    )
    parser.add_argument(
        "--browser-engine-dir",
        type=Path,
        default=None,
        help="Reuse a prebuilt OpenCode Browser Engine bundle directory instead of compiling CEF.",
    )
    parser.add_argument(
        "--cli-bin",
        type=Path,
        default=None,
        help="Reuse a prebuilt patched opencode CLI binary instead of compiling with Bun.",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Skip packaged smoke checks (not recommended for release builds).",
    )
    args = parser.parse_args()
    build(
        args.source.resolve(),
        args.output.resolve(),
        pin_path=args.pin,
        targets=args.targets,
        profile=args.profile,
        channel=args.channel,
        browser_engine_dir=args.browser_engine_dir,
        cli_bin=args.cli_bin,
        verify=not args.skip_smoke,
    )


if __name__ == "__main__":
    main()
