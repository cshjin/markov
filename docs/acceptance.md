# Human Acceptance Checklist

This page consolidates the remaining maintainer-acceptance and external-environment gates
across the open issues on `main` (Alembic head `0025`, OpenCode `v2.6.7` Rust/Rune desktop).
Automated verification and live local OpenAI-compatible (`localhost:11434/v1`) sandbox checks cannot substitute
for human judgment, native Windows/macOS execution, real HPC Slurm allocations, or paired
team trials.

## Automated & Live Sandbox Baseline

Verified on Linux (Perlmutter) and in live maintainer web/desktop testing:

| Check | Result |
| --- | --- |
| `uv run pytest -q` (SQLite, 772 collected) | **767 passed** (5 PostgreSQL-only concurrency tests skipped), **0 failed** |
| `npm --prefix web run test:e2e` (Chromium + Axe WCAG 2.1 AA) | **84 tests across 35 spec files** (69-test full baseline + 15 new specs across PRs #110, #112, #114), **0 failed** |
| `npm --prefix desktop test` & `typecheck` | **10 passed** (Rune plugin contracts), **0 failed**; `tsc --noEmit -p rune-plugin/tsconfig.json` clean |
| `scripts/evaluate_collaboration.py` (C-01 – C-04) | **56 passed**, **0 failed** |
| `ruff check`, `ruff format --check`, `mypy src/markov` | Clean (197 Python files, 125 source modules) |
| `scripts/versions.py` & `--upstream` | Consistent (`0.2.0a5`, pinned Rust/Rune engine `v2.6.7`) |
| `markov export-api` vs `docs/openapi.json` | Exact match (0 diff) |
| `uv run --group docs mkdocs build --strict` | Clean |
| `scripts/verify_live.py --demo` (local OpenAI-compatible `llama3.2`) | 4/4 passed (CLI capture → MCP handoff → 3-round peer review with objection ledger → approved named recipe) |
| Live Chromium + local OpenAI-compatible (`localhost:11434/v1`) walkthroughs | Verified skills, standing requests auto-firing, brief cited summaries, draft handoffs, heterogeneous 3-model local OpenAI-compatible peer review (`gemma-4-31B-it` + `gpt-oss-120b` + `llama3.2`), `owner_only` teammate approval gate, artifact comment promotion, persistent onboarding hide, grouped Today inbox, Agent Audit drawer, `/outcomes` ledger, cross-DB `markov share`, local OpenAI-compatible section-targeted `proposed_edit` → diff-first draft → checkpoint publish, research-reference input drift, signed Slack `/markov` commands, instant audited agent suspension, comfortable `16px` typography + Exploration Team/Agent org strip & `@mention` assist (`#100`), Reddit-style threaded discussions (`#101`) + sort/fold/clamping/pagination (`#111`), Git/GitHub repo binding & line links (`#102`), agent boundaries & owner-approved live OpenCode session bridge (`#103`), expired-approval & portaled dialog-toast UX (`#109`), and live local OpenAI-compatible Mermaid SVG diagrams + offline bundled KaTeX math (`#113` + PR #115) (`0` CSP/page/CDN errors) |

---

## 1. Onboarding & Remote Access ([#51](https://github.com/cshjin/markov/issues/51))

The hidden setup card follow-up (persisting across desktop restarts) was resolved in PR #88 (`#81`, migration `0019`), both `docs/tutorial.md` and `docs/tutorial.zh-CN.md` were refreshed and command-verified in PR #97 (`#94`), and default typography, org strip, threaded/compact discussions, Git/GitHub links, agent boundaries, and scientific Mermaid + KaTeX rendering were refined from live Perlmutter compute-node web testing (PRs #104–#115).

- [x] **Laptop `ssh -J` tunnel:** Verified live from laptop through `ssh -J` into a Perlmutter compute node serving `uv run markov up --demo` with local OpenAI-compatible models.
- [x] **Live web UX & visual identity review:** Verified comfortable typography, navigation, discussion threading/folding/pagination, expired-approval handling, and Mermaid + LaTeX rendering in the browser.
- [ ] **First-time tutorial walk-through (optional final pass):** Read through [`docs/tutorial.zh-CN.md`](tutorial.zh-CN.md) / [`docs/tutorial.md`](tutorial.md) from a fresh user's perspective before closing `#51`.

---

## 2. MarkovStudio v0.2 Research Workbench ([#25](https://github.com/cshjin/markov/issues/25) – [#37](https://github.com/cshjin/markov/issues/37))

All engineering follow-ups (including studio gap tests in PR #69, commit-time `event_seq` / ADR 0005–0007 reconciliation in PR #70, and research references in input drift in PR #97) are merged on `main`.

Run the reproducible preview from `main` following [`docs/studio.md`](studio.md) / [`docs/studio.zh-CN.md`](studio.zh-CN.md):

- [ ] **#26 / #27 (Boundaries & pairings):** Confirm terminology, permission matrix, working-copy pairing pause/resume/revoke, and stale-version messages.
- [ ] **#28 / #29 (Publications & runs):** Confirm publishing/versioning problems, contracts, candidates, metrics, specs, and the run/attempt/parse/validity/human-review separation.
- [ ] **#30 / #31 / #32 (Campaigns, figures & handoffs):** Approve, pause, resume, and stop a campaign; inspect scatter/line figure provenance & annotations; hand an annotated figure to an agent, record a decision, publish a research checkpoint, and verify `research_publication_superseded` / `research_annotation_added` drift.
- [ ] **#33 / #34 (Local numerical & Slurm adapter):** Review bounded local execution + result validation and Slurm submission intent / reconciliation / revoked-monitor recovery.
- [ ] **#35 / #36 / #37 (Browser, CLI/MCP & recovery):** Confirm matching CLI/browser IDs & versions, disconnect/offline retry behavior, and the backup/recovery runbook.

---

## 3. MarkovStudio Native Desktop ([#40](https://github.com/cshjin/markov/issues/40) – [#48](https://github.com/cshjin/markov/issues/48))

The desktop has migrated from Electron (`v2.5.1`) to the **OpenCode `v2.6.7` Rust/Rune** native architecture ([#116](https://github.com/cshjin/markov/issues/116), [ADR 0012](adr/0012-opencode-rune-migration.md)) with zero-ZIP x64 installers across Linux, Windows, and macOS (`.github/workflows/desktop-rune.yml`, `scripts/install.sh`, `scripts/install.ps1`).

**Before upgrading an existing Electron (`v2.2.5` / `v2.4.2` / `v2.5.1`) home:** turn off **Settings → General → Keep running in the background**, quit MarkovStudio completely, and back up `~/.markov` (`%USERPROFILE%\.markov` on Windows).

- [ ] **#41 / #42 (Pin, isolation & local sidecar):** Launch personal research offline, quit and restart, confirm data persists and a second start is refused cleanly while host OpenCode data stays untouched.
- [ ] **#43 / #44 / #45 / #46 (Connections, selective publication, native worker & capabilities):** Run a two-account check covering device sign-in, switching Local/Remote locations, selective publication preview, native task execution & cancellation, and the capability directory.
- [ ] **#47 / #48 (Windows x64 & macOS x64 installers):** Run `.github/workflows/desktop-rune.yml` on GitHub Actions to publish and verify native Windows `setup.exe` (`install.ps1`), Linux `.AppImage`/`.tar.zst`/`.deb`, and macOS `.dmg`/`.tar.zst` (`install.sh`), and decide Apple Developer ID / Authenticode signing priorities.

---

## 4. External Pilot & Production Gates ([#21](https://github.com/cshjin/markov/issues/21), [#38](https://github.com/cshjin/markov/issues/38), [#39](https://github.com/cshjin/markov/issues/39))

These gates require external site credentials, participants, or deployment environments:

- [ ] **#38 (Pilot gate):** Provide a real team scientific contract and run one authorized facility job under a real Slurm site, account, and allocation.
- [ ] **#39 (Production gate):** Validate team identity/TLS/reverse-proxy deployment, isolation boundaries, heterogeneous OS runners, and operational backup/restore drills.
- [ ] **#21 (Comparative trial & paired pilot):** Confirm two participants, schedule, A/B task cards, and model/environment names (see [`docs/paired-trial.md`](paired-trial.md)).

---

## 5. Product Trackers ([#55](https://github.com/cshjin/markov/issues/55), [#56](https://github.com/cshjin/markov/issues/56))

Every adopted feature from `#56` (`#57`–`#62`) plus its top deferred items (`#81`, `#82`) and all major engineering deliverables from `#55` (`#81`, `#83`, `#84`, `#91`, `#92`, `#93`) have shipped on `main`.

- [ ] **#55:** Optional periodic check of Microsoft Copilot Workspaces availability and live Slack workspace test with real `xapp-` / `xoxb-` tokens (`docs/slack.md`).
- [ ] **#56:** Optional periodic re-check of Multica & Bloome and decision on whether to explore mid-run steering in a future cycle.
