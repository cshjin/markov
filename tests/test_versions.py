"""Markov records one version everywhere, and every OpenCode reference follows the pin."""

import importlib.util
import io
import json
import shutil
from pathlib import Path

import pytest

specification = importlib.util.spec_from_file_location(
    "versions", Path(__file__).parents[1] / "scripts/versions.py"
)
assert specification and specification.loader
versions = importlib.util.module_from_spec(specification)
specification.loader.exec_module(versions)

RECORDS = (
    "pyproject.toml",
    "src/markov/__init__.py",
    "uv.lock",
    "web/package.json",
    "web/package-lock.json",
    "desktop/package.json",
    "desktop/package-lock.json",
    "desktop/rune-plugin/plugin.toml",
    "desktop/overlay.json",
    versions.ENGINE_INPUTS,
    "docs/adapters/runtime-capabilities.md",
    "docs/tutorial.md",
    "desktop/upstream.json",
    versions.WORKFLOW,
    versions.ABOUT,
    versions.ENGINE,
    *versions.GUIDES,
    *(path for path, _ in versions.ENGINE_MENTIONS),
)
RECORDS = tuple(dict.fromkeys(RECORDS))


@pytest.fixture
def tree(tmp_path):
    for path in RECORDS:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(versions.ROOT / path, tmp_path / path)
    return tmp_path


def test_the_repository_records_one_version_and_a_consistent_pin():
    assert versions.version_problems(versions.ROOT) == []
    assert versions.pin_problems(versions.ROOT) == []


def test_npm_notation_and_unsupported_versions():
    assert versions.npm_version("0.2.0") == "0.2.0"
    assert versions.npm_version("0.2.0a5") == "0.2.0-alpha.5"
    assert versions.npm_version("1.0.0b2") == "1.0.0-beta.2"
    assert versions.npm_version("1.0.0rc1") == "1.0.0-rc.1"
    for unsupported in ("0.2.0-alpha.5", "0.2", "0.2.0.dev1", "v0.2.0"):
        with pytest.raises(ValueError):
            versions.npm_version(unsupported)


def test_setting_a_version_records_it_everywhere(tree):
    versions.set_version(tree, "0.3.0rc1")
    assert versions.version_problems(tree) == []
    assert versions.project_version(tree) == "0.3.0rc1"
    assert 'version = "0.3.0rc1"' in (tree / "uv.lock").read_text()
    assert json.loads((tree / "desktop/package.json").read_text())["version"] == "0.3.0-rc.1"
    locked = json.loads((tree / "web/package-lock.json").read_text())
    assert locked["version"] == locked["packages"][""]["version"] == "0.3.0-rc.1"
    assert "Markov 0.3.0rc1 is serving" in (tree / "docs/tutorial.md").read_text()
    assert "MarkovStudio-0.3.0-rc.1-linux-x64.tar.zst" in (tree / versions.GUIDES[0]).read_text()
    assert "install.sh --version v0.3.0rc1" in (tree / versions.GUIDES[0]).read_text()
    assert "install.sh --version v0.3.0rc1" in (tree / versions.GUIDES[1]).read_text()
    assert 'version = "0.3.0-rc.1"' in (tree / "desktop/rune-plugin/plugin.toml").read_text()
    # Nothing else in a lock file changes.
    original = json.loads((versions.ROOT / "web/package-lock.json").read_text())
    locked["version"] = locked["packages"][""]["version"] = original["version"]
    assert locked == original


def test_a_disagreeing_record_is_named(tree):
    init = tree / "src/markov/__init__.py"
    init.write_text(init.read_text().replace(versions.project_version(tree), "0.1.0"))
    manifest = json.loads((tree / "web/package.json").read_text())
    manifest["version"] = "0.1.0"
    (tree / "web/package.json").write_text(json.dumps(manifest))
    version = versions.project_version(tree)
    assert versions.version_problems(tree) == [
        f"src/markov/__init__.py: 0.1.0 (expected {version})",
        f"web/package.json: 0.1.0 (expected {versions.npm_version(version)})",
    ]


def test_a_release_tag_names_the_version(tree):
    versions.set_version(tree, "0.2.0a5")
    assert versions.tag_problems(tree, "v0.2.0a5") == []
    assert versions.tag_problems(tree, "v0.2.0a5-windows-preview.1") == []
    for wrong in ("v0.2.0a4", "0.2.0a5", "v0.2.0a5windows", "v0.2.0-alpha.5"):
        assert versions.tag_problems(tree, wrong), wrong


