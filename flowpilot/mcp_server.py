"""Opt-in authenticated JSON-only MCP endpoint. Separate from FlowPilot UI auth."""
import os, secrets
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from .mcp_tools import tool_descriptions,invoke
router=APIRouter()
VERSION="2026-07-28"
META={"io.modelcontextprotocol/serverInfo":{"name":"FlowPilot","version":"0.3.0"}}

@router.post("/mcp")
def mcp(body:dict,request:Request):
    token=os.getenv("FLOWPILOT_MCP_INBOUND_TOKEN","")
    supplied=request.headers.get("Authorization","").removeprefix("Bearer ")
    if not token: raise HTTPException(404,"MCP endpoint not enabled.")
    if not secrets.compare_digest(token,supplied): raise HTTPException(401,"Unauthorized.")
    if request.headers.get("origin"): raise HTTPException(403,"Browser origins are not supported.")
    root_value=os.getenv("FLOWPILOT_MCP_FILE_ROOT")
    root=Path(root_value).resolve() if root_value else None
    from .config import ROOT
    # External clients must never read FlowPilot's internal data directory.
    if root and (root.is_relative_to(ROOT) or ROOT.is_relative_to(root)): raise HTTPException(500,"Invalid external file scope.")
    rid=body.get("id")
    def error(code,msg): return {"jsonrpc":"2.0","id":rid,"error":{"code":code,"message":msg}}
    if body.get("jsonrpc")!="2.0" or "id" not in body: return error(-32600,"Invalid request")
    method=body.get("method"); params=body.get("params",{})
    if not isinstance(params,dict): return error(-32602,"Invalid params")
    if method=="server/discover":
        result={"supportedVersions":[VERSION],"capabilities":{"tools":{"listChanged":False}},"ttlMs":0,"cacheScope":"private","resultType":"complete"}
    elif method in ("tools/list","tools/call"):
        meta=params.get("_meta",{})
        if not isinstance(meta,dict) or meta.get("io.modelcontextprotocol/protocolVersion")!=VERSION: return error(-32602,"Unsupported protocol version; use "+VERSION)
        if method=="tools/list": result={"tools":tool_descriptions(root)}
        else:
            try: result=invoke(params.get("name"),params.get("arguments",{}),root)
            except Exception: result={"isError":True,"content":[{"type":"text","text":"Tool unavailable or request failed."}]}
    else: return error(-32601,"Unknown method")
    result["_meta"]=META
    return {"jsonrpc":"2.0","id":rid,"result":result}
