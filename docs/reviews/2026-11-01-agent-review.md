# Follow-up agent review — 2026-11-01

## Assessment

All five reported issues identify valid improvements. Issues #1–#2 address
performance/diagnostics; #3–#5 are useful product enhancements. None needed to be
closed as an invalid report. The submitted implementations required additional
work before merge, beyond simply making the original CI failures green.

| Issue / PR | Review finding | Resolution |
| --- | --- | --- |
| [#1](https://github.com/cshjin/markov/issues/1) / [#6](https://github.com/cshjin/markov/pull/6) | Workspace filtering helps, but still hydrates unrelated pending inbox items; optional scope can fall back to a broad scan. Empty `IN` already has correct SQLAlchemy semantics. | Exact task/request reference matching in SQL, mandatory task workspace scope, preserved recipient/kind boundaries, and tests for hydration and avoided empty-workspace queries. |
| [#2](https://github.com/cshjin/markov/issues/2) / [#7](https://github.com/cshjin/markov/pull/7) | Upstream error bodies can echo credentials even if response headers are not copied. Truncating first can leak a key prefix. | Redaction before truncation, bounded textual diagnostics, configured/encoded credential and header-echo protection, no HTML/debug-object dumps, and actual provider-to-failed-task coverage. |
| [#3](https://github.com/cshjin/markov/issues/3) / [#8](https://github.com/cshjin/markov/pull/8) | Raw LIKE patterns change literal `%`/`_` semantics; outcomes and exact historical navigation were incomplete. | Escaped SQL predicates, bounded column projections, task outcome search, current ACL checks, checkpoint/version references, and an authenticated exact-message reader. |
| [#4](https://github.com/cshjin/markov/issues/4) / [#9](https://github.com/cshjin/markov/pull/9) | The quadratic LCS matrix can exhaust memory; independently filtered Split columns misalign unchanged lines; folding and edge cases were missing. | Bounded Myers diff, paired rows and gaps, ordered Unified view, context folding, newline/empty-file handling, source-download fallback, and browser accessibility/mobile coverage. |
| [#5](https://github.com/cshjin/markov/issues/5) / [#10](https://github.com/cshjin/markov/pull/10) | `lstrip` is not safe path validation; files-only export loses provenance/deletions and modes. | Validated, integrity-checked streamed ZIP with separate metadata and `files/` payloads, original modes, version pinning, and deletion-only support. |

Detailed findings and verification notes are recorded as comments on the
corresponding PRs. The original publication path already blocked most unsafe
filenames; the archive review strengthened the new export boundary rather than
claiming that ordinary published artifacts already enabled a path-traversal attack.

## CI root causes

The original failures were format gates:

- PRs #7, #8, and #10: `ruff format --check`.
- PR #9: `npm run format:check` (Prettier).
- PR #6 was already green, but its new behavior lacked regression coverage.

The gates were retained. No failed tests or checks were disabled to obtain a green
result. The diff work also uncovered contrast issues in the existing artifact
dialog, which were corrected and checked in the actual comparison view.

## Integrated local verification

After combining the reviewed changes:

- **76 Python/API/connector tests passed.**
- **16 Playwright tests passed**, including the original collaboration journeys,
  exact search targeting, diff behavior/budgets, mobile layout, accessibility,
  and real browser ZIP downloads.
- Ruff lint/format, mypy, ESLint, Prettier, and the production web build passed.
- OpenAPI was regenerated for the added message and archive endpoints.

Tests used isolated temporary databases and deterministic model fixtures. The
review did not require paid or live model calls. Existing historical live-model
acceptance remains in [the v0.1.0 verification record](../verification.md).

## GitHub verification and disposition

PRs **#6, #7, #8, #9, and #10 were merged** after all five checks passed at their
reviewed heads. Issues **#1–#5 were closed as completed** by those merges.

The combined main-branch code at
`04b8bdabb519fb23192aca4cbc4503876970e9f5` passed
[CI run 41367994552](https://github.com/cshjin/markov/actions/runs/41367994552):

| Job | Result |
| --- | --- |
| Python / Linux | Passed |
| Python / macOS | Passed |
| Python / Windows | Passed |
| PostgreSQL contract | Passed |
| Web / browser E2E | Passed |

The final review record changes documentation only; the tested code is identified
above so its evidence remains tied to an exact revision.

## Important interpretation

The archive is a selected checkpoint, not a full repository reconstruction.
`manifest.json` contains the exact canonical bytes matching its recorded hash;
`checkpoint.json` supplies identity/version/publication metadata. Payload files
live under `files/` to avoid collisions with author files named after the metadata.
Explicit deletions are recorded, not executed when an archive is downloaded.

Inline diffs have explicit resource/display limits and preserve the original
source downloads. A fallback is shown instead of an unbounded browser allocation
or a fabricated zero-change result.
