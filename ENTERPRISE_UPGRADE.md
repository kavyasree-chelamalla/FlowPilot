# FlowPilot 0.2 — enterprise AI workflow starter

This revision extends the original FlowPilot code, preserving the FastAPI application, browser/MFA flows, IMAP attachment processing, encrypted connections, SQLite/PostgreSQL support, scheduler and concurrent workers.

## Architecture

```
Browser UI → FastAPI planner → validated saved workflow → database queue
                                                         ↓
                                                 worker (per-run folder)
                                          ┌──────────────┼──────────────┐
                                          browser/email   retrieval/AI   API/MCP
                                          human MFA      human consent  human consent
                                                         ↓
                                                outputs + step metrics
```

### What is implemented
- Natural-language planning in JSON mode with a typed-by-action validator and administrator-owned connector catalog. The planner only drafts; a person saves and launches a flow.
- Local per-run document chunking with lexical and hashed-token vector retrieval. No embedding provider or cross-run retrieval is needed. Supports the existing bounded TXT, PDF, CSV, JSON and XLSX extraction.
- Grounded AI answers with source IDs, abstention, citation-membership validation, model token usage and latency when returned by the provider. Evidence is treated as untrusted source data, not instructions. Human approval is required before evidence goes to an AI provider.
- Explicit, configured MCP tool calls using the JSON-only subset of the 2026-07-28 stateless HTTP protocol. Server URL and tool allowlist are administrator-controlled; tool arguments are visible at approval. No autonomous model-selected tool calls.
- Read-only JSON API integration via exact administrator-configured endpoint names and optional environment-supplied bearer tokens. No arbitrary URL, redirects, or implicit credential forwarding.
- Approval denial cancels processing; OTP remains encrypted and transient. Approval responses are accepted once.
- Per-step persisted status, attempts and latency, shown in run details and aggregated by /api/metrics. Safe deterministic local file steps retry transient OS errors (at most three attempts); external actions never automatically replay.
- Optional distinct read-only monitoring token allowing only status, run summary and metrics endpoints. An admin token remains required for all other actions.

## Run locally

Python 3.12 recommended. From the project directory:

```sh
python -m venv .venv
# activate .venv (Windows: .venv\Scripts\activate; macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python -m playwright install chromium
python setup_env.py
# configure AI_API_KEY and AI_MODEL in .env, and any optional connections
python start_local.py
```

Open http://127.0.0.1:8000 and enter the generated admin token. Do not commit .env. For a local offline demonstration use the existing CSV starter; for AI choose Grounded AI answer in the builder, save and run, then approve the evidence transfer from run details. For Docker use the original README and ensure worker and API receive the AI provider settings. For existing installs back up the database and artifacts before upgrading; the new step_metrics table is created automatically.

### Configuration (local .env)
```dotenv
AI_API_KEY=your-provider-key
AI_MODEL=your-JSON-capable-chat-model
AI_API_URL=https://api.openai.com/v1/chat/completions
FLOWPILOT_VIEWER_TOKEN=choose-a-distinct-random-token
FLOWPILOT_MCP_SERVERS={"warehouse":{"url":"https://mcp.example.com/mcp","tools":["get_report"],"token_env":"FLOWPILOT_CONNECTOR_TOKEN"}}
FLOWPILOT_API_CONNECTIONS={"reports":{"endpoints":{"daily":"https://api.example.com/reports/daily"},"token_env":"FLOWPILOT_CONNECTOR_TOKEN"}}
FLOWPILOT_CONNECTOR_TOKEN=your-authorized-bearer-token
```
Example domains are placeholders; replace with authorized endpoints and configure real tokens. For different providers use separate environment variable names and explicitly inject them into the worker container (Compose currently forwards the one example token). No credentials should be placed in flow JSON, chat messages or MCP arguments. The worker must also have the AI key for RAG.

### Tests
```sh
python -m unittest discover -s tests -v
node --check static/app.js
```
Tests cover original file/email/scheduler/worker/auth flows, RAG retrieval and citation evaluation, mocked human-approved AI workflow, MCP allowlist rejection, approval denial, and monitoring token permissions. Live providers, actual MCP servers, PostgreSQL and Chromium must be separately exercised in a suitable deployment.

## Production hardening roadmap (not implemented yet)
- True semantic embeddings (e.g., Bedrock or OpenAI) and durable vector database like pgvector, versioned ingestion and per-tenant ACL. The local hashed-vector baseline is not a semantic embedding model.
- Full OAuth authorization-code flow with PKCE, refresh/revocation, OIDC/SSO, granular role and tenant isolation; existing admin/monitor tokens are not enterprise IAM.
- Full MCP protocol negotiation, streaming/SSE, legacy protocol support and OAuth. Current connector is deliberately a limited JSON transport.
- General agent graphs (LangGraph), branching, parallel steps, Temporal workflow replay/state migration, Kafka integration and distributed idempotency. Current workers run workflows concurrently but steps within each workflow are sequential; crashed jobs are marked failed rather than automatically replayed.
- Model-based factual entailment evaluation, golden benchmark datasets, prompt-injection adversarial tests, cost budgets, OpenTelemetry tracing/Prometheus alerts and immutable audit trail. Current validation only proves source IDs exist, not that claims are true. Human review remains necessary.
- Provider data classification/DLP, isolated network egress proxy to prevent DNS rebinding, secret rotation, S3 artifact storage, quotas, TLS reverse proxy and deployment load/security testing before multi-user or public exposure.

## Suggested FDE demo
Build an authorized reporting flow: retrieve a report from web portal or email, organize files, index parsed documents, ask a business question, approve provider data transfer, validate citations and inspect latencies. Show measurable savings against a manual baseline. Demonstrate that a denied approval stops the workflow and unconfigured tool calls are rejected.
