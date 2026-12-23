# FlowPilot v0.3 – built-in MCP connector suite

FlowPilot now supplies its own first-party read-only MCP tools. They run locally through the existing workflow engine by setting server to builtin; no separately hosted MCP server is needed. An optional JSON-only HTTP MCP endpoint (/mcp) lets trusted clients call configured read-only tools.

| Tool | Function | Configuration |
|---|---|---|
| gmail_search / gmail_read / gmail_attachment | Search, read message, retrieve bounded attachment | FLOWPILOT_GMAIL_TOKEN with gmail.readonly |
| outlook_list / outlook_read / outlook_attachments / outlook_attachment | Inbox listing, read, attachment metadata and bounded attachment | FLOWPILOT_OUTLOOK_TOKEN with delegated Mail.Read |
| imap_search | Search headers in approved existing IMAP inbox | FLOWPILOT_MCP_IMAP_CONNECTIONS JSON array of saved IMAP connection names |
| drive_list | Search Drive file metadata | FLOWPILOT_DRIVE_TOKEN with drive.metadata.readonly |
| calendar_list | List primary calendar events in a time interval | FLOWPILOT_CALENDAR_TOKEN with calendar.events.readonly |
| file_list / file_read | List and parse run-scoped files | No token; workflow folder |
| sql_lookup | Executable administrator-named SQLite SELECT, bound parameters, read-only connection | FLOWPILOT_MCP_SQL_LOOKUPS |
| api_read | Named exact read-only REST endpoint | FLOWPILOT_API_CONNECTIONS |

## Configure
Copy variables from .env.example into an existing .env (never overwrite keys). For OAuth providers you must obtain delegated access tokens using your authorized app registration or approved OAuth client. Do not paste tokens into chat, plan JSON or code. Tokens expire; automatic refresh and full authorization-code login are not implemented. Use minimal scopes, renew securely and restart the services. Do not use admin or write scopes. The application has not been granted access to any actual mailbox.

Example IMAP configuration:
```dotenv
FLOWPILOT_MCP_IMAP_CONNECTIONS=["Reports mailbox"]
```
Save the IMAP credentials through Connections first. This tool reads headers only. The existing email_fetch step saves authorized IMAP attachments using the original encrypted connection. Gmail and Outlook connector calls can export one bounded attachment as a run-relative file.

Example named database lookup (SQLite database outside FLOWPILOT_DATA):
```dotenv
FLOWPILOT_MCP_SQL_LOOKUPS={"daily_total":{"database":"/approved/reports.db","sql":"SELECT SUM(amount) FROM reports WHERE report_date = ?"}}
```
Use bound parameters, e.g. arguments is a JSON-encoded string {"name":"daily_total","parameters":["2026-12-23"]}. For Docker, explicitly mount the approved database directory read-only. PostgreSQL, SQL Server and MongoDB connectors are not implemented; external approved MCP servers or existing REST connectors can expose them.

## Workflow use
The builder includes a local MCP file demo. Open it, save, run, and approve each tool request. The AI planner receives the configured tools and their built-in argument schemas. /api/mcp/catalog shows the currently enabled tool catalog to an admin. For Gmail and Outlook, a person can use the search/read results to enter message and attachment IDs in the next workflow draft. Dynamic output-to-input variable mapping is not implemented in this revision.

Examples: examples/mcp_email.json and examples/mcp_attachment.json. An attachment_file parameter on mcp_call is permitted only for built-in Gmail/Outlook attachment tools. The file stays within the run folder; the JSON output keeps metadata instead of duplicating the binary. Provider responses and attachment payloads are capped (750 KB encoded response; actual downloadable size is correspondingly smaller). Larger files can use the original authorized email_fetch flow or a separately designed streaming connector.

## Optional HTTP MCP endpoint
Set FLOWPILOT_MCP_INBOUND_TOKEN to a separate high-entropy secret to enable /mcp. Optionally set FLOWPILOT_MCP_FILE_ROOT to a dedicated directory outside FlowPilot's data directory (mount read-only in Docker). No root means no file tools exposed to external clients. Only trusted callers with the inbound token can call configured tools; external MCP clients do NOT use the FlowPilot interactive approval UI and must implement their own consent. The token grants access to all enabled tools; do not enable inbound mode for untrusted callers or share this token. Keep this endpoint local or behind authenticated TLS/private network. It supports JSON-RPC server/discover, tools/list and tools/call with the 2026-07-28 protocol version only; not SSE, subscriptions, OAuth negotiation or legacy handshake.

Sample request:
```json
{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28"}}}
```
POST to /mcp with Authorization: Bearer <inbound token> and Content-Type: application/json. For execution use tools/call with name and arguments in params and the same _meta.

## Limitations and tests
Read-only connectors: no mail sending, deletions, calendar updates, Drive downloads or uploads through the new tools. Drive metadata listing only. APIs return bounded first pages. Mail message/attachment IDs are provided explicitly; full multi-account OAuth lifecycle, automatic pagination, dynamic workflow outputs and comprehensive integration testing remain future work. Live service credentials are not included or used in tests.

Official API references:
- https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list
- https://learn.microsoft.com/en-us/graph/api/mailfolder-list-messages
- https://developers.google.com/workspace/drive/api/reference/rest/v3/files/list
- https://developers.google.com/workspace/calendar/api/v3/reference/events/list
- https://modelcontextprotocol.io/specification/2026-07-28/server/tools
