# FlowPilot — AI workflow automation

Runnable source-code starter for collecting information from approved websites and mailboxes, downloading and extracting files, and organizing outputs. The browser dashboard, API, scheduler and worker are separate components. Every run snapshots its workflow definition and gets its own output folder.

## Quick start (Windows, macOS or Linux)

Install Python 3.12 and use a terminal in this project folder.

**Windows PowerShell**
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
python setup_env.py
python start_local.py
```

**macOS / Linux**
```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
# On Linux, if system dependencies are missing:
# python -m playwright install --with-deps chromium
python setup_env.py
python start_local.py
```

Open **http://127.0.0.1:8000**. Enter the FLOWPILOT_TOKEN value from .env. The default local database is SQLite. If you skip setup_env.py, local-only access is allowed without a token, and a local credential key is created. Always set a token for deployment. Do not expose this default server to the internet.

The app's API, scheduler and two worker slots launch together. Press Ctrl+C in the terminal to stop them. To choose additional worker slots: `python start_local.py --concurrency 4`.

## Start with a real offline example

1. On Overview, click **Sample report processing**.
2. Review its steps and JSON definition, and click **Save workflow**.
3. Click **Run saved version**.
4. Check the run history and output files. Download the archived CSV and JSON parsed rows.

This example makes no external network calls and needs no LLM key.

## Enable the AI assistant

Add these settings to your private .env file, then restart the app:

```dotenv
AI_API_KEY=your_provider_key
AI_MODEL=your_json_capable_model
AI_API_URL=https://api.openai.com/v1/chat/completions
```

The planner uses an OpenAI-compatible Chat Completions endpoint accepting JSON mode. It does not require an OpenAI subscription specifically, but the selected provider/model must support the API format. API usage may be billed separately. The model receives your instructions, the draft definition, recent chat messages and connection names/types/hosts, not stored passwords. Do not put sensitive data or credentials into the instruction text or literal workflow fields.

Example:

> Go to https://portal.example.com/login, use the saved Vendor portal connection, wait for my one-time verification code, download the latest CSV report, extract the rows into JSON, and move the original into reports/vendor. Run it every weekday at 8 AM Eastern.

Review the AI's draft, adjust exact hostnames and selectors, save, and configure the schedule under the workflow. **The AI drafts a sequence, it does not inspect or execute the target site by itself.** It may ask clarifying questions. The run only executes after you explicitly click Run or enable a schedule. Provider errors and invalid plans are rejected.

## Website logins and MFA

- Add a **Website login** connection, a unique name, exact hostname, username, and password.
- Use `fill_secret` steps with that connection and `field: "username"` or `field: "password"`. The step requires the current website host to match the connection. HTTPS is required outside explicitly enabled private-network development mode.
- For a code-based MFA challenge, include an `await_otp` step and the locator of its input, then a click on Verify.
- For push MFA, use `await_approval`, approve the notification on your trusted device, then resume from the run detail screen.
- A run pauses in **Needs verification** while the browser stays live. Verification responses are encrypted until consumed and excluded from logs. Default timeout: 10 minutes.
- Scheduled runs use the same behavior. They may require your presence if the portal asks for MFA.
- CAPTCHA, hardware security keys, interactive SSO, conditional/automatically detected MFA and persisting browser sessions are not implemented. Use official APIs or approved provider automation where available. This app does not bypass security controls.
- Exact allowed hosts must include the target and any approved login/CDN dependencies. Use CSS selectors, `label=Email`, or `text=Download`. Verify selectors against the actual site.

## Email collection

Add an **IMAP mailbox** connection. Supply the exact IMAP hostname, email username, provider-approved app password (or password if supported), and TLS port, normally 993. Gmail or Microsoft tenants may require specific admin settings; OAuth2 consent and refresh-token flows are not implemented in this MVP. Never disable MFA to use IMAP.

The email action uses read-only mailbox selection and BODY.PEEK; it does not delete or mark messages read. Filter using subject, sender, folder, unread_only and max_items. Attachments are written to per-message folders and optional body/metadata to message.json. Repeated runs may re-download matching emails; add deduplication before production recurring ingestion.

## Workflow action catalog

| Action | Required fields | Typical output or behavior |
|---|---|---|
| goto | url | Open an approved page |
| click | selector | Click an element |
| fill | selector, value | Fill nonsecret text |
| fill_secret | selector, credential, field | Fill encrypted connection username/password |
| wait_for | selector | Wait for visible element |
| download | selector | Save a click-triggered download |
| download_links | selector | Download matched href links |
| extract | selector, file | JSON array of element text/attribute values |
| await_otp | selector | Pause, accept human code, fill field |
| await_approval | none | Pause for trusted-device push approval |
| email_fetch | credential | IMAP mail and attachment collection |
| read_file | file | Parse bounded file previews to JSON |
| move_file | source, destination | Organize originals in a subfolder |
| write_file | file, content | Write literal text |
| mkdir | folder | Create a folder |

The JSON schema validates action names, parameter types, host names and relative paths. No generated Python, JavaScript, shell scripts, or arbitrary code execution is supported. File patterns such as `incoming/**/*.csv` and `last_download` are supported for read and move actions. File reading supports CSV, JSON, TXT, XML, HTML, TSV, LOG, MD, XLSX and text-based PDF. Parsing extracts bounded previews (not complete analytics), and scanned PDFs require OCR in a later release. Additional parsers can be added to engine.py.

## Scheduling

Each workflow has its own five-field UTC cron expression:
- `*/15 * * * *`: every 15 minutes.
- `0 13 * * *`: daily at 13:00 UTC (8 AM EST / 9 AM EDT).
- `0 13 * * 1-5`: weekdays at 13:00 UTC.

Cron supports numeric ranges, lists and increments. Time zone / automatic DST conversion is not implemented yet. The UI displays timestamps in your browser's local timezone. Missed schedules coalesce into one run, and a scheduled execution skips if that workflow already has an active/queued run. Manual runs are independent. A run can be cancelled, but cancellation and run deadlines are cooperative between actions. If a worker loses its heartbeat for over 90 seconds, the scheduler marks the run failed for review rather than automatically repeating side effects.

## Architecture

```
                 [Browser dashboard / AI chat]
                              |
                        [FastAPI API] ---> [Configured LLM API]
                              |
               [PostgreSQL durable run queue and metadata]
                    ^          ^                 ^
                    |          |                 |
              [Scheduler]   [Worker 1]     [Worker 2 ... N]
                                |                |
                     Playwright / IMAP / file processors
                                |                |
                         [Shared output filesystem]
