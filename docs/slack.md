# Slack app

Connect a single workspace-level Slack App (`@Markov`) to your Markov hub so collaborators can
check exploration status, file bounded work requests with `/markov`, receive concise threaded
summaries, and approve exact frozen manifests without leaving Slack.

Markov remains the sole system of record:

- **Slack workspace membership grants zero access.** Every person links their Slack user to
  their Markov account with a short-lived, one-use code (stored only as a SHA-256 hash).
- **A mention is not a work request.** Plain `@mentions` and channel messages in bound channels
  only record discussion in Markov and never start agent tasks.
- **Approvals stay version-bound.** Approve/Decline buttons carry the exact `approval_id` and
  `manifest_sha256` and can only be resolved by the named agent owner.
- **Summaries and hub links by default.** Slack messages never dump raw artifact contents or
  private runtime conversations.

See [ADR 0014](adr/0014-slack-app-integration.md) for the security and architectural design.

## 1. Create the Slack App from the manifest

Generate a manifest (contains zero tokens or secrets):

```bash
# Recommended for HPC nodes, laptops, and firewalled networks (no public inbound URL needed)
uv run markov slack manifest --mode socket

# Or for a public HTTPS Markov hub using signed HTTP webhooks
uv run markov slack manifest --mode http --app-url https://markov.example.org
```

You can also copy the manifest directly from **People & agents** or **Settings & connections**
in the web app, or use [`examples/slack-app-manifest.yaml`](https://github.com/cshjin/markov/blob/main/examples/slack-app-manifest.yaml).

In Slack's [App Portal](https://api.slack.com/apps):

1. Choose **Create New App → From an app manifest**, select your workspace, and paste the YAML.
2. Under **OAuth & Permissions**, install the app and copy the **Bot User OAuth Token** (`xoxb-…`).
3. Under **Basic Information → App Credentials**, copy the **Signing Secret** (required for HTTP
   webhook mode).
4. For **Socket Mode**, under **Basic Information → App-Level Tokens**, create a token with the
   `connections:write` scope (`xapp-…`).

## 2. Configure the server (`.env`)

All Slack credentials live strictly on the Markov server and are never exposed in `/v1/config`,
`/v1/slack/status`, manifests, events, or task context:

```dotenv
# Server-side Slack credentials (keep .env chmod 600; never commit tokens)
MARKOV_SLACK_BOT_TOKEN=xoxb-...
MARKOV_SLACK_SIGNING_SECRET=...
MARKOV_SLACK_APP_TOKEN=xapp-...
MARKOV_SLACK_SOCKET_MODE=true
```

For Socket Mode deployments, both `MARKOV_SLACK_APP_TOKEN` (`xapp-…`) and
`MARKOV_SLACK_BOT_TOKEN` (`xoxb-…`) are required. Start the outbound listener alongside
`markov serve`:

```bash
uv run markov slack socket
```

For public HTTPS deployments without Socket Mode, both `MARKOV_SLACK_SIGNING_SECRET` and
`MARKOV_SLACK_BOT_TOKEN` are required. Slack posts signed webhooks directly to:

- `POST <MARKOV_APP_URL>/v1/slack/commands`
- `POST <MARKOV_APP_URL>/v1/slack/events`
- `POST <MARKOV_APP_URL>/v1/slack/interactions`

Every HTTP webhook verifies `X-Slack-Signature` and `X-Slack-Request-Timestamp` in constant time
within a 5-minute replay window, acknowledges well inside Slack's 3-second deadline (offloading
event processing and outbound `chat.postMessage` calls to background tasks), and deduplicates
retries and paired `app_mention`+`message` deliveries durably in `slack_deliveries`.

### Deployment ownership for threaded notifications

Outbound Slack thread delivery (`SlackNotifier`) runs automatically in:

- `markov serve` / `markov up` when `MARKOV_EMBEDDED_WORKER=true` and `MARKOV_SLACK_BOT_TOKEN` is set,
- `markov worker` when `MARKOV_EMBEDDED_WORKER=false` (split API/worker deployments) and `MARKOV_SLACK_BOT_TOKEN` is set, and
- `markov slack socket` (Socket Mode deployments).

Because every outbound post acquires a short transactional lease immediately before its HTTP call
(`claim_token` + `claim_expires_at`, using `FOR UPDATE OF slack_thread_links SKIP LOCKED` on
PostgreSQL) and records a non-empty `slack_thread_ts` and `last_notified_status` only after
`chat.postMessage` succeeds (backing off failed links for 30 s so they never starve healthy links),
running `markov up` alongside `markov slack socket` or running multiple workers never double-posts,
and transient Slack API failures are automatically retried without losing approval buttons or
thread root timestamps.

## 3. Link your Slack identity

1. Open **People & agents** or **Settings & connections** in Markov and click
   **Generate link code**.
2. Copy the one-use command (valid for 15 minutes) and run it in Slack:

```text
/markov link MK-XXXXX-XXXXX
```

You can unlink your Slack identity at any time from Markov (**Unlink** button or
`DELETE /v1/slack/identities/{id}`).

## 4. Bind a Slack channel to an exploration

Only the **exploration owner** or **project owner** can bind a channel:

1. Open the exploration in Markov and click the **Slack channel bindings** (`#`) button in the
   exploration header.
2. Enter your Slack **Team ID** (`T…` or `E…`), **Channel ID** (`C…` or `G…`), and optional
   display label, then click **Bind Slack channel**.
3. Invite `@Markov` into that Slack channel (`/invite @Markov`).

Binding a channel never widens a restricted exploration's audience: every command and message
still checks the linked user's current `workspace_access`.

## 5. Commands and approval buttons

| Command | Effect |
| --- | --- |
| `/markov help` | Show available commands (ephemeral) |
| `/markov link <code>` | Link your Slack account using a one-use code from Markov |
| `/markov status` | Current & accepted checkpoint, open requests, pending approvals, and hub link |
| `/markov checkpoint` | Read-only summary of current & accepted checkpoint (never auto-publishes files) |
| `/markov ask @<handle> <question>` | File a bounded work request against the current checkpoint through `submit_request` |
| `/markov run <recipe> @<agent> [note]` | Request a named recipe experiment (always enters `approval_required`) |

When an agent requires approval (`manual` policy, `owner_only` policy asked by a teammate, or
any recipe run), Slack posts **Approve exact manifest** and **Decline** buttons bound to the
exact `approval_id` and `manifest_sha256`. Only the named agent owner can resolve them; stale or
tampered hashes fail with `409`.
