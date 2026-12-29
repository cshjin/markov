"""Tests for MarkovStudio zero-ZIP one-line installers (install.sh and install.ps1)."""

from __future__ import annotations

import hashlib
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
INSTALL_SH = ROOT / "scripts/install.sh"
INSTALL_PS1 = ROOT / "scripts/install.ps1"
HAS_SH = shutil.which("sh") is not None
IS_LINUX_X64 = sys.platform == "linux" and platform.machine().casefold() in {"x86_64", "amd64"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.skipif(not HAS_SH, reason="requires POSIX sh")
def test_install_sh_passes_posix_syntax_check():
    res = subprocess.run(["sh", "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(not IS_LINUX_X64, reason="Linux x64 dry-run check")
@pytest.mark.parametrize(
    ("raw_arg", "expected_tag", "expected_semver"),
    [
        ("v0.2.0a5", "v0.2.0a5", "0.2.0-alpha.5"),
        ("0.2.0a5", "v0.2.0a5", "0.2.0-alpha.5"),
        ("v0.2.0a5-preview.1", "v0.2.0a5-preview.1", "0.2.0-alpha.5"),
        ("v0.2.0b2", "v0.2.0b2", "0.2.0-beta.2"),
        ("v0.2.0rc1-preview.3", "v0.2.0rc1-preview.3", "0.2.0-rc.1"),
        ("v0.2.0-alpha.5", "v0.2.0-alpha.5", "0.2.0-alpha.5"),
        ("v0.2.0-Alpha.5", "v0.2.0-Alpha.5", "0.2.0-alpha.5"),
        ("v0.2.0", "v0.2.0", "0.2.0"),
        ("0.2.0", "v0.2.0", "0.2.0"),
        ("v0.2.0-preview.1", "v0.2.0-preview.1", "0.2.0"),
    ],
)
def test_install_sh_dry_run_normalizes_pep440_and_channel_tags(
    raw_arg, expected_tag, expected_semver
):
    native = subprocess.run(
        ["sh", str(INSTALL_SH), "--version", raw_arg, "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "platform=linux-x64" in native.stdout
    assert f"tag={expected_tag}" in native.stdout
    assert f"version={expected_semver}" in native.stdout
    assert (
        f"https://github.com/cshjin/markov/releases/download/{expected_tag}/MarkovStudio-{expected_semver}-linux-x64.tar.zst"
        in native.stdout
    )
    assert ".zip" not in native.stdout


@pytest.mark.skipif(not IS_LINUX_X64, reason="Linux x64 dry-run check")
def test_install_sh_dry_run_rejects_unsafe_urls_tags_and_repos():
    for args, expected_err in [
        (
            ["--version", "v0.2.0a5", "--base-url", "http://insecure.example"],
            "https:// or file://",
        ),
        (
            ["--version", "v0.2.0a5", "--base-url", "file://evil-host/share"],
            "remote file:// hosts",
        ),
        (["--version", "../escape"], "invalid --version"),
        (["--version", "v0.2.0a5", "--repo", "../evil/repo"], "invalid --repo"),
    ]:
        bad = subprocess.run(
            ["sh", str(INSTALL_SH), *args, "--dry-run"],
            capture_output=True,
            text=True,
        )
        assert bad.returncode != 0
        assert expected_err in bad.stderr


@pytest.mark.skipif(
    not IS_LINUX_X64 or shutil.which("zstd") is None,
    reason="requires Linux x64 with zstd CLI",
)
def test_install_sh_end_to_end_native_tar_zst_spaces_and_sha256_fail_closed(tmp_path):
    semver = "0.2.0-alpha.5"
    pep440_tag = "v0.2.0a5"
    repo_dir = tmp_path / "release"
    repo_dir.mkdir()
    stage = tmp_path / "stage"
    (stage / "bin").mkdir(parents=True)
    (stage / "share/markovstudio").mkdir(parents=True)
    (stage / "share/applications").mkdir(parents=True)
    (stage / "share/icons/hicolor/512x512/apps").mkdir(parents=True)

    exe = stage / "bin/markovstudio"
    exe.write_text('#!/bin/sh\necho "opencode-rune 0.2.0-alpha.5 (local)"\n', encoding="utf-8")
    exe.chmod(0o755)
    (stage / "share/markovstudio/marker.txt").write_text("v1\n", encoding="utf-8")
    (stage / "share/icons/hicolor/512x512/apps/markovstudio.png").write_bytes(b"\x89PNG\r\n")
    (stage / "share/applications/org.markovstudio.desktop.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=MarkovStudio\nExec=/usr/bin/markovstudio %u\n",
        encoding="utf-8",
    )

    asset = repo_dir / f"MarkovStudio-{semver}-linux-x64.tar.zst"
    subprocess.run(
        ["sh", "-c", f'tar -C "{stage}" -cf - bin share | zstd -q -o "{asset}"'],
        check=True,
    )
    digest = sha256_bytes(asset.read_bytes())
    (repo_dir / f"{asset.name}.sha256").write_text(
        f"{digest}  {asset.name}\n", encoding="utf-8", newline="\n"
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    # Path with spaces, `&`, `%`, and `\n` literal (plus trailing `/`) verifies awk ENVIRON quoting
    # without sed or `awk -v` escape injection, `%` -> `%%` escaping, and trailing-slash handling.
    install_dir = fake_home / r"My Apps & 100%\nStudio"
    env = {
        "HOME": str(fake_home),
        "XDG_DATA_HOME": str(fake_home / ".local/share"),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    res = subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            pep440_tag,
            "--install-dir",
            f"{install_dir}/",
            "--base-url",
            f"file://{repo_dir}",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Verified SHA-256 checksum" in res.stdout

    # Re-installing with a trailing `/` upgrades cleanly without nesting `.prev` inside TARGET_DIR.
    subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            pep440_tag,
            "--install-dir",
            f"{install_dir}/",
            "--base-url",
            f"file://{repo_dir}",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    installed_link = fake_home / ".local/bin/markovstudio"
    assert installed_link.is_symlink()
    ver_out = subprocess.check_output([str(installed_link), "--version"], text=True).strip()
    assert ver_out == "opencode-rune 0.2.0-alpha.5 (local)"

    desktop_entry = (
        fake_home / ".local/share/applications/org.markovstudio.desktop.desktop"
    ).read_text(encoding="utf-8")
    expected_exec = str(install_dir / "bin/markovstudio").replace("%", "%%").replace("\\", "\\\\")
    assert f'Exec="{expected_exec}" %u' in desktop_entry
    assert len(desktop_entry.splitlines()) == 4
    assert (fake_home / ".local/share/icons/hicolor/512x512/apps/markovstudio.png").is_file()

    # Checksum sidecar naming a different file must fail closed.
    (repo_dir / f"{asset.name}.sha256").write_text(
        f"{digest}  other-file.tar.zst\n", encoding="utf-8", newline="\n"
    )
    wrong_name = subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            pep440_tag,
            "--install-dir",
            str(install_dir),
            "--base-url",
            f"file://{repo_dir}",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert wrong_name.returncode != 0
    assert "filename mismatch" in wrong_name.stderr

    # Tampered SHA-256 must fail closed without clobbering the existing installation.
    (repo_dir / f"{asset.name}.sha256").write_text(
        f"{'0' * 64}  {asset.name}\n", encoding="utf-8", newline="\n"
    )
    failed = subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            pep440_tag,
            "--install-dir",
            str(install_dir),
            "--base-url",
            f"file://{repo_dir}",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert failed.returncode != 0
    assert "SHA-256 mismatch" in failed.stderr
    assert (install_dir / "share/markovstudio/marker.txt").read_text() == "v1\n"


@pytest.mark.skipif(not IS_LINUX_X64, reason="requires Linux x64")
def test_install_sh_end_to_end_appimage_with_channel_tag_and_percent_encoded_file_uri(tmp_path):
    semver = "0.2.0-alpha.5"
    repo_dir = tmp_path / "my release dir"
    repo_dir.mkdir()
    appimage = repo_dir / f"MarkovStudio-{semver}-linux-x64.AppImage"
    appimage.write_text('#!/bin/sh\necho "appimage-ok"\n', encoding="utf-8")
    (repo_dir / f"{appimage.name}.sha256").write_text(
        f"{sha256_bytes(appimage.read_bytes())}  {appimage.name}\n",
        encoding="utf-8",
        newline="\n",
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    encoded_uri = "file://localhost" + str(repo_dir).replace(" ", "%20")
    subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            "v0.2.0a5-preview.1",
            "--method",
            "appimage",
            "--base-url",
            encoded_uri,
            "--bin-dir",
            str(fake_home / "bin"),
        ],
        env={"HOME": str(fake_home), "PATH": "/usr/local/bin:/usr/bin:/bin"},
        check=True,
    )
    installed = fake_home / "bin/markovstudio"
    assert installed.is_file() and not installed.is_symlink()
    assert subprocess.check_output([str(installed)], text=True).strip() == "appimage-ok"


@pytest.mark.skipif(
    not IS_LINUX_X64 or shutil.which("zstd") is None,
    reason="requires Linux x64 with zstd CLI",
)
def test_install_sh_macos_app_install_and_stock_bsdtar_fallback_branch(tmp_path):
    """Exercise install.sh's macOS x64 .app installation and stock-macOS tar fallback via shims."""
    semver = "0.2.0-alpha.5"
    repo_dir = tmp_path / "release"
    repo_dir.mkdir()
    stage = tmp_path / "stage"
    app_exe = stage / "MarkovStudio.app/Contents/MacOS/MarkovStudio"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_text('#!/bin/sh\necho "opencode-rune 0.2.0-alpha.5 (stable)"\n', encoding="utf-8")
    app_exe.chmod(0o755)
    asset = repo_dir / f"MarkovStudio-{semver}-macos-x64.tar.zst"
    subprocess.run(
        ["sh", "-c", f'tar -C "{stage}" -cf - MarkovStudio.app | zstd -q -o "{asset}"'],
        check=True,
    )
    (repo_dir / f"{asset.name}.sha256").write_text(
        f"{sha256_bytes(asset.read_bytes())}  {asset.name}\n", encoding="utf-8", newline="\n"
    )

    # Shim PATH without `zstd`, with `uname` returning Darwin/x86_64 and `tar` behaving like stock
    # macOS bsdtar (`--help` omits `--zstd`, `-o -xf` transparently unpacks .tar.zst).
    shim_bin = tmp_path / "shim-bin"
    shim_bin.mkdir()
    real_zstd = shutil.which("zstd")
    real_tar = shutil.which("tar")
    assert real_zstd and real_tar
    uname_shim = shim_bin / "uname"
    uname_shim.write_text(
        '#!/bin/sh\nif [ "$1" = "-s" ]; then echo Darwin; else echo x86_64; fi\n',
        encoding="utf-8",
    )
    uname_shim.chmod(0o755)
    tar_shim = shim_bin / "tar"
    tar_shim.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--help" ]; then echo "bsdtar"; exit 0; fi\n'
        'if [ "$1" = "--version" ]; then echo "bsdtar 3.5.3"; exit 0; fi\n'
        'archive=""; dest=""\n'
        "while [ $# -gt 0 ]; do\n"
        '  case "$1" in\n'
        '    -xf) archive="$2"; shift 2 ;;\n'
        '    -C) dest="$2"; shift 2 ;;\n'
        "    *) shift ;;\n"
        "  esac\n"
        "done\n"
        f'"{real_zstd}" -dc "$archive" | "{real_tar}" -xf - -C "$dest"\n',
        encoding="utf-8",
    )
    tar_shim.chmod(0o755)
    for cmd in (
        "awk",
        "basename",
        "chmod",
        "cp",
        "dirname",
        "grep",
        "ln",
        "mkdir",
        "mktemp",
        "mv",
        "rm",
        "sha256sum",
        "tr",
    ):
        found = shutil.which(cmd)
        if found:
            (shim_bin / cmd).symlink_to(found)

    fake_home = tmp_path / "mac-home"
    fake_home.mkdir()
    apps_dir = fake_home / "Applications"
    bin_dir = fake_home / ".local/bin"
    real_sh = shutil.which("sh")
    assert real_sh
    for _ in range(2):
        # Run twice to cover both fresh install and atomic upgrade over existing MarkovStudio.app.
        subprocess.run(
            [
                real_sh,
                str(INSTALL_SH),
                "--version",
                "0.2.0a5",
                "--install-dir",
                f"{apps_dir}/",
                "--bin-dir",
                f"{bin_dir}/",
                "--base-url",
                f"file://{repo_dir}",
            ],
            env={"HOME": str(fake_home), "PATH": str(shim_bin)},
            check=True,
        )
    installed = bin_dir / "markovstudio"
    assert installed.is_symlink()
    assert (apps_dir / "MarkovStudio.app/Contents/MacOS/MarkovStudio").is_file()
    assert subprocess.check_output([str(installed), "--version"], text=True).strip() == (
        "opencode-rune 0.2.0-alpha.5 (stable)"
    )


def test_install_ps1_enforces_windows_x64_tls_sha256_tag_normalization_and_silent_setup():
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "-bor [Net.SecurityProtocolType]::Tls12" in text
    assert "Tls13" in text
    assert "AllowAutoRedirect = $false" in text
    assert "Invoke-StrictHttpsRequest" in text
    assert "Refusing non-HTTPS URL or redirect hop" in text
    assert "Remote UNC/SMB file:// hosts are not allowed" in text
    assert "ConvertTo-AssetSemver" in text
    assert "Normalize-Tag" in text
    assert "ToLowerInvariant()" in text
    assert "Format-Win32Arg" in text
    assert "Assert-SafeTag" in text
    assert "$arch -eq 'X64'" in text
    assert "MarkovStudio-$semver-windows-x64-setup.exe" in text
    assert ".zip" not in text.lower()
    assert "Get-FileHash -LiteralPath $setupPath -Algorithm SHA256" in text
    assert "SHA-256 checksum filename mismatch" in text
    assert "SHA-256 mismatch" in text
    assert "'--silent'" in text and "[switch] $Interactive" in text and "$InstallDir" in text
    assert "[switch] $DryRun" in text and "[switch] $NoLaunch" in text and "$BaseUrl" in text

    pwsh = shutil.which("pwsh")
    if pwsh and sys.platform == "win32":
        res = subprocess.run(
            [pwsh, "-NoProfile", "-File", str(INSTALL_PS1), "-Version", "0.2.0a5", "-DryRun"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "tag=v0.2.0a5" in res.stdout
        assert "MarkovStudio-0.2.0-alpha.5-windows-x64-setup.exe" in res.stdout
