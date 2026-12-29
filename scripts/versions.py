"""Keep one Markov version everywhere, and keep the OpenCode pin consistent and current.

Without options, check that every recorded Markov version agrees and that every reference
to the pinned OpenCode release matches `desktop/upstream.json`.
"""

import argparse
import json
import os
import re
import sys
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "markov-collab"
RELEASES = "https://api.github.com/repos/anomalyco/opencode/releases?per_page=100"
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?")
LABELS = {"a": "alpha", "b": "beta", "rc": "rc"}
STABLE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
SERVING = re.compile(r"Markov (\S+) is serving")
BUILT = re.compile(r"MarkovStudio-(\d[0-9A-Za-z.-]*?)-(linux|win)-x64")
ABOUT = "desktop/upstream/packages/app/src/settings/about/about.tsx"
WORKFLOW = ".github/workflows/desktop-windows.yml"
ENGINE = "desktop/src/native/jobs.ts"
# Guides for building from the pinned source. Release notes and trial pages describe a
# published build and keep the OpenCode version that build shipped.
GUIDES = ("docs/opencode-desktop.md", "docs/opencode-desktop.zh-CN.md", "desktop/README.md")
GUIDE_PATTERNS = (
    ("opencode", r"OpenCode\s+[*`]{0,3}v?(\d+\.\d+\.\d+)"),
    ("opencode_env", r"OPENCODE_VERSION=(\d+\.\d+\.\d+)"),
    ("commit", r"`([0-9a-f]{40})`"),
    ("bun", r"Bun\s+[*`]{0,3}(\d+\.\d+\.\d+)"),
    ("electron", r"Electron is pinned to (\d+\.\d+\.\d+)"),
)
GUIDE_REQUIRED = {
    "docs/opencode-desktop.md": frozenset(
        {"opencode", "opencode_env", "commit", "bun", "electron"}
    ),
    "docs/opencode-desktop.zh-CN.md": frozenset({"opencode", "commit", "bun"}),
    "desktop/README.md": frozenset({"bun"}),
}
# Other maintained text that names the engine release the desktop bundles. Whitespace
# may wrap, as it does in Markdown.
ENGINE_MENTIONS = (
    ("docs/testing.md", r"runs\s+a\s+real\s+isolated\s+OpenCode\s+(\d+\.\d+\.\d+)\s+service"),
    (
        "docs/adapters/runtime-capabilities.md",
        r"Native\s+OpenCode\s+(\d+\.\d+\.\d+)\s+desktop\s+worker",
    ),
)
DESCRIPTION = r"for\s+the\s+OpenCode\s+v(\d+\.\d+\.\d+)\s+engine"
NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')
MAX_RELEASE_PAGES = 10
# OpenCode v2.6.0 replaced the Electron/SolidJS desktop and @opencode/plugin/gui SDK
# with a Rust/Rune rewrite. Electron-based MarkovStudio follows stable 2.x releases
# below this ceiling; moving to Rune is a separate architectural migration.
OPENCODE_COMPATIBLE_CEILING = (2, 6, 0)


def npm_version(version: str) -> str:
    """The npm form of a Markov version: 0.2.0a5 becomes 0.2.0-alpha.5."""
    match = VERSION.fullmatch(version)
    if not match:
        raise ValueError(f"{version!r} is not a version such as 0.2.0, 0.2.0a5 or 0.2.0rc1.")
    major, minor, patch, label, number = match.groups()
    core = f"{major}.{minor}.{patch}"
    return f"{core}-{LABELS[label]}.{number}" if label else core


def read(root: Path, path: str) -> str:
    return (root / path).read_text(encoding="utf-8")


def write(root: Path, path: str, text: str) -> None:
    (root / path).write_text(text, encoding="utf-8", newline="\n")


def project_version(root: Path) -> str:
    return str(tomllib.loads(read(root, "pyproject.toml"))["project"]["version"])


