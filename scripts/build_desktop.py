"""Build zero-ZIP x64 MarkovStudio Rust/Rune desktop installers.

Delegates to `scripts/build_rune_desktop.py` using the canonical `desktop/upstream.json`
pin so `scripts/build_desktop.py` remains the single top-level entry point for native
desktop packaging across Linux x64, Windows x64, and macOS x64.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import build_rune_desktop
from prepare_opencode import DEFAULT_PIN, ROOT


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / ".markov/opencode-source")
    parser.add_argument("--output", type=Path, default=ROOT / ".markov/releases/rune")
    parser.add_argument(
        "--pin",
        type=Path,
        default=Path(DEFAULT_PIN),
        help="Upstream Rune pin JSON (defaults to desktop/upstream.json).",
    )
    parser.add_argument(
        "--target",
        action="append",
        help="Repeatable output target (Windows: setup.exe, tar.zst; Linux: tar.zst, AppImage, deb; macOS: dmg, tar.zst). ZIP is disabled.",
    )
    parser.add_argument(
        "--profile", choices=["release", "release-thin", "dev"], default="release-thin"
    )
    parser.add_argument("--channel", choices=["local", "dev", "beta", "stable"], default="local")
    parser.add_argument("--browser-engine-dir", type=Path, default=None)
    parser.add_argument("--cli-bin", type=Path, default=None)
    parser.add_argument("--skip-smoke", action="store_true")
    args = parser.parse_args()
    build_rune_desktop.build(
        args.source.resolve(),
        args.output.resolve(),
        pin_path=args.pin,
        targets=args.target,
        profile=args.profile,
        channel=args.channel,
        browser_engine_dir=args.browser_engine_dir,
        cli_bin=args.cli_bin,
        verify=not args.skip_smoke,
    )


if __name__ == "__main__":
    main()
