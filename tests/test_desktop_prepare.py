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
    plugin = author / "desktop/rune-plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.toml").write_text('id = "markovstudio"\n')
    (plugin / "init.js").write_text("module.exports = { shared: 1 }\n")
    (author / "desktop/upstream.json").write_text(
        json.dumps(
            {
                "desktop_runtime": "rune",
                "commit": module.git(source, "rev-parse", "HEAD"),
                "sdk_version": "2.6.7",
                "overlay": "desktop/overlay.json",
                "upstream_dir": "desktop/upstream",
                "lockfile": "desktop/upstream.lock.json",
                "plugin_dir": "desktop/rune-plugin",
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
    return module, source, plugin


@pytest.mark.parametrize("change", ["owned", "unrelated", "staged", "collision"])
def test_preparation_refuses_to_overwrite_work_before_writing_any_other_file(
    prepared_source, change
):
    module, source, plugin = prepared_source
    if change != "collision":
        module.prepare(source)
    path = source / "other.txt"
    if change in {"owned", "collision"}:
        path = source / "packages/desktop/plugins/markovstudio/init.js"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Manually edited downstream work.\n")
    if change == "staged":
        subprocess.run(["git", "-C", str(source), "add", "other.txt"], check=True)
    (plugin / "init.js").write_text("module.exports = { shared: 2 }\n")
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
    module, source, plugin = prepared_source
    module.prepare(source)
    module.prepare(source)
    assert (source / "config.ts").read_text() == 'export const name = "MarkovStudio"\n'
    target = source / "packages/desktop/plugins/markovstudio"
    assert (target / "init.js").read_text() == "module.exports = { shared: 1 }\n"
    (plugin / "init.js").write_text("module.exports = { shared: 2 }\n")
    (plugin / "extra.js").write_text("module.exports = {}\n")
    module.prepare(source)
    assert (target / "init.js").read_text() == "module.exports = { shared: 2 }\n"
    assert (target / "extra.js").exists()
    (plugin / "extra.js").unlink()
    module.prepare(source)
    assert not (target / "extra.js").exists()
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
        ("darwin", "x86_64", "macos-x64"),
        ("win32", "ARM64", None),
        ("darwin", "arm64", None),
        ("linux", "aarch64", None),
    ],
)
def test_native_platform_selection_supports_three_x64_platforms_only(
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


def test_rebrand_json_preserves_keys_skips_excluded_keys_and_pins_count(prepared_source):
    module, source, _ = prepared_source
    commit_upstream(
        module,
        source,
        {
            "locales/official/en.json": json.dumps(
                {
                    "OpenCode.key": "OpenCode workbench",
                    "provider.name": "OpenCode Console",
                    "settings.about.trademark": "OpenCode is a trademark.",
                    "zh.greeting": "欢迎使用 OpenCode。",
                    "nested": {"label": "OpenCode tools", "count": 3},
                },
                ensure_ascii=False,
            ).encode("utf-8"),
            "locales/locales.json": json.dumps({"en": "OpenCode English"}).encode("utf-8"),
        },
    )
    rule = {
        "name": "fixture json catalogs",
        "glob": ["locales/*/*.json"],
        "rebrand_json": {
            "pattern": r"(?<![A-Za-z0-9])OpenCode(?![A-Za-z0-9])(?!\s+(?:Go|Console)\b)",
            "replacement": "MarkovStudio",
            "exclude_keys": r"^settings\.about\.",
        },
        "expected": 3,
    }
    overlay = module.ROOT / "desktop/overlay.json"
    overlay.write_text(json.dumps([rule]), encoding="utf-8")
    module.prepare(source)
    updated = json.loads((source / "locales/official/en.json").read_text(encoding="utf-8"))
    assert updated == {
        "OpenCode.key": "MarkovStudio workbench",
        "provider.name": "OpenCode Console",
        "settings.about.trademark": "OpenCode is a trademark.",
        "zh.greeting": "欢迎使用 MarkovStudio。",
        "nested": {"label": "MarkovStudio tools", "count": 3},
    }
    # Index file outside `*/*.json` must remain untouched.
    assert json.loads((source / "locales/locales.json").read_text(encoding="utf-8")) == {
        "en": "OpenCode English"
    }
    overlay.write_text(json.dumps([{**rule, "expected": 4}]), encoding="utf-8")
    with pytest.raises(RuntimeError, match="rebrand count changed"):
        module.prepare(source)
    with pytest.raises(RuntimeError, match="Invalid JSON catalog"):
        module.rebrand_json("{not-json", rule["rebrand_json"])


def test_rune_candidate_pin_uses_isolated_overlay_lock_and_plugin_dir(prepared_source):
    module, source, _ = prepared_source
    commit = commit_upstream(
        module,
        source,
        {
            "packages/desktop/src/main.rs": b'const APP: &str = "OpenCode";\n',
            "packages/desktop/apps/desktop/src/plugin_host/runtime/prebaked_en.json": (
                b'{"version":4,"plugins":{"updater":{"hash":"0","locale":"en","window":{"title":"OpenCode Updates"}}}}\n'
            ),
        },
    )
    rune_overlay = module.ROOT / "desktop/overlay.rune.json"
    rune_overlay.write_text(
        json.dumps(
            [
                {
                    "path": "packages/desktop/src/main.rs",
                    "replacements": [['"OpenCode"', '"MarkovStudio"']],
                },
                {
                    "path": "packages/desktop/apps/desktop/src/plugin_host/runtime/prebaked_en.json",
                    "replacements": [['"OpenCode Updates"', '"MarkovStudio Updates"']],
                },
            ]
        ),
        encoding="utf-8",
    )
    rune_owned = module.ROOT / "desktop/upstream-rune/packages/desktop/src/markov_home.rs"
    rune_owned.parent.mkdir(parents=True, exist_ok=True)
    rune_owned.write_text("pub fn home() {}\n", encoding="utf-8")
    rune_lock = module.ROOT / "desktop/upstream.rune.lock.json"
    rune_lock.write_text(
        json.dumps({"packages/desktop/src/markov_home.rs": None}),
        encoding="utf-8",
    )
    plugin_dir = module.ROOT / "desktop/rune-plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.toml").write_text('id = "markovstudio"\n', encoding="utf-8")
    (plugin_dir / "init.js").write_text("module.exports = {};\n", encoding="utf-8")
    (plugin_dir / "dormant-record.json").write_text(
        json.dumps({"locale": "en", "window": {}, "app": {}, "events": [], "signals": []}),
        encoding="utf-8",
    )
    (plugin_dir / "tsconfig.json").write_text("{}\n", encoding="utf-8")
    plugin_types = plugin_dir / "types"
    plugin_types.mkdir()
    (plugin_types / "opencode.d.ts").write_text("declare interface SDK {}\n", encoding="utf-8")
    (plugin_types / "plugin.d.ts").write_text("declare const p: any;\n", encoding="utf-8")
    (plugin_types / "ui.d.ts").write_text("declare const u: any;\n", encoding="utf-8")
    (plugin_types / "markov.d.ts").write_text(
        "interface AppService { RegisterMarkovEmbedAuth(o: string, t: string): string }\n",
        encoding="utf-8",
    )
    rune_pin = module.ROOT / "desktop/upstream.rune.json"
    rune_pin.write_text(
        json.dumps(
            {
                "desktop_runtime": "rune",
                "commit": commit,
                "sdk_version": "2.6.7",
                "overlay": "desktop/overlay.rune.json",
                "upstream_dir": "desktop/upstream-rune",
                "lockfile": "desktop/upstream.rune.lock.json",
                "plugin_dir": "desktop/rune-plugin",
            }
        ),
        encoding="utf-8",
    )

    first = module.prepare(source, pin_path=Path("desktop/upstream.rune.json"))
    second = module.prepare(source, pin_path=Path("desktop/upstream.rune.json"))
    assert first == second
    assert first["version"] == "2.6.7"
    assert (source / "packages/desktop/src/main.rs").read_text(encoding="utf-8") == (
        'const APP: &str = "MarkovStudio";\n'
    )
    assert (source / "packages/desktop/src/markov_home.rs").read_text(encoding="utf-8") == (
        "pub fn home() {}\n"
    )
    assert (source / "packages/desktop/plugins/markovstudio/plugin.toml").read_text(
        encoding="utf-8"
    ) == 'id = "markovstudio"\n'
    assert not (source / "packages/gui-plugins/src/markovstudio").exists()
    assert not (source / "packages/desktop/markov.config.ts").exists()
    assert not (source / "packages/desktop/plugins/markovstudio/tsconfig.json").exists()
    assert not (source / "packages/desktop/plugins/markovstudio/types/opencode.d.ts").exists()
    assert not (source / "packages/desktop/plugins/markovstudio/types/plugin.d.ts").exists()
    assert not (source / "packages/desktop/plugins/markovstudio/types/ui.d.ts").exists()
    assert (source / "packages/desktop/plugins/markovstudio/types/markov.d.ts").is_file()
    assert not (source / "packages/desktop/plugins/markovstudio/dormant-record.json").exists()
    prebaked = json.loads(
        (
            source / "packages/desktop/apps/desktop/src/plugin_host/runtime/prebaked_en.json"
        ).read_text(encoding="utf-8")
    )
    assert prebaked["plugins"]["updater"]["window"]["title"] == "MarkovStudio Updates"
    record = prebaked["plugins"]["markovstudio"]
    assert record["locale"] == "en"
    plugin_root = source / "packages/desktop/plugins/markovstudio"
    staged_files = {
        path.relative_to(plugin_root).as_posix(): path.read_bytes()
        for path in plugin_root.rglob("*")
        if path.is_file()
    }
    assert record["hash"] == module.rune_plugin_hash(staged_files)


def test_prepare_refuses_prebuilt_cli_download_on_macos_x64(prepared_source, monkeypatch):
    module, source, _ = prepared_source
    monkeypatch.setattr(module, "host_target", lambda: "macos-x64")
    with pytest.raises(RuntimeError, match="Prebuilt CLI download is not configured for macos-x64"):
        module.prepare(source, download_cli=True)


def test_rune_pin_layout_rejects_empty_overrides_and_unknown_runtime(prepared_source):
    module, _, _ = prepared_source
    with pytest.raises(RuntimeError, match="Unsupported desktop_runtime"):
        module.pin_layout({"desktop_runtime": "electron"})
    with pytest.raises(RuntimeError, match="Unsupported desktop_runtime"):
        module.pin_layout({"desktop_runtime": "tauri"})
    for field in ("overlay", "upstream_dir", "lockfile"):
        with pytest.raises(RuntimeError, match=field):
            module.pin_layout({"desktop_runtime": "rune", field: "   "})
    defaults = module.pin_layout({"desktop_runtime": "rune"})
    assert defaults["overlay_rel"] == "desktop/overlay.json"
    assert defaults["upstream_rel"] == "desktop/upstream"
    assert defaults["lock_rel"] == "desktop/upstream.lock.json"


def test_repo_rune_pin_metadata_and_lock_consistency():
    repo = Path(__file__).parents[1]
    assert not (repo / "desktop/upstream.rune.json").exists()
    assert not (repo / "desktop/overlay.rune.json").exists()
    assert not (repo / "desktop/upstream.rune.lock.json").exists()
    assert not (repo / "desktop/upstream-rune").exists()
    assert not (repo / "desktop/src").exists()
    assert not (repo / "desktop/packaging.config.ts").exists()

    rune_pin = json.loads((repo / "desktop/upstream.json").read_text(encoding="utf-8"))
    assert rune_pin["desktop_runtime"] == "rune"
    assert rune_pin["tag"] == "v2.6.7"
    assert rune_pin["commit"] == "e78283a2217c8c7501c5b45a4687ab1781f8e8c2"
    assert rune_pin["cef_engine_revision"] == 78
    assert rune_pin["plugin_contract"] == "1.23"
    assert rune_pin["overlay"] == "desktop/overlay.json"
    assert rune_pin["upstream_dir"] == "desktop/upstream"
    assert rune_pin["lockfile"] == "desktop/upstream.lock.json"

    lock = json.loads((repo / rune_pin["lockfile"]).read_text(encoding="utf-8"))
    upstream_dir = repo / rune_pin["upstream_dir"]
    actual_files = {
        p.relative_to(upstream_dir).as_posix() for p in upstream_dir.rglob("*") if p.is_file()
    }
    assert set(lock) == actual_files

    engine_rev = rune_pin["cef_engine_revision"]
    engine_inputs = (
        upstream_dir / "packages/desktop/scripts/guardrails/engine-inputs.txt"
    ).read_text(encoding="utf-8")
    assert f"\nrevision {engine_rev}\n" in engine_inputs
    assert "crates/browser-policy/src/markov_embed.rs" in engine_inputs

    overlay = json.loads((repo / rune_pin["overlay"]).read_text(encoding="utf-8"))
    by_path = {}
    for entry in overlay:
        if "path" in entry:
            by_path.setdefault(entry["path"], []).extend(entry["replacements"])
    rebrand_entries = [entry for entry in overlay if "rebrand_json" in entry]
    assert len(rebrand_entries) == 2
    assert any(
        "features/markov-import" in after for _, after in by_path["packages/desktop/Cargo.toml"]
    )
    assert any(
        f"ENGINE_REVISION: u32 = {engine_rev}" in after
        for _, after in by_path["packages/desktop/crates/browser-pane/src/installer.rs"]
    )
    assert any(
        '"--cached", "--others", "--exclude-standard"' in after
        for _, after in by_path["packages/desktop/scripts/guardrails/engine-revision.mjs"]
    )
    assert any(
        after.count("None,") == 2
        for _, after in by_path["packages/desktop/apps/browser-engine/src/engine/extensions.rs"]
    )
    assert any(
        "embed_scope: Option<Arc<browser_policy::EmbedScope>>" in after
        for _, after in by_path["packages/desktop/apps/browser-engine/src/engine.rs"]
    )
    assert any(
        "embed_scope: embed_scope.clone()" in after
        for _, after in by_path["packages/desktop/apps/browser-engine/src/engine/open_tab.rs"]
    )
    assert any(
        "TabLifeSpanHandler::new" in after and "embed_scope.clone()" in after
        for _, after in by_path["packages/desktop/apps/browser-engine/src/engine/open_tab.rs"]
    )
    assert any(
        "tab.embed_scope.as_ref().map(|scope| scope.to_value())" in after
        for _, after in by_path["packages/desktop/apps/browser-engine/src/engine/software_mode.rs"]
    )
    assert any(
        "tab.is_popup" in after and "embed_scope," in after
        for _, after in by_path["packages/desktop/apps/browser-engine/src/engine/software_mode.rs"]
    )
    assert any(
        "MARKOV_PROTECTED_ENV_KEYS" in after
        for _, after in by_path["packages/cli/src/services/service-config.ts"]
    )
    assert any(
        "RegisterMarkovEmbedAuth" in after and "ClearMarkovEmbedAuth" in after
        for _, after in by_path["packages/desktop/apps/desktop/src/plugin_host/services/app.rs"]
    )
    assert any(
        "FLAG_MARKOV_SEED_SETTLED" in after
        for _, after in by_path["packages/desktop/crates/opencode-storage/src/native/schema.rs"]
    )
    assert any(
        "tab_externalizes_popups" in after
        for _, after in by_path["packages/desktop/features/browser/src/openers.rs"]
    )