def recorded_versions(root: Path) -> list[tuple[str, str, bool]]:
    """Each recorded Markov version as (location, value, whether it uses npm notation)."""
    found = [("pyproject.toml", project_version(root), False)]
    for path, pattern in (
        ("src/markov/__init__.py", r'__version__ = "([^"]*)"'),
        ("uv.lock", rf'name = "{PACKAGE}"\nversion = "([^"]*)"'),
    ):
        match = re.search(pattern, read(root, path))
        found.append((path, match.group(1) if match else "missing", False))
    for package in ("web", "desktop"):
        if not (root / package / "package.json").exists():
            continue
        found.append(
            (
                f"{package}/package.json",
                json.loads(read(root, f"{package}/package.json"))["version"],
                True,
            )
        )
        locked = json.loads(read(root, f"{package}/package-lock.json"))
        found.append((f"{package}/package-lock.json", locked["version"], True))
        found.append(
            (f"{package}/package-lock.json root package", locked["packages"][""]["version"], True)
        )
    rune_manifest = root / "desktop/rune-plugin/plugin.toml"
    if rune_manifest.exists():
        found.append(
            (
                "desktop/rune-plugin/plugin.toml",
                str(tomllib.loads(read(root, "desktop/rune-plugin/plugin.toml"))["version"]),
                True,
            )
        )
    for guide in sample_guides(root):
        for shown in SERVING.findall(read(root, guide)):
            found.append((f"{guide} sample output", shown, False))
    for path in GUIDES:
        if (root / path).exists():
            for built in BUILT.finditer(read(root, path)):
                found.append((f"{path} build output", built.group(1), True))
    return found


def sample_guides(root: Path) -> list[str]:
    """Maintained documentation; release notes keep the output of the release they describe."""
    return [
        path.relative_to(root).as_posix()
        for path in sorted((root / "docs").rglob("*.md"))
        if "releases" not in path.relative_to(root / "docs").parts
    ]


def version_problems(root: Path) -> list[str]:
    version = project_version(root)
    try:
        npm = npm_version(version)
    except ValueError as error:
        return [f"pyproject.toml: {error}"]
    return [
        f"{location}: {value} (expected {npm if uses_npm else version})"
        for location, value, uses_npm in recorded_versions(root)
        if value != (npm if uses_npm else version)
    ]


def set_version(root: Path, version: str) -> None:
    npm = npm_version(version)
    text = read(root, "pyproject.toml")
    start = text.index("[project]")
    write(
        root,
        "pyproject.toml",
        text[:start]
        + re.sub(r'(?m)^version = "[^"]*"', f'version = "{version}"', text[start:], count=1),
    )
    for path, pattern, replacement in (
        ("src/markov/__init__.py", r'__version__ = "[^"]*"', f'__version__ = "{version}"'),
        ("uv.lock", rf'(name = "{PACKAGE}"\nversion = )"[^"]*"', rf'\g<1>"{version}"'),
    ):
        write(root, path, re.sub(pattern, replacement, read(root, path), count=1))
    for package in ("web", "desktop"):
        if not (root / package / "package.json").exists():
            continue
        manifest = json.loads(read(root, f"{package}/package.json"))
        manifest["version"] = npm
        write(
            root,
            f"{package}/package.json",
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        )
        locked = json.loads(read(root, f"{package}/package-lock.json"))
        locked["version"] = locked["packages"][""]["version"] = npm
        write(
            root,
            f"{package}/package-lock.json",
            json.dumps(locked, indent=2, ensure_ascii=False) + "\n",
        )
    rune_manifest = root / "desktop/rune-plugin/plugin.toml"
    if rune_manifest.exists():
        write(
            root,
            "desktop/rune-plugin/plugin.toml",
            re.sub(
                r'(?m)^version = "[^"]*"',
                f'version = "{npm}"',
                read(root, "desktop/rune-plugin/plugin.toml"),
                count=1,
            ),
        )
    for guide in sample_guides(root):
        if SERVING.search(read(root, guide)):
            write(root, guide, SERVING.sub(f"Markov {version} is serving", read(root, guide)))
    for path in GUIDES:
        if (root / path).exists() and BUILT.search(read(root, path)):
            write(root, path, BUILT.sub(rf"MarkovStudio-{npm}-\g<2>-x64", read(root, path)))


def tag_problems(root: Path, tag: str) -> list[str]:
    version = project_version(root)
    match = re.fullmatch(r"v([^-]+)(-[0-9A-Za-z][0-9A-Za-z.-]*)?", tag)
    if match and match.group(1) == version:
        return []
    return [
        f"Tag {tag} does not name Markov {version}; use v{version} or v{version}-<channel>.<n>."
    ]


