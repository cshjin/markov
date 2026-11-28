# Research preview threat model

Scope: collaboration/local-research preview `0.2.0a1`, with trusted server operators
and explicitly installed domain adapters. Existing [security boundaries](../security.md)
continue to apply.

| Boundary / failure | Enforced behavior | Evidence |
| --- | --- | --- |
| Cross-project or restricted-space IDOR | Current team/project/audience checks for publications, runs, figures, files, downloads, exports and streams | Catalog/delivery/transport tests |
| A mention/comment becomes execution | Annotation and analysis requests are separate from approved finite campaigns | Cross-user browser and handoff tests |
| Shared text supplies executable commands | Installed domain registry; Slurm argv comes from a locally reviewed fingerprinted profile | Adapter/configuration tests |
| Stale approval or changed publication | Exact manifest hashes, versions, scoped references and content integrity checks | Catalog/campaign/delivery tests |
| Concurrent budget consumption | Campaign locks, transactional reservations, independent units and unknown usage | SQLite and PostgreSQL campaign tests |
| Lost runner repeats side effects | Lease/epoch fencing, uncertain outcomes and durable output uploads | Execution recovery tests |
| Submission timeout duplicates a job | Server intent, exclusive local journal, operation-comment reconciliation | Facility protocol tests |
| Cancellation mistaken for completion | Request, sent action, scheduler observation and collection are separate | Facility cancellation tests |
| Figure XSS or executable transforms | Closed declarative schema, text rendering and escaped SVG primitives | Figure and Chromium tests |
| Misleading scientific evidence | Origin, execution, parser, validator, validity, reproduction and acceptance are separate | Result/figure/handoff tests |
| Offline actions replay on reconnect | Immediate mutation failure, no automatic retry | Browser offline test |
| Late event commits are skipped | Snapshot-relative cursor validation and authoritative-state reset | Event replay/SSE tests |

## Execution and credential limits

Owner-managed means the platform controls what it accepts and dispatches, not every
action on the owner's host. A prompt, working copy or Git worktree is not an OS
sandbox. Installed plugins and reviewed local argv profiles are trusted executable
components. Only the bounded built-in numerical example is supplied for local
scientific computation. Slurm/code/test wrappers remain subject to site and owner
execution policies.

Platform, runner and model credentials are separate. Scientific input packages and
shared manifests exclude tokens and full local path bindings. Raw results can
still contain content supplied by their author; explicitly review what you publish.
Remote URL fetching, arbitrary executable chart transforms and plugin downloads
from shared JSON are not implemented.

A human API credential is bearer authority, including when deliberately installed
in a delegated client. MCP omits human approval/decision tools, and its standard
client source is rejected for those research actions. This does not turn a
possessed human token into cryptographic proof of a physical human's presence.
Deployment-specific OIDC/native device authorization and stronger human-action
assurance are part of the production identity gate.

## Remaining release gates

The domain reviewer must approve the actual scientific contract and comparison
rules. The facility user must authorize and verify the actual account, allocation,
site version and operations. Production readiness also needs independently reviewed
isolation, authentication, deployment/data policies, Windows/macOS trials and a
production-like restore exercise. These are tracked in
[#38](https://github.com/cshjin/markov/issues/38) and
[#39](https://github.com/cshjin/markov/issues/39).
