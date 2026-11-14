"""The downstream builder must preserve manual work before applying any overlay."""

import importlib.util
import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def prepared_source(tmp_path, monkeypatch):
    specification = importlib.util.spec_from_file_location(
        "prepare_opencode", Path(__file__).parents[1] / "scripts/prepare_opencode.py"
    )
    assert specification and specification.loader
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    author = tmp_path / "author"
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    (source / "config.ts").write_text('export const name = "upstream"\n')
    (source / "other.txt").write_text("Unrelated source.\n")
    subprocess.run(["git", "-C", str(source), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=Build fixture",
            "-c",
            "user.email=fixture@example.org",
            "commit",
            "-qm",
            "Pinned fixture",
        ],
        check=True,
    )
    native = author / "desktop/src/native"
    native.mkdir(parents=True)
    (native / "bridge.ts").write_text('import { shared } from "./contract.ts"\nexport { shared }\n')
    (native / "contract.ts").write_text("export const shared = 1\n")
    (author / "desktop/packaging.config.ts").write_text("export default {}\n")
    (author / "desktop/upstream.json").write_text(
        json.dumps(
            {
                "commit": module.git(source, "rev-parse", "HEAD"),
                "sdk_version": "2.2.5",
            }
        )
    )
    (author / "desktop/overlay.json").write_text(
        json.dumps(
            [
                {"path": "config.ts", "replacements": [["upstream", "MarkovStudio"]]},
            ]
        )
    )
    monkeypatch.setattr(module, "ROOT", author)
    return module, source, native


@pytest.mark.parametrize("change", ["owned", "unrelated", "staged", "collision"])
def test_preparation_refuses_to_overwrite_work_before_writing_any_other_file(
    prepared_source, change
):
    module, source, native = prepared_source
    if change != "collision":
        module.prepare(source)
    path = source / "other.txt"
    if change in {"owned", "collision"}:
        path = source / "packages/gui-plugins/src/markovstudio/bridge.ts"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Manually edited downstream work.\n")
    if change == "staged":
        subprocess.run(["git", "-C", str(source), "add", "other.txt"], check=True)
    (native / "contract.ts").write_text("export const shared = 2\n")
    before = {
        p.relative_to(source): p.read_bytes()
        for p in source.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }
    with pytest.raises(RuntimeError, match="Preserving|unrelated tracked changes"):
        module.prepare(source)
    after = {
        p.relative_to(source): p.read_bytes()
        for p in source.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }
    assert after == before


def test_repreparation_is_repeatable_and_updates_only_verified_owned_sources(prepared_source):
    module, source, native = prepared_source
    module.prepare(source)
    module.prepare(source)
    assert (source / "config.ts").read_text() == 'export const name = "MarkovStudio"\n'
    target = source / "packages/gui-plugins/src/markovstudio"
    assert (
        target / "bridge.ts"
    ).read_text() == 'import { shared } from "./contract"\nexport { shared }\n'
    (native / "contract.ts").write_text("export const shared = 2\n")
    (native / "bridge.ts").unlink()
    module.prepare(source)
    assert (target / "contract.ts").read_text() == "export const shared = 2\n"
    assert not (target / "bridge.ts").exists()
    assert (source / "other.txt").read_text() == "Unrelated source.\n"


def commit_upstream(module, source, files: dict[str, bytes]) -> str:
    for relative, content in files.items():
        target = source / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    subprocess.run(["git", "-C", str(source), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(source),
            "-c",
            "user.name=Build fixture",
            "-c",
            "user.email=fixture@example.org",
            "commit",
            "-qm",
            "Pinned upstream assets",
        ],
        check=True,
    )
    pin = json.loads((module.ROOT / "desktop/upstream.json").read_text(encoding="utf-8"))
    pin["commit"] = module.git(source, "rev-parse", "HEAD")
    (module.ROOT / "desktop/upstream.json").write_text(json.dumps(pin), encoding="utf-8")
    return pin["commit"]