```

- The API saves definitions, accepts runs, shows logs/files and handles MFA.
- PostgreSQL uses transaction locks and SKIP LOCKED for atomic job claims. Local SQLite uses BEGIN IMMEDIATE.
- Workers execute independent snapshots in separate fresh browser contexts and run-specific output folders.
- Heartbeats support recovery from unhealthy worker processes.
- Separate worker processes can be scaled without scaling the API. Each has a configurable concurrency limit.
- Credentials use Fernet encryption with a shared environment-provided encryption key. Keep the key and database backup together securely; changing the key requires credential migration.
- An active MFA challenge occupies one worker slot in this MVP.

## Docker Compose deployment (single host)

Install Docker with Compose. Generate .env with `python setup_env.py`, configure optional AI, and run:

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f worker
```

Open http://127.0.0.1:8000 and use the token. Compose starts PostgreSQL, API, scheduler and worker. PostgreSQL and artifact data survive container restarts through named volumes.

For multiple worker processes:

```bash
docker compose up -d --scale worker=3
```

Three worker containers at two concurrency slots each allow up to six simultaneous executions, subject to available CPU and memory. Chromium is memory-intensive; tune concurrency using measurements. Do not use `docker compose down -v` unless you intend to delete persistent data.

For multi-host deployment, use managed PostgreSQL, shared EFS/NFS or replace local artifact storage with authenticated object storage, an authenticated HTTPS gateway, separately scalable API/workers, worker resource limits and network egress policies. The same database and encryption key must be shared. The Compose configuration is designed for one host, not a tested Kubernetes deployment.

## Operational boundaries / production hardening

This is an initial single-operator MVP. Do not expose it directly to the public internet or treat it as an enterprise security boundary. It requires per-user identity/RBAC, audit logging, secrets-manager integration, encrypted shared storage, network isolation with egress allowlists, abuse controls, retention/quota policies, and load testing before a broader rollout. Browser routing checks approved exact hosts and rejects private addresses by default; that application-level control is not a comprehensive SSRF or network sandbox (DNS rebinding, redirect behavior, browser internals). Enforce network-level isolation in production. Set FLOWPILOT_ALLOW_PRIVATE=true only in an isolated, authorized development environment for intranet access.

The initial browser-based AI experience is plan-and-review, not a self-healing autonomous agent. Future increments: authenticated selector discovery/recording with operator review, conditional branches, pagination loops, OAuth2 Gmail/Microsoft Graph connectors, deduplication, timezone-based cron, per-step retry policies, resumable checkpoints, secret rotation, metrics, and durable workflow versioning.

## Verification

Run `python -m unittest discover -s tests -v`. Tests cover queue claim uniqueness, individual cancellation, local file workflow, schedules, credential encryption, IMAP attachment parsing with a mock, AI response validation with a mock, API token protection, and human verification pause. A browser integration test uses a local fixture website when a working Chromium binary is available; the initial build environment lacked one, so that test was skipped. A separate-process local smoke test also completed two independent workflow runs and downloaded their outputs. External accounts, live AI providers, PostgreSQL and Docker were not exercised in the initial environment. Validate these on your deployment machine.

## Layout

- `flowpilot/api.py` API and dashboard hosting
- `flowpilot/planner.py` AI plan generator and validation
- `flowpilot/schema.py` allowlisted action catalog
- `flowpilot/engine.py` browser/email/file actions and MFA pause
- `flowpilot/db.py` persistence, queue, encryption references, heartbeats
- `flowpilot/worker.py` concurrent process runner
- `flowpilot/scheduler.py` UTC cron scheduler
- `static/` dashboard frontend
- `examples/` editable sample definitions
- `tests/` automated validation

## Enterprise AI upgrade
See [ENTERPRISE_UPGRADE.md](ENTERPRISE_UPGRADE.md) for new actions, setup, architecture, tests and remaining production hardening work.

## Built-in MCP connectors (v0.3)
See [MCP_CONNECTORS.md](MCP_CONNECTORS.md) for tools, configuration, examples and limitations.
