# Fixed inputs and two truthful execution profiles

Markov provides hosted `shared_only` agents and explicitly enrolled `owner_managed`
connectors. Hosted agents receive authorized, frozen shared context and have no
shell or filesystem tools. Connectors can invoke locally configured named recipes;
the owner approves the exact recipe and input manifest before it is claimed.
Remote messages never become shell strings.

An ordinary user-owned process cannot offer an operating-system sandbox on every
supported host. Consequently, recipe output is labeled self-reported and the
profile is never described as platform-isolated. This trades transparent remote
control for an auditable, bounded contract that can be implemented and tested now.

Published checkpoints, task input manifests, approvals, and execution attempts
have separate identities. Expired attempts enter reconciliation; they are never
silently replayed. A person's acceptance is separate from execution success and
evidence strength. A later isolated-runner adapter must demonstrate its boundary
before acquiring a stronger trust label.
