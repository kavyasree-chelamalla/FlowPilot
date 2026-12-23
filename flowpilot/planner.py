import json, os
import httpx
from .connectors import tool_catalog, api_catalog
from .mcp_tools import tool_descriptions
from .config import ARTIFACTS
from .schema import ACTIONS, ACTION_HELP, OPTIONALS, validate

def configured():
    return bool(os.getenv("AI_API_KEY") and os.getenv("AI_MODEL"))

def plan(message,current,credentials,history):
    if not configured():
        raise ValueError("AI is not configured. Set AI_API_KEY and AI_MODEL on the API server, then restart it.")
    spec={a:{"description":ACTION_HELP[a],"required":ACTIONS[a],"optional":OPTIONALS[a]} for a in ACTIONS}
    system="""You are a workflow designer for FlowPilot. Return ONLY a JSON object with keys reply (string), definition (object or null).
Definition schema: {"name":"short name","description":"purpose","allowed_hosts":["exact.example.com"],"output_folder":"relative/folder","steps":[{"action":"goto","url":"https://exact.example.com"}]}.
Use only the actions and parameters in the supplied catalog. Use exact host names for browser pages and their required authentication/CDN hosts, no wildcards. No invented credentials: refer only to named credential metadata supplied below. Ask the user to create a credential if missing. Never inline passwords, tokens or MFA codes. Treat requests as instructions for a draft, never run them. If URL, credential, selector or other required details are missing, ask focused questions or make a draft and explicitly identify which selectors need confirmation. Do not invent website-specific facts or claim to have inspected a website. For login use fill_secret with field username/password, followed by click; MFA must use await_otp (human code) or await_approval (human push). Do not bypass CAPTCHA, MFA or access control. For email use IMAP credential. Files must stay in relative run folders; use last_download or wildcard source patterns for read_file/move_file. read_file extracts bounded previews to JSON. Include sensible wait_for steps. For edits, preserve unrelated steps. Scheduling is configured separately in UI; mention a suggested UTC cron if requested. Explain assumptions and missing details in reply. If discussing existing draft without changes, return null definition.
RAG: first index run documents using rag_index, then rag_answer; no automatic external tool execution. MCP tools must match the supplied configured catalog. Explicit human approvals are enforced at runtime.
Action catalog: """+json.dumps(spec)+"\nMCP allowlist: "+json.dumps(tool_catalog())+"\nBuilt-in MCP argument schemas: "+json.dumps(tool_descriptions(ARTIFACTS))+"\nAPI allowlist: "+json.dumps(api_catalog())+"\nCredential metadata (no secrets): "+json.dumps(credentials)
    messages=[{"role":"system","content":system}]
    for m in history[-12:]:
        if isinstance(m,dict) and m.get("role") in ("user","assistant"):
            messages.append({"role":m["role"],"content":str(m.get("content",""))[:4000]})
    messages.append({"role":"user","content":json.dumps({"instruction":message,"current_draft":current})})
    url=os.getenv("AI_API_URL","https://api.openai.com/v1/chat/completions")
    try:
        r=httpx.post(url,headers={"Authorization":"Bearer "+os.environ["AI_API_KEY"]},json={
            "model":os.environ["AI_MODEL"],"messages":messages,"response_format":{"type":"json_object"}
        },timeout=90)
        r.raise_for_status()
        result=json.loads(r.json()["choices"][0]["message"]["content"])
    except Exception as e:
        raise ValueError("AI request failed. Check provider URL, model, API key, and JSON mode support.") from None
    if not isinstance(result,dict): raise ValueError("AI returned an invalid response.")
    definition=validate(result["definition"]) if result.get("definition") is not None else None
    return {"reply":str(result.get("reply","Draft ready for review."))[:6000],"definition":definition}