def test_a_stale_opencode_reference_is_named(tree):
    pin = json.loads((tree / "desktop/upstream.json").read_text())
    sdk = pin["sdk_version"]
    about = tree / versions.ABOUT
    about.write_text(about.read_text().replace("OPENCODE_ENGINE_VERSION", "OTHER_VERSION"))
    guide = tree / versions.GUIDES[0]
    guide.write_text(guide.read_text() + "\nThe bundled OpenCode 2.0.0 engine.\n")
    manifest = json.loads((tree / "desktop/package.json").read_text())
    manifest["description"] = manifest["description"].replace(f"v{sdk}", "v2.0.0")
    (tree / "desktop/package.json").write_text(json.dumps(manifest))
    testing = tree / "docs/testing.md"
    testing.write_text(testing.read_text().replace(f"OpenCode {sdk} Rune", "OpenCode Rune"))
    # A mention that wraps onto the next line is still found.
    runtimes = tree / "docs/adapters/runtime-capabilities.md"
    runtimes.write_text(
        runtimes.read_text().replace(
            f"Native OpenCode {sdk} desktop", "Native OpenCode\n2.0.0 desktop"
        )
    )
    engine = tree / versions.ENGINE
    engine.write_text(
        engine.read_text().replace(f'ENGINE_VERSION = "{sdk}"', 'ENGINE_VERSION = "2.0.0"')
    )
    plugin_toml = tree / "desktop/rune-plugin/plugin.toml"
    plugin_toml.write_text(
        plugin_toml.read_text().replace(
            f'contract = "{pin["plugin_contract"]}"', 'contract = "0.1"'
        )
    )
    engine_inputs = tree / versions.ENGINE_INPUTS
    engine_inputs.write_text(
        engine_inputs.read_text().replace(f"revision {pin['cef_engine_revision']}", "revision 999")
    )
    assert versions.pin_problems(tree) == [
        f"desktop/package.json description: 2.0.0 (expected {sdk})",
        f"{versions.ABOUT}: missing OPENCODE_ENGINE_VERSION reference",
        f"{versions.ENGINE} ENGINE_VERSION: 2.0.0 (expected {sdk})",
        f"desktop/rune-plugin/plugin.toml contract: 0.1 (expected {pin['plugin_contract']})",
        f"{versions.ENGINE_INPUTS} revision: 999 (expected {pin['cef_engine_revision']})",
        f"{versions.GUIDES[0]}: 2.0.0 (expected {sdk})",
        f"docs/testing.md: missing (expected {sdk})",
        f"docs/adapters/runtime-capabilities.md: 2.0.0 (expected {sdk})",
    ]


def test_a_missing_engine_mention_is_named(tree):
    (tree / "docs/testing.md").unlink()
    assert versions.pin_problems(tree) == ["docs/testing.md: missing"]


def test_a_missing_required_pin_reference_in_a_guide_is_named(tree):
    pin = json.loads((tree / "desktop/upstream.json").read_text())
    guide = tree / versions.GUIDES[0]
    guide.write_text(guide.read_text().replace(f"Rust {pin['rust_version']}", "Rust"))
    assert versions.pin_problems(tree) == [
        f"{versions.GUIDES[0]}: missing (expected {pin['rust_version']})"
    ]


def test_a_backticked_stale_opencode_pin_in_a_guide_is_named(tree):
    pin = json.loads((tree / "desktop/upstream.json").read_text())
    sdk = pin["sdk_version"]
    guide = tree / versions.GUIDES[0]
    guide.write_text(guide.read_text().replace(f"**v{sdk}**", "`v2.4.2`", 1))
    assert versions.pin_problems(tree) == [f"{versions.GUIDES[0]}: 2.4.2 (expected {sdk})"]


