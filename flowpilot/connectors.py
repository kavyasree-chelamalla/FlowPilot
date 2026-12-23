"""Explicitly configured MCP tools (2026-07-28 JSON HTTP subset).
No model-selected endpoint, automatic tool execution, redirects, or retries.
"""
import json, os, httpx

def registry():
    try: result=json.loads((os.getenv("FLOWPILOT_MCP_SERVERS") or "{}"))
    except ValueError: raise ValueError("Invalid MCP server configuration.") from None
    if not isinstance(result,dict): raise ValueError("Invalid MCP server configuration.")
    return result

def tool_catalog():
    from .mcp_tools import enabled_tools
    from .config import ARTIFACTS
    result={name:list(cfg.get("tools",[])) for name,cfg in registry().items()}
    result["builtin"]=list(enabled_tools(ARTIFACTS))
    return result

def call(server,tool,args,root=None):
    if server=="builtin":
        from .mcp_tools import invoke
        return invoke(tool,args,root)
    from .engine import check_url
    from urllib.parse import urlsplit
    cfg=registry().get(server)
    if not isinstance(cfg,dict) or tool not in cfg.get("tools",[]): raise ValueError("MCP tool is not configured or allowed.")
    url=cfg["url"]; host=urlsplit(url).hostname
    if urlsplit(url).scheme!="https": raise ValueError("MCP endpoint requires HTTPS.")
    check_url(url,{host})
    headers={"Accept":"application/json","Mcp-Method":"tools/call","Mcp-Name":tool}
    token=os.getenv(cfg.get("token_env","FLOWPILOT_UNUSED_TOKEN"))
    if token: headers["Authorization"]="Bearer "+token
    payload={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":args,"_meta":{
        "io.modelcontextprotocol/protocolVersion":"2026-07-28",
        "io.modelcontextprotocol/clientCapabilities":{},
        "io.modelcontextprotocol/clientInfo":{"name":"FlowPilot","version":"0.2.0"}}}}
    try:
        with httpx.stream("POST",url,json=payload,headers=headers,timeout=30,follow_redirects=False,trust_env=False) as r:
            r.raise_for_status(); data=bytearray()
            for chunk in r.iter_bytes():
                data.extend(chunk)
                if len(data)>1000000: raise ValueError("MCP response exceeds limit.")
        result=json.loads(data)
        if result.get("id")!=1 or "error" in result or result["result"].get("isError"): raise ValueError("MCP tool returned an error.")
        return result["result"]
    except Exception: raise ValueError("MCP call failed or server does not support the configured JSON protocol.") from None

def api_registry():
    result=json.loads((os.getenv("FLOWPILOT_API_CONNECTIONS") or "{}"))
    if not isinstance(result,dict): raise ValueError("Invalid API connections.")
    return result

def api_catalog():
    return {name:list(cfg.get("endpoints",{})) for name,cfg in api_registry().items()}

def api_get(connection,endpoint):
    from .engine import check_url
    from urllib.parse import urlsplit
    cfg=api_registry().get(connection,{})
    url=cfg.get("endpoints",{}).get(endpoint)
    if not url or urlsplit(url).scheme!="https": raise ValueError("API endpoint not allowed.")
    check_url(url,{urlsplit(url).hostname})
    token=os.getenv(cfg.get("token_env","FLOWPILOT_UNUSED_TOKEN"))
    headers={"Accept":"application/json"}
    if token: headers["Authorization"]="Bearer "+token
    try:
        with httpx.stream("GET",url,headers=headers,timeout=30,follow_redirects=False,trust_env=False) as r:
            r.raise_for_status(); data=bytearray()
            for chunk in r.iter_bytes():
                data.extend(chunk)
                if len(data)>1000000: raise ValueError("API response exceeds limit.")
        return json.loads(data)
    except Exception: raise ValueError("API request failed.") from None