def pin_problems(root: Path) -> list[str]:
    """References to the pinned OpenCode release that disagree with desktop/upstream.json."""
    if not (root / "desktop/upstream.json").exists():
        return []
    pin = json.loads(read(root, "desktop/upstream.json"))
    sdk, tag = pin["sdk_version"], pin["tag"]
    problems: list[str] = []

    def expect(location: str, value: str | None, expected: str) -> None:
        if value != expected:
            problems.append(f"{location}: {value or 'missing'} (expected {expected})")

    expect("desktop/upstream.json tag", tag, f"v{sdk}")
    for cli in ("linux_cli", "windows_cli"):
        url = pin[cli]["url"]
        expect(
            f"desktop/upstream.json {cli} release", url.split("/download/")[-1].split("/")[0], tag
        )
    manifest = json.loads(read(root, "desktop/package.json"))
    for name in ("@opencode/client", "@opencode/plugin"):
        expect(f"desktop/package.json {name}", manifest["dependencies"].get(name), sdk)
    expect(
        "desktop/package.json electron",
        manifest["devDependencies"].get("electron"),
        pin["electron_version"],
    )
    described = re.search(DESCRIPTION, manifest.get("description", ""))
    expect("desktop/package.json description", described.group(1) if described else None, sdk)
    mentions = tuple(path for path, _ in ENGINE_MENTIONS)
    missing = [
        path for path in (WORKFLOW, ABOUT, ENGINE, *GUIDES, *mentions) if not (root / path).exists()
    ]
    problems.extend(f"{path}: missing" for path in missing)
    if WORKFLOW not in missing:
        for bun in re.findall(r"bun-version: '([^']*)'", read(root, WORKFLOW)):
            expect(f"{WORKFLOW} bun-version", bun, pin["bun_version"])
    if ABOUT not in missing:
        about = re.search(r'platform\.version \?\? "([^"]*)"', read(root, ABOUT))
        expect(f"{ABOUT} fallback", about.group(1) if about else None, sdk)
    if ENGINE not in missing:
        # The native runner refuses any other engine release.
        engine = re.search(r'export const ENGINE_VERSION = "([^"]*)"', read(root, ENGINE))
        expect(f"{ENGINE} ENGINE_VERSION", engine.group(1) if engine else None, sdk)
    expected_by_key = {
        "opencode": sdk,
        "opencode_env": sdk,
        "commit": pin["commit"],
        "bun": pin["bun_version"],
        "electron": pin["electron_version"],
    }
    ceiling_version = (
        ".".join(str(part) for part in OPENCODE_COMPATIBLE_CEILING)
        if STABLE.fullmatch(tag)
        and release_key(tag)[0] == OPENCODE_COMPATIBLE_CEILING[0]
        and release_key(tag) < OPENCODE_COMPATIBLE_CEILING
        else None
    )
    for guide in GUIDES:
        if guide in missing:
            continue
        text = read(root, guide)
        required = GUIDE_REQUIRED.get(guide, frozenset())
        for key, pattern in GUIDE_PATTERNS:
            found: list[str | None] = re.findall(pattern, text)
            if key == "opencode" and ceiling_version is not None:
                found = [value for value in found if value != ceiling_version]
            if not found and key in required:
                found = [None]
            for value in found:
                expect(guide, value, expected_by_key[key])
    for path, pattern in ENGINE_MENTIONS:
        if path not in missing:
            for value in re.findall(pattern, read(root, path)) or [None]:
                expect(path, value, sdk)
    return problems


def release_key(tag: str) -> tuple[int, int, int]:
    match = STABLE.fullmatch(tag)
    if not match:
        raise ValueError(f"{tag!r} is not a stable OpenCode release tag.")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def upstream_status(pinned: str, releases: list[dict]) -> dict:
    """Compatible stable releases newer than the pin, plus any newer architecture or major line."""
    current = release_key(pinned)
    stable: list[tuple[tuple[int, int, int], str]] = []
    for release in releases:
        if not isinstance(release, dict) or not isinstance(release.get("tag_name"), str):
            raise ValueError("OpenCode release entry must be a JSON object with a string tag_name.")
        tag = release["tag_name"]
        if not release.get("draft") and not release.get("prerelease") and STABLE.fullmatch(tag):
            stable.append((release_key(tag), tag))
    stable.sort()
    ceiling = (
        OPENCODE_COMPATIBLE_CEILING
        if current[0] == OPENCODE_COMPATIBLE_CEILING[0] and current < OPENCODE_COMPATIBLE_CEILING
        else None
    )
    newer = [
        tag
        for key, tag in stable
        if key[0] == current[0] and key > current and (ceiling is None or key < ceiling)
    ]
    architecture = (
        [tag for key, tag in stable if key[0] == current[0] and key >= ceiling]
        if ceiling is not None
        else []
    )
    major = [tag for key, tag in stable if key[0] > current[0]]
    return {
        "pinned": pinned,
        "newer": newer,
        "newer_architecture": architecture[-1] if architecture else None,
        "newer_major": major[-1] if major else None,
    }


