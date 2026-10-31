# Markov

**Move work, not messages.**

Multi-user Agent Relay for Knowledge, Orchestration, and Verification.

A shared workspace for people and their personal agents: publish an exploration,
ask each other directly, delegate bounded work, and trace results to their evidence.
Private contexts stay independent. Shared work stays connected.

## Implementation

Markov is being built from the [design baseline](team-agent-collaboration-platform-design.md)
and [original product conversations](team-agent-ai-conversation.md). See the
[implementation plan](docs/implementation-plan.md) and [architecture decision](docs/adr/0001-self-hosted-control-plane.md).

The development stack is Python 3.11+ / uv, FastAPI, SQLAlchemy, and React / TypeScript.
Local setup is designed to run without sudo or Docker. Full setup and verification
instructions are added with each working slice.
