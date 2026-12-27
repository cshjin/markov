# Working on Markov

- Read `GLOSSARY.md` and `docs/architecture.md` for the domain boundaries.
- Install Python dependencies with `uv sync --all-extras`; use `uv run` for Python commands.
- Web sources live in `web/src`; use `npm --prefix web run build` and `npm --prefix web run lint`.
- Documentation uses MkDocs; run `uv run --group docs mkdocs build --strict` after documentation changes.
- Authorization belongs in `policy.py` and the server, including every new read route.
- Checkpoints, artifact contents, decisions, and input manifests are immutable publications. Changes produce new versions.
- A mention is not a work request. A successful execution is not human acceptance or independent verification.
- Runner credentials are separate from human and model credentials. Never put tokens in task context or test fixtures.
- Keep all synchronous database work off the ASGI event loop. SQLite writer lock waits must not stall HTTP dependency cleanup.
- Run the tests related to a change. Critical permission, state-machine, transport, or persistence changes need integration coverage.
- `uv run pytest` uses a deterministic adapter. `scripts/verify_live.py --demo` is an explicit real-service check.
- Keep `docs/` focused on maintained user and developer documentation.
- Markov has one version. Change it only with `uv run python scripts/versions.py --set VERSION` in a release commit, and tag that commit `v<VERSION>` or `v<VERSION>-<channel>.<n>`; `scripts/versions.py --tag TAG` must pass.
- MarkovStudio follows the newest compatible stable OpenCode V2 release on the Electron line (below `v2.6.0`); adopting the `v2.6.0+` Rust/Rune desktop rewrite is a separate architectural migration (tracked in #76). Before desktop work or a release, run `uv run python scripts/versions.py --upstream`; if the pin is behind on the compatible line, upgrade `desktop/upstream.json` and every reference the script checks first, in a pull request of its own. Release notes name the OpenCode version a build includes.