def test_upstream_follows_stable_releases_in_the_pinned_major_line():
    releases = [
        {"tag_name": tag, "draft": False, "prerelease": False}
        for tag in (
            "v2.4.2",
            "v2.4.1",
            "process-daemon-v0.6.0",
            "v1.19.6",
            "v2.3.0",
            "v2.2.5",
            "v2.2.4",
        )
    ] + [
        {"tag_name": "v2.5.0", "draft": False, "prerelease": True},
        {"tag_name": "v2.5.1", "draft": True, "prerelease": False},
    ]
    status = versions.upstream_status("v2.2.5", releases)
    assert status == {
        "pinned": "v2.2.5",
        "newer": ["v2.3.0", "v2.4.1", "v2.4.2"],
        "newer_architecture": None,
        "newer_major": None,
    }
    message, current = versions.describe_upstream(status)
    assert not current and "v2.4.2 is the newest stable OpenCode V2 release (3 newer" in message

    releases.append({"tag_name": "v3.0.0", "draft": False, "prerelease": False})
    status = versions.upstream_status("v2.4.2", releases)
    assert (
        status["newer"] == []
        and status["newer_architecture"] is None
        and status["newer_major"] == "v3.0.0"
    )
    message, current = versions.describe_upstream(status)
    assert current and "separate decision" in message


def test_upstream_separates_electron_releases_from_the_v2_6_rune_rewrite():
    releases = [
        {"tag_name": tag, "draft": False, "prerelease": False}
        for tag in ("v2.4.2", "v2.5.0", "v2.5.1", "v2.6.0", "v2.6.7")
    ]

    behind = versions.upstream_status("v2.4.2", releases)
    assert behind == {
        "pinned": "v2.4.2",
        "newer": ["v2.5.0", "v2.5.1"],
        "newer_architecture": "v2.6.7",
        "newer_major": None,
    }
    message, current = versions.describe_upstream(behind)
    assert not current
    assert "v2.5.1 is the newest compatible OpenCode V2 release (2 newer" in message
    assert "v2.6.7 is on the Rust/Rune desktop line (v2.6.0+)" in message

    at_ceiling = versions.upstream_status("v2.5.1", releases)
    assert at_ceiling == {
        "pinned": "v2.5.1",
        "newer": [],
        "newer_architecture": "v2.6.7",
        "newer_major": None,
    }
    message, current = versions.describe_upstream(at_ceiling)
    assert current
    assert "v2.5.1 is pinned and is the newest compatible OpenCode V2 release." in message
    assert "v2.6.7 is on the Rust/Rune desktop line (v2.6.0+)" in message
    assert "separate architectural migration" in message

    # A future maintenance release below v2.6.0 still fails the check until adopted.
    releases.append({"tag_name": "v2.5.2", "draft": False, "prerelease": False})
    patch = versions.upstream_status("v2.5.1", releases)
    assert patch["newer"] == ["v2.5.2"] and patch["newer_architecture"] == "v2.6.7"
    _, current = versions.describe_upstream(patch)
    assert not current

    # Once pinned on the Rune line (>= v2.6.0), follow stable 2.x releases without a ceiling.
    on_rune = versions.upstream_status("v2.6.0", releases)
    assert on_rune == {
        "pinned": "v2.6.0",
        "newer": ["v2.6.7"],
        "newer_architecture": None,
        "newer_major": None,
    }
    message, current = versions.describe_upstream(on_rune)
    assert not current and "v2.6.7 is the newest stable OpenCode V2 release (1 newer" in message

    latest_rune = versions.upstream_status("v2.6.7", releases)
    assert latest_rune == {
        "pinned": "v2.6.7",
        "newer": [],
        "newer_architecture": None,
        "newer_major": None,
    }
    message, current = versions.describe_upstream(latest_rune)
    assert current and "v2.6.7 is pinned and is the newest stable OpenCode V2 release." in message

    # Both a newer architecture line and a newer major line are reported together.
    releases.append({"tag_name": "v3.0.0", "draft": False, "prerelease": False})
    both = versions.upstream_status("v2.5.2", releases)
    assert both == {
        "pinned": "v2.5.2",
        "newer": [],
        "newer_architecture": "v2.6.7",
        "newer_major": "v3.0.0",
    }
    message, current = versions.describe_upstream(both)
    assert current
    assert "v2.6.7 is on the Rust/Rune desktop line (v2.6.0+)" in message
    assert "v3.0.0 starts a newer major line; moving is a separate decision." in message