def test_product_rebrand_skips_excluded_keys_and_pins_its_count(prepared_source):
    module, source, _ = prepared_source
    commit_upstream(
        module,
        source,
        {
            "i18n/en.ts": (
                "export const dict = {\n"
                '  "app.title": "OpenCode",\n'
                '  "provider.name": "OpenCode Console",\n'
                '  "about.trademark":\n'
                '    "OpenCode is a trademark of its owner.",\n'
                '  help: "Ask OpenCode是 the agent, not opencode.json",\n'
                "}\n"
            ).encode()
        },
    )
    rule = {
        "name": "fixture locales",
        "glob": ["i18n/*.ts"],
        "rebrand": {
            "pattern": r"(?<![A-Za-z0-9])OpenCode(?![A-Za-z0-9])(?!\s+(?:Go|Console)\b)",
            "replacement": "MarkovStudio",
            "exclude_keys": r"^about\.",
        },
        "expected": 2,
    }
    overlay = module.ROOT / "desktop/overlay.json"
    overlay.write_text(json.dumps([rule]), encoding="utf-8")
    module.prepare(source)
    assert (source / "i18n/en.ts").read_text(encoding="utf-8") == (
        "export const dict = {\n"
        '  "app.title": "MarkovStudio",\n'
        '  "provider.name": "OpenCode Console",\n'
        '  "about.trademark":\n'
        '    "OpenCode is a trademark of its owner.",\n'
        '  help: "Ask MarkovStudio是 the agent, not opencode.json",\n'
        "}\n"
    )
    overlay.write_text(json.dumps([{**rule, "expected": 3}]), encoding="utf-8")
    with pytest.raises(RuntimeError, match="rebrand count changed"):
        module.prepare(source)


def test_locked_replacements_verify_the_pinned_original_and_restore_it_when_released(
    prepared_source,
):
    module, source, _ = prepared_source
    original = b"\x89PNG upstream mark"
    commit_upstream(module, source, {"icons/icon.png": original})
    replacement = module.ROOT / "desktop/upstream/icons/icon.png"
    replacement.parent.mkdir(parents=True)
    replacement.write_bytes(b"\x89PNG markov mark")
    lock = module.ROOT / "desktop/upstream.lock.json"
    with pytest.raises(RuntimeError, match="must list exactly"):
        module.prepare(source)
    lock.write_text(json.dumps({"icons/icon.png": "0" * 64}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Upstream changed under a downstream replacement"):
        module.prepare(source)
    lock.write_text(
        json.dumps({"icons/icon.png": module.hashlib.sha256(original).hexdigest()}),
        encoding="utf-8",
    )
    module.prepare(source)
    assert (source / "icons/icon.png").read_bytes() == b"\x89PNG markov mark"
    replacement.unlink()
    lock.write_text("{}", encoding="utf-8")
    module.prepare(source)
    assert (source / "icons/icon.png").read_bytes() == original
    assert not module.git(source, "status", "--porcelain", "icons")


@pytest.mark.parametrize("archive_format,filename", [("tar", "opencode"), ("zip", "opencode.exe")])
def test_cli_assets_verify_both_archive_and_executable_before_installing(
    prepared_source, tmp_path, archive_format, filename
):
    module, _, _ = prepared_source
    archive = tmp_path / "release.archive"
    content = b"controlled executable fixture"
    if archive_format == "zip":
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("nested/" + filename, content)
    else:
        with tarfile.open(archive, "w:gz") as bundle:
            entry = tarfile.TarInfo("nested/" + filename)
            entry.size = len(content)
            bundle.addfile(entry, io.BytesIO(content))
    asset = {
        "url": archive.as_uri(),
        "sha256": module.digest(archive),
        "binary_sha256": module.hashlib.sha256(content).hexdigest(),
    }
    target = tmp_path / "installed/bin" / filename
    with pytest.raises(RuntimeError, match="CLI checksum failed"):
        module.install_cli_asset({**asset, "sha256": "0" * 64}, target)
    assert not target.exists()
    with pytest.raises(RuntimeError, match="binary checksum"):
        module.install_cli_asset({**asset, "binary_sha256": "0" * 64}, target)
    assert not target.exists()
    module.install_cli_asset(asset, target)
    assert target.read_bytes() == content
    target.write_bytes(b"manual replacement")
    with pytest.raises(RuntimeError, match="binary checksum"):
        module.install_cli_asset(asset, target)
    assert target.read_bytes() == b"manual replacement"


@pytest.mark.parametrize(
    "system,machine,expected",
    [
        ("linux", "x86_64", "linux-x64"),
        ("win32", "AMD64", "windows-x64"),
        ("win32", "ARM64", None),
        ("darwin", "x86_64", None),
    ],
)
def test_native_platform_selection_does_not_package_a_foreign_python_runtime(
    prepared_source, monkeypatch, system, machine, expected
):
    module, _, _ = prepared_source
    monkeypatch.setattr(module.platform, "machine", lambda: machine)
    monkeypatch.setattr(module.sys, "platform", system)
    if expected:
        assert module.host_target() == expected
    else:
        with pytest.raises(RuntimeError, match="Native desktop builds"):
            module.host_target()
