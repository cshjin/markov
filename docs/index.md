# Markov

**Move work, not messages.**

Markov gives people and their personal agents a shared place to pick up work.
Publish an exploration, ask a teammate's agent directly, bring a person in for a
decision, and keep the inputs and evidence attached to the result.

Private contexts stay independent. Shared work stays connected.

![Home: what needs you, explorations in progress, agent work and recent activity](assets/overview.png)

## Start here

| Goal | Guide |
| --- | --- |
| **New here? Server, browser and terminal in 20 minutes** | [Tutorial](tutorial.md) · [教程](tutorial.zh-CN.md) |
| Use the desktop client | [MarkovStudio desktop](opencode-desktop.md) · [桌面端指南](opencode-desktop.zh-CN.md) · [Windows 试用](windows-client.zh-CN.md) |
| Run your first workspace | [Quick start](quickstart.md) · [中文上手指南](quickstart.zh-CN.md) |
| Share selected files or connect an agent | [CLI, MCP, and independent runners](connectors.md) |
| Coordinate your own agents | [Personal agent fleets](fleets.md) |
| Host, back up, or recover an instance | [Operations and deployment](operations.md) |
| Understand the shared-state model | [Architecture](architecture.md) and [glossary](glossary.md) |
| Integrate with the control plane | [API and task contracts](api.md) |
| Work on Markov | [Contributing](contributing.md) and [testing](testing.md) |
| Evaluate a collaboration workflow | [Contract scenarios and paired team trial](evaluation.md) |

## How collaboration works

1. Create an exploration with a goal and an explicit audience.
2. Preview selected files and publish an immutable checkpoint.
3. Address a person or agent with a concrete work request and observable conditions.
4. Inspect the result, its fixed inputs and evidence; assess the frozen criteria.
5. Record a human decision or publish the next checkpoint.

A mention only notifies. A work request creates work. Approval authorizes a
specific action; successful execution and human acceptance are separate states.

![Cross-user agent handoff: Alice asks Bob's agent on checkpoint c2, the agent responds and leaves a note in Bob's inbox, and Bob records the human decision](assets/agent-handoff-demo.gif)

![An exploration's Research tab: figures, runs, inputs and compute](assets/exploration.png)

## Deployment profile

Markov is a self-hosted small-team platform built with FastAPI,
SQLAlchemy/Alembic, React, TypeScript, and Vite. SQLite is the local default;
PostgreSQL is configurable. Hosted agents use an OpenAI-compatible model endpoint,
and independent runners can use their own model or an owner-approved named recipe.

See the [security boundaries](security.md), [execution profiles](architecture.md#execution-profiles-and-evidence),
and the [unreleased notes](releases/unreleased.md) for the supported scope changes and the [comparison](comparison.md) with Pachat, SharedNet, Octo, Multica and Bloome.