def test_fetch_releases_follows_github_pagination_and_rejects_invalid_pages(monkeypatch):
    page2 = "https://api.github.com/repos/anomalyco/opencode/releases?per_page=100&page=2"
    responses = {
        versions.RELEASES: (
            [{"tag_name": "v2.6.7", "draft": False, "prerelease": False}],
            f'<{page2}>; rel="next", <https://api.github.com/last>; rel="last"',
        ),
        page2: (
            [{"tag_name": "v2.5.2", "draft": False, "prerelease": False}],
            None,
        ),
    }
    seen: list[str] = []

    class FakeResponse(io.BytesIO):
        def __init__(self, payload: bytes, link: str | None) -> None:
            super().__init__(payload)
            self.headers = {"Link": link} if link else {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    def fake_urlopen(request, timeout=30):
        seen.append(request.full_url)
        body, link = responses[request.full_url]
        return FakeResponse(json.dumps(body).encode("utf-8"), link)

    monkeypatch.setattr(versions.urllib.request, "urlopen", fake_urlopen)
    found = versions.fetch_releases()
    assert seen == [versions.RELEASES, page2]
    assert [item["tag_name"] for item in found] == ["v2.6.7", "v2.5.2"]

    # An untrusted pagination host raises instead of silently truncating the release list.
    monkeypatch.setattr(
        versions.urllib.request,
        "urlopen",
        lambda request, timeout=30: FakeResponse(
            b'[{"tag_name":"v2.6.7"}]', '<https://evil.example/page2>; rel="next"'
        ),
    )
    with pytest.raises(ValueError, match="Unexpected pagination link host"):
        versions.fetch_releases()

    # Hitting MAX_RELEASE_PAGES while rel="next" remains raises instead of returning a partial list.
    monkeypatch.setattr(
        versions.urllib.request,
        "urlopen",
        lambda request, timeout=30: FakeResponse(
            b'[{"tag_name":"v2.6.7"}]', f'<{page2}>; rel="next"'
        ),
    )
    with pytest.raises(ValueError, match="pagination exceeded"):
        versions.fetch_releases()

    # Non-list JSON and malformed entries raise ValueError instead of crashing later.
    monkeypatch.setattr(
        versions.urllib.request,
        "urlopen",
        lambda request, timeout=30: FakeResponse(b'{"message":"rate limited"}', None),
    )
    with pytest.raises(ValueError, match="not a JSON list"):
        versions.fetch_releases()

    monkeypatch.setattr(
        versions.urllib.request,
        "urlopen",
        lambda request, timeout=30: FakeResponse(b"[null, {}]", None),
    )
    with pytest.raises(ValueError, match="string tag_name"):
        versions.fetch_releases()

    with pytest.raises(ValueError, match="string tag_name"):
        versions.upstream_status("v2.5.1", [None, {}])  # type: ignore[list-item]


def test_main_upstream_exit_codes_and_streams(monkeypatch, capsys):
    # Current Rune pin at latest stable 2.x release: exits 0 and prints notice to stdout.
    monkeypatch.setattr(
        versions,
        "fetch_releases",
        lambda: [
            {"tag_name": tag, "draft": False, "prerelease": False}
            for tag in ("v2.5.1", "v2.6.0", "v2.6.7")
        ],
    )
    versions.main(["--upstream"])
    captured = capsys.readouterr()
    assert "v2.6.7 is pinned and is the newest stable OpenCode V2 release." in captured.out
    assert captured.err == ""

    # Newer stable Rune-line 2.x release: exits 1 and writes to stderr.
    monkeypatch.setattr(
        versions,
        "fetch_releases",
        lambda: [
            {"tag_name": tag, "draft": False, "prerelease": False}
            for tag in ("v2.5.1", "v2.6.7", "v2.6.8")
        ],
    )
    with pytest.raises(SystemExit) as exc:
        versions.main(["--upstream"])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "v2.6.8 is the newest stable OpenCode V2 release" in captured.err
    assert captured.out == ""

    # Malformed upstream JSON produces a clean SystemExit message rather than a traceback.
    def broken():
        raise json.JSONDecodeError("Expecting value", "", 0)

    monkeypatch.setattr(versions, "fetch_releases", broken)
    with pytest.raises(SystemExit) as exc:
        versions.main(["--upstream"])
    assert isinstance(exc.value.code, str)
    assert "Could not read OpenCode releases:" in exc.value.code