def next_link(header: str | None) -> str | None:
    match = NEXT_LINK.search(header or "")
    if not match:
        return None
    target = match.group(1)
    if not target.startswith("https://api.github.com/"):
        raise ValueError(f"Unexpected pagination link host: {target!r}")
    return target


def fetch_releases() -> list[dict]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "markov-versions"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    releases: list[dict] = []
    url: str | None = RELEASES
    for _ in range(MAX_RELEASE_PAGES):
        if not url:
            return releases
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=30
        ) as response:
            page = json.load(response)
            if not isinstance(page, list):
                raise ValueError("GitHub releases response is not a JSON list.")
            for item in page:
                if not isinstance(item, dict) or not isinstance(item.get("tag_name"), str):
                    raise ValueError("GitHub releases entry is missing a string tag_name.")
            releases.extend(page)
            url = next_link(response.headers.get("Link"))
    if url:
        raise ValueError(
            f"GitHub releases pagination exceeded {MAX_RELEASE_PAGES} pages; "
            "release list is incomplete."
        )
    return releases


def describe_upstream(status: dict) -> tuple[str, bool]:
    pinned, newer = status["pinned"], status["newer"]
    line = f"OpenCode V{release_key(pinned)[0]}"
    kind = "compatible" if status.get("newer_architecture") else "stable"
    if newer:
        message = (
            f"OpenCode {pinned} is pinned, but {newer[-1]} is the newest {kind} {line} release "
            f"({len(newer)} newer: {', '.join(newer)}). Upgrade desktop/upstream.json first, "
            "in its own pull request."
        )
    else:
        message = f"OpenCode {pinned} is pinned and is the newest {kind} {line} release."
    if status.get("newer_architecture"):
        ceiling = ".".join(str(part) for part in OPENCODE_COMPATIBLE_CEILING)
        message += (
            f" {status['newer_architecture']} is on the Rust/Rune desktop line (v{ceiling}+); "
            "moving from Electron is a separate architectural migration."
        )
    if status["newer_major"]:
        message += (
            f" {status['newer_major']} starts a newer major line; moving is a separate decision."
        )
    return message, not newer


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--set", metavar="VERSION", help="Record VERSION (such as 0.2.0a6) everywhere first."
    )
    parser.add_argument("--tag", help="Also check that a release tag names the Markov version.")
    parser.add_argument(
        "--upstream",
        action="store_true",
        help="Also check that the pin is the newest compatible stable OpenCode release in its line.",
    )
    args = parser.parse_args(argv)
    if args.set:
        try:
            set_version(ROOT, args.set)
        except ValueError as error:
            parser.error(str(error))
    problems = version_problems(ROOT) + pin_problems(ROOT)
    if args.tag:
        problems += tag_problems(ROOT, args.tag)
    for problem in problems:
        print(problem, file=sys.stderr)
    current = True
    if args.upstream and (ROOT / "desktop/upstream.json").exists():
        pinned = json.loads(read(ROOT, "desktop/upstream.json"))["tag"]
        try:
            message, current = describe_upstream(upstream_status(pinned, fetch_releases()))
        except (OSError, ValueError) as error:
            sys.exit(f"Could not read OpenCode releases: {error}")
        print(message, file=sys.stdout if current else sys.stderr)
    if problems or not current:
        sys.exit(1)
    summary = f"Markov {project_version(ROOT)} is recorded consistently"
    if (ROOT / "desktop/upstream.json").exists():
        pinned = json.loads(read(ROOT, "desktop/upstream.json"))["tag"]
        summary += f"; every OpenCode reference matches {pinned}"
    print(summary + ".")


if __name__ == "__main__":
    main()
