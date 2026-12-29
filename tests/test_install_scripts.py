"""Tests for MarkovStudio zero-ZIP one-line installers (install.sh and install.ps1)."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
INSTALL_SH = ROOT / "scripts/install.sh"
INSTALL_PS1 = ROOT / "scripts/install.ps1"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_install_sh_passes_posix_syntax_check():
    res = subprocess.run(["sh", "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="Linux x64 dry-run check")
def test_install_sh_dry_run_resolves_native_and_appimage_and_rejects_http():
    native = subprocess.run(
        ["sh", str(INSTALL_SH), "--version", "v0.2.0-alpha.5", "--dry-run"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "platform=linux-x64" in native.stdout
    assert "MarkovStudio-0.2.0-alpha.5-linux-x64.tar.zst" in native.stdout
    assert ".zip" not in native.stdout

    appimage = subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            "v0.2.0-alpha.5",
            "--method",
            "appimage",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "MarkovStudio-0.2.0-alpha.5-linux-x64.AppImage" in appimage.stdout

    bad = subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            "v0.2.0-alpha.5",
            "--base-url",
            "http://insecure.example",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert "https:// or file://" in bad.stderr


@pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("zstd") is None,
    reason="requires Linux x64 with zstd CLI",
)
def test_install_sh_end_to_end_native_tar_zst_and_sha256_fail_closed(tmp_path):
    ver = "0.2.0-alpha.5"
    repo_dir = tmp_path / "release"
    repo_dir.mkdir()
    stage = tmp_path / "stage"
    (stage / "bin").mkdir(parents=True)
    (stage / "share/markovstudio").mkdir(parents=True)
    (stage / "share/applications").mkdir(parents=True)
    (stage / "share/icons/hicolor/512x512/apps").mkdir(parents=True)

    exe = stage / "bin/markovstudio"
    exe.write_text('#!/bin/sh\necho "opencode-rune 2.6.7 (local)"\n', encoding="utf-8")
    exe.chmod(0o755)
    (stage / "share/markovstudio/marker.txt").write_text("v1\n", encoding="utf-8")
    (stage / "share/icons/hicolor/512x512/apps/markovstudio.png").write_bytes(b"\x89PNG\r\n")
    (stage / "share/applications/org.markovstudio.desktop.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=MarkovStudio\nExec=/usr/bin/markovstudio %u\n",
        encoding="utf-8",
    )

    asset = repo_dir / f"MarkovStudio-{ver}-linux-x64.tar.zst"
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
            f"v{ver}",
            "--base-url",
            f"file://{repo_dir}",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Verified SHA-256 checksum" in res.stdout

    installed_link = fake_home / ".local/bin/markovstudio"
    assert installed_link.is_symlink()
    ver_out = subprocess.check_output([str(installed_link), "--version"], text=True).strip()
    assert ver_out == "opencode-rune 2.6.7 (local)"

    desktop_entry = (
        fake_home / ".local/share/applications/org.markovstudio.desktop.desktop"
    ).read_text(encoding="utf-8")
    assert f"Exec={fake_home / '.local/share/markovstudio-app/bin/markovstudio'} %u" in desktop_entry
    assert (fake_home / ".local/share/icons/hicolor/512x512/apps/markovstudio.png").is_file()

    # Tampered SHA-256 must fail closed without clobbering the existing installation.
    (repo_dir / f"{asset.name}.sha256").write_text(
        f"{'0' * 64}  {asset.name}\n", encoding="utf-8", newline="\n"
    )
    failed = subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            f"v{ver}",
            "--base-url",
            f"file://{repo_dir}",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert failed.returncode != 0
    assert "SHA-256 mismatch" in failed.stderr
    assert (fake_home / ".local/share/markovstudio-app/share/markovstudio/marker.txt").read_text() == "v1\n"


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux x64")
def test_install_sh_end_to_end_appimage_single_file_install(tmp_path):
    ver = "0.2.0-alpha.5"
    repo_dir = tmp_path / "release"
    repo_dir.mkdir()
    appimage = repo_dir / f"MarkovStudio-{ver}-linux-x64.AppImage"
    appimage.write_text('#!/bin/sh\necho "appimage-ok"\n', encoding="utf-8")
    (repo_dir / f"{appimage.name}.sha256").write_text(
        f"{sha256_bytes(appimage.read_bytes())}  {appimage.name}\n",
        encoding="utf-8",
        newline="\n",
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    subprocess.run(
        [
            "sh",
            str(INSTALL_SH),
            "--version",
            f"v{ver}",
            "--method",
            "appimage",
            "--base-url",
            f"file://{repo_dir}",
            "--bin-dir",
            str(fake_home / "bin"),
        ],
        env={"HOME": str(fake_home), "PATH": "/usr/local/bin:/usr/bin:/bin"},
        check=True,
    )
    installed = fake_home / "bin/markovstudio"
    assert installed.is_file() and not installed.is_symlink()
    assert subprocess.check_output([str(installed)], text=True).strip() == "appimage-ok"


def test_install_ps1_enforces_windows_x64_tls12_sha256_and_native_setup_exe_only():
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "SecurityProtocolType]::Tls12" in text
    assert "$arch -eq 'X64'" in text
    assert 'MarkovStudio-$semver-windows-x64-setup.exe' in text
    assert ".zip" not in text.lower()
    assert "Get-FileHash -LiteralPath $setupPath -Algorithm SHA256" in text
    assert "SHA-256 mismatch" in text
    assert "[switch] $DryRun" in text and "[switch] $NoLaunch" in text and "$BaseUrl" in text
