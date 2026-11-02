# Verification record

For the subsequent issue/PR review and expanded regression coverage, see
[the 2026-11-01 follow-up review](reviews/2026-11-01-agent-review.md).

This report distinguishes executed checks from supported interfaces and future
extensions. It is an engineering acceptance record, not an independent security
certification or a claim of arbitrary scale.

## Local automated checks

Environment: NERSC Perlmutter Linux, CPython 3.12.12, Node 24.15.0. All dependencies
and browser binaries were installed in user space, without sudo.

| Check | Observed result |
| --- | --- |
| Python/API/connector suite | **45 passed** |
| Playwright browser suite | **7 passed** |
| Ruff lint and formatting | Passed |
| mypy | Passed |
| TypeScript and Vite production build | Passed |
| ESLint | Passed, no warnings |
| Prettier | Passed |
| Git whitespace check | Passed |

The Python suite covers project/tenant and audience isolation; draft privacy;
stale publication; exact approval; mentions versus tasks; atomic competing claims;
token revocation; cached authorization freshness; cancellation confirmation;
expired leases and reconciliation; replay-resistant invitations; capture races and
unsafe paths; byte limits; bounded real subprocesses; actual outbound HTTP execution;
MCP stdio discovery/read/handoff; human-response continuation; prompt budgets; complete
history export; and SQLite backup/restore.
Malformed/non-finite connector metrics are rejected before they can make shared
results unrenderable or incompatible with PostgreSQL.

The browser suite covers two-person participation, actual UI request/result/checkpoint
handoffs, approval from the inbox, new-account onboarding, search, all exploration
views, and a 390 px mobile viewport. The accessibility test checks the dashboard,
exploration, request dialog, people/agents, and settings against Axe's WCAG 2/2.1
A/AA rules. **No serious or critical automated findings** were reported in those
views. This does not replace assistive-technology testing.

## Explicit real-service acceptance

Command:

```bash
uv run python scripts/verify_live.py --demo --url http://127.0.0.1:8000
```

Completed at **2026-10-31 03:00:29 UTC** (October 30 in the implementation host's
local timezone). This used a separate verification project and fictional source
files; it did not publish private conversations or the developer's repository.

Observed sequence:

1. Created a local Git fixture, committed its baseline, changed one tracked file,
   and selected a new untracked file.
2. The actual CLI captured and published those final contents to checkpoint c1.
3. An actual MCP stdio client submitted work as the colleague's delegated identity.
4. `muse-spark-bf16` performed **three real calls**: draft, agent peer review, and
   synthesis. The result included Chinese analysis and source references.
5. The colleague requested a registered local recipe. The owner's CLI approved
   its exact action and input manifest.
6. The actual outbound runner verified both local input hashes, executed the
   configured Python command, and reported **exit code 0**.
7. A follow-up checkpoint was published. Verification runners were paused/revoked
   and temporary client tokens were revoked.

| Measurement | Recorded value |
| --- | --- |
| Model | `muse-spark-bf16` |
| Model rounds | 3 |
| Aggregate input tokens | 4,264 |
| Aggregate output tokens | 5,958 |
| Cost using the configured free endpoint prices | $0.00 |
| Model evidence | `shared_context`, no experiment run |
| Recipe evidence | `self_reported`, exit code 0 |
| Matching local inputs | `check.py`, `contract.md` |

The two published manifest hashes were:

```text
c1 762baced10ff868f9e96c0a0a4528f2022e3a0bb2c9d7f05ee3298c98a955074
c2 26f5de0c24c6941363fd2b1701ec89737c1faca9b9a190f5eff6c69d3c14e210
```

The local acceptance record is under
`.markov/verification/20261031T025855/report.json`. The corresponding archived
verification exploration is `74d5f9e10a5e4f4b8ad8af26c8ecc9ee` in the **Connector
verification** project. These local data files and credentials are excluded from Git.

## Continuous integration

[The CI workflow](../.github/workflows/ci.yml) runs Python checks on Linux, macOS,
and Windows, the same API contract on PostgreSQL 16, and the browser suite on Linux.
Live model calls are never part of CI. Current run status is available in
[GitHub Actions](https://github.com/cshjin/markov/actions/workflows/ci.yml).

**All five jobs passed** in [run 41164465300](https://github.com/cshjin/markov/actions/runs/41164465300),
verifying code commit `c25688fa80f4e3244477f1455cda0bd99799b3ee`:

| CI environment | Observed result |
| --- | --- |
| Linux / Python | 45 passed; lint, formatting, typing, and CLI version passed |
| macOS / Python | 45 passed; lint, formatting, typing, and CLI version passed |
| Windows / Python | 44 passed, 1 explicitly skipped; lint, formatting, typing, and CLI version passed |
| PostgreSQL 16 | 44 passed, 1 explicitly skipped |
| Linux / web | Build, lint, formatting, and all 7 browser/accessibility tests passed |

Windows skips the POSIX symlink-creation case; PostgreSQL skips the SQLite-specific
native backup command. The relevant supported paths still run actual HTTP, MCP
stdio, and local subprocess tests. Python tests report an upstream Starlette/httpx
deprecation warning; it does not affect their results.

Source and wheel distributions were also built successfully with `uv build`.

## Scope of the evidence

- The real-model/real-runner end-to-end record above is from Linux.
- MCP protocol transport was exercised with the SDK client; individual proprietary
  desktop applications and their background wake/resume behavior are not certified.
- Named recipes are owner-managed. No OS sandbox or independent reproduction label
  is provided by the current adapter.
- The hosted peer review uses separate roles on the configured model, not independent
  model providers or independent experiments.
- High availability, large-scale load, enterprise identity, external GitHub side
  effects, and large-object storage are outside this acceptance record.
