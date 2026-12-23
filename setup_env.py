"""Generate deployment secrets without overwriting an existing .env."""
import base64, os, secrets
from pathlib import Path
p=Path(".env")
if p.exists(): raise SystemExit(".env already exists; nothing overwritten.")
contents=f"""POSTGRES_PASSWORD={secrets.token_hex(24)}
FLOWPILOT_TOKEN={secrets.token_urlsafe(32)}
FLOWPILOT_ENCRYPTION_KEY={base64.urlsafe_b64encode(os.urandom(32)).decode()}
AI_API_KEY=
AI_MODEL=
AI_API_URL=https://api.openai.com/v1/chat/completions
FLOWPILOT_ALLOW_PRIVATE=false
FLOWPILOT_VIEWER_TOKEN=
FLOWPILOT_MCP_SERVERS={{}}
FLOWPILOT_API_CONNECTIONS={{}}
FLOWPILOT_CONNECTOR_TOKEN=
"""
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,"w") as f:f.write(contents)
print("Created .env; copy FLOWPILOT_TOKEN into the login screen. Keep .env private.")
