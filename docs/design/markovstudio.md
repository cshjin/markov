# MarkovStudio v0.2 implementation baseline

MarkovStudio extends Markov's shared work into computational research: fixed
experiment inputs → bounded computation → interpretable figures → team decisions.
This adaptation follows the maintainer-supplied **MarkovStudio Design Spec
v0.2-design (2026-11-06)** and its companion conversation. The specification's
scientific and facility examples are requirements to validate, not evidence of
deployed capability. Delivery is tracked in [issue #25](https://github.com/cshjin/markov/issues/25).

## Repository fit and gaps

Baseline: `e4f8860` on `origin/main`; 174 deterministic Python tests passed before
implementation. The stack is FastAPI, SQLAlchemy/Alembic, SQLite/PostgreSQL and
React/TypeScript. Preserve these boundaries and the existing `/v1` interfaces.

| Design area | Existing module | Incremental work | Issue |
| --- | --- | --- | --- |
| People, projects, research spaces | `models.py`, `policy.py`, `api/projects.py` | Reuse exploration identity and audience | [26](https://github.com/cshjin/markov/issues/26) |
| Outbound enrollment and working copies | `api/agents.py`, `runner.py` | Explicit opaque working copies and pairing scope/lifecycle | [27](https://github.com/cshjin/markov/issues/27) |
| Contract, problem, candidate, metric, spec | Immutable artifact/checkpoint pattern | Typed immutable scientific publications | [28](https://github.com/cshjin/markov/issues/28) |
| Run and result evidence | Task attempts and evidence | Separate scientific runs, attempts, raw results and validity | [29](https://github.com/cshjin/markov/issues/29) |
| Finite exploration | Fleet limits and approval hashes | Campaign manifests, reservations and stopping conditions | [30](https://github.com/cshjin/markov/issues/30) |
| Figures | Text artifacts | Versioned comparisons, semantic annotations and exports | [31](https://github.com/cshjin/markov/issues/31) |
| Research handoffs | `tasks.py`, `collaboration.py` | Exact research references and resumable checkpoints | [32](https://github.com/cshjin/markov/issues/32) |
| Local numerical execution | Owner-managed named recipes | Trusted installed domain adapter, bounded numerical example | [33](https://github.com/cshjin/markov/issues/33) |
| Facility lifecycle | No facility backend | Operation journal, Slurm connector, reconciliation | [34](https://github.com/cshjin/markov/issues/34) |
| Browser | `web/src/pages/Workspace.tsx` | Research workspace views and graph-to-request flow | [35](https://github.com/cshjin/markov/issues/35) |
| Multiple entry points | CLI, MCP, periodic refresh | Studio commands/tools and resumable event feed | [36](https://github.com/cshjin/markov/issues/36) |
| Operational readiness | Backup/export, CI, security docs | Research-aware export, migration and acceptance guide | [37](https://github.com/cshjin/markov/issues/37) |

## Domain and authority

The existing exploration is the research space's collaboration boundary. A local
directory is a working copy, with an opaque identifier. Changing directories
requires a new pairing. A Task coordinates people/agents; a Run computes a frozen
scientific specification; a FacilityJob tracks a scheduler submission. Their
identifiers, lifecycle, evidence and acceptance are distinct.

| Action | Required authority |
| --- | --- |
| Read research publications, runs, figures or exports | Current team/project membership and research-space audience |
| Publish research definitions, imported results or annotations | Current participant; origin remains explicit |
| Authorize, pause or revoke pairing | Bound runner's owner with current space access |
| Approve finite compute plan | Execution/pairing owner, exact manifest and unexpired scope |
| Consume budget or start an attempt | Approved plan, active pairing, fixed inputs, atomic reservation |
| Report paired execution | Bound runner credential, current attempt and epoch |
| Submit/cancel facility work | Explicit approved action and the user's actual facility authority |
| Record a scientific decision | Authenticated participant; checkpoint acceptance remains owner-only |

Every new read path goes through `policy.py`. Objects carry team/project/space
scope; references must match that scope. Publications are never overwritten.
Scientific validity, human acceptance and independent reproduction are separate.

## Acceptance slice

1. Connect an enrolled runner using an opaque working-copy identifier.
2. Publish a contract, problem, candidate, metrics and frozen specification.
3. Propose a finite campaign and inspect its exact approval manifest.
4. Approve bounded work; execute the installed local example or explicitly import
   externally produced results with their actual origin.
5. Compare at least two results in scatter/line views, inspect exclusions and units.
6. Another participant annotates a result and directly requests agent analysis.
7. Record a decision and publish a research checkpoint another person can inspect.

Integration coverage exercises ACL isolation, expiry/revocation, competing claims,
stale versions, idempotency, budget races, missing/invalid output, ambiguous
submission and unconfirmed cancellation. Browser tests check that view interactions
do not submit computations. Migrations are tested against the previous schema;
existing collaboration tests remain the regression baseline.

## External acceptance inputs

[Issue #38](https://github.com/cshjin/markov/issues/38) requires the team's real
Hamiltonian/encoding entry point, domain reviewer, metric/reference definitions,
approved execution identity/allocation, data sharing policy and a real facility
trial. A small numerical example establishes the software path only.

[Issue #39](https://github.com/cshjin/markov/issues/39) tracks deployment-specific
OIDC, independently reviewed execution isolation, actual Windows/macOS testing,
security review and production restore evidence. Until those gates are satisfied,
the delivery is a **collaboration/local-research preview**, with owner-managed
execution and an experimental facility connector.

## Reversible delivery

Work happens on `studio/v0.2` in `.worktree/studio-v0.2`. Each implementation issue
gets a focused commit and an immutable branch reference. Acceptance does not follow
automatically from a passing test or closed execution.

Revert code in reverse dependency order using `git revert <commit>`. Database
changes are additive. Take a consistent backup before upgrading a deployment;
prefer code rollback with retained tables or forward recovery. Downgrading an
empty test database is tested, but deleting published research rows is not a
data-preserving operational rollback. The original checkout and its database are
separate from this development worktree.
