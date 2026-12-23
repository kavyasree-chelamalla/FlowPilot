"""Read-only first-party MCP tools. No free-form SQL, filesystem or URL access."""
import json, os, re, sqlite3
from pathlib import Path
from urllib.parse import quote
from pydantic import BaseModel, ConfigDict, Field
import httpx

class Args(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
class GmailSearch(Args):
    query:str=Field(max_length=500)
    limit:int=Field(default=10,ge=1,le=20)
class Message(Args):
    message_id:str=Field(min_length=1,max_length=500,pattern=r"^[A-Za-z0-9_+=/-]+$")
class Attachment(Message):
    attachment_id:str=Field(min_length=1,max_length=2000,pattern=r"^[A-Za-z0-9_+=/-]+$")
class ImapSearch(Args):
    credential:str=Field(max_length=80)
    sender:str=Field(default="",max_length=300)
    subject:str=Field(default="",max_length=300)
    limit:int=Field(default=10,ge=1,le=20)
class OutlookList(Args):
    limit:int=Field(default=10,ge=1,le=20)
    unread_only:bool=False
class DriveList(Args):
    name_contains:str=Field(default="",max_length=200)
    limit:int=Field(default=20,ge=1,le=50)
class CalendarList(Args):
    time_min:str=Field(max_length=40)
    time_max:str=Field(max_length=40)
    limit:int=Field(default=20,ge=1,le=50)
class Files(Args):
    folder:str=Field(default=".",max_length=300)
class File(Args):
    path:str=Field(min_length=1,max_length=300)
class Lookup(Args):
    name:str=Field(min_length=1,max_length=100)
    parameters:list[str|int|float|None]=Field(default_factory=list,max_length=20)
class Api(Args):
    connection:str
    endpoint:str

def get_json(url,token_env,params=None):
    token=os.getenv(token_env)
    if not token: raise ValueError("Configure the required read-only OAuth access token.")
    try:
        with httpx.stream("GET",url,headers={"Authorization":"Bearer "+token,"Accept":"application/json"},
                          params=params,timeout=30,follow_redirects=False,trust_env=False) as r:
            r.raise_for_status()
            body=bytearray()
            for chunk in r.iter_bytes():
                body.extend(chunk)
                if len(body)>750000: raise ValueError("Response is too large.")
        return json.loads(body)
    except Exception: raise ValueError("Provider request failed. Check token, permissions and response size.") from None

GMAIL="https://gmail.googleapis.com/gmail/v1/users/me/messages"
GRAPH="https://graph.microsoft.com/v1.0/me"

def gmail_search(a,root):
    return get_json(GMAIL,"FLOWPILOT_GMAIL_TOKEN",{"q":a.query,"maxResults":a.limit})
def gmail_read(a,root):
    return get_json(GMAIL+"/"+quote(a.message_id,safe=""),"FLOWPILOT_GMAIL_TOKEN",{"format":"full"})
def gmail_attachment(a,root):
    return get_json(GMAIL+"/"+quote(a.message_id,safe="")+"/attachments/"+quote(a.attachment_id,safe=""),"FLOWPILOT_GMAIL_TOKEN")
def imap_search(a,root):
    import imaplib, ssl, email
    from email.policy import default
    from . import config,db
    from .engine import host_permitted
    allowed=json.loads(os.getenv("FLOWPILOT_MCP_IMAP_CONNECTIONS") or "[]")
    if a.credential not in allowed: raise ValueError("IMAP credential not approved for MCP.")
    with db.tx() as c:
        cred=c.one("SELECT * FROM credentials WHERE name=? AND kind='imap'",(a.credential,))
    if not cred or not host_permitted(cred["host"],{cred["host"]}): raise ValueError("IMAP connection not permitted.")
    def quoted(value):
        if not all(32<=ord(x)<=126 for x in value): raise ValueError("Invalid IMAP filter.")
        return '"'+value.replace(chr(92),chr(92)*2).replace('"',chr(92)+'"')+'"'
    criteria=["ALL"]
    for key,val in (("FROM",a.sender),("SUBJECT",a.subject)):
        if val: criteria.extend([key,quoted(val)])
    rows=[]
    with imaplib.IMAP4_SSL(cred["host"],cred["port"],ssl_context=ssl.create_default_context(),timeout=20) as box:
        box.login(cred["username"],config.decrypt(cred["secret"]))
        status,_=box.select("INBOX",readonly=True)
        if status!="OK": raise ValueError("IMAP inbox unavailable.")
        status,ids=box.uid("search",None,*criteria)
        if status!="OK": raise ValueError("IMAP search failed.")
        for mid in reversed(ids[0].split()[-a.limit:]):
            status,data=box.uid("fetch",mid,"(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)]<0.8192>)")
            raw=next((v[1] for v in data or [] if isinstance(v,tuple)),None)
            if status=="OK" and raw:
                msg=email.message_from_bytes(raw,policy=default)
                rows.append({"id":mid.decode(),"from":str(msg.get("From","")),"subject":str(msg.get("Subject","")),"date":str(msg.get("Date",""))})
    return {"messages":rows}
def outlook_list(a,root):
    params={"$top":a.limit,"$select":"id,subject,from,receivedDateTime,isRead,hasAttachments,bodyPreview"}
    if a.unread_only: params["$filter"]="isRead eq false"
    return get_json(GRAPH+"/mailFolders/inbox/messages","FLOWPILOT_OUTLOOK_TOKEN",params)
def outlook_read(a,root):
    return get_json(GRAPH+"/messages/"+quote(a.message_id,safe=""),"FLOWPILOT_OUTLOOK_TOKEN",{"$select":"id,subject,from,body,receivedDateTime,hasAttachments"})
def outlook_attachments(a,root):
    return get_json(GRAPH+"/messages/"+quote(a.message_id,safe="")+"/attachments","FLOWPILOT_OUTLOOK_TOKEN",{"$top":20,"$select":"id,name,contentType,size"})
def outlook_attachment(a,root):
    return get_json(GRAPH+"/messages/"+quote(a.message_id,safe="")+"/attachments/"+quote(a.attachment_id,safe=""),"FLOWPILOT_OUTLOOK_TOKEN")

def drive_list(a,root):
    q="trashed=false"
    if a.name_contains:
        escaped=a.name_contains.replace(chr(92),chr(92)*2).replace("'",chr(92)+"'")
        q+=" and name contains '"+escaped+"'"
    return get_json("https://www.googleapis.com/drive/v3/files","FLOWPILOT_DRIVE_TOKEN",{"q":q,"pageSize":a.limit,"fields":"nextPageToken,files(id,name,mimeType,modifiedTime,size)"})
def calendar_list(a,root):
    from datetime import datetime
    start=datetime.fromisoformat(a.time_min.replace("Z","+00:00"))
    end=datetime.fromisoformat(a.time_max.replace("Z","+00:00"))
    if start.tzinfo is None or end.tzinfo is None or end<=start: raise ValueError("Use ordered timestamps with timezone.")
    return get_json("https://www.googleapis.com/calendar/v3/calendars/primary/events","FLOWPILOT_CALENDAR_TOKEN",{"timeMin":a.time_min,"timeMax":a.time_max,"maxResults":a.limit,"singleEvents":"true","orderBy":"startTime","fields":"nextPageToken,items(id,summary,start,end,status)"})
def scoped(root,path):
    from .schema import relative
    if root is None: raise ValueError("File scope not configured.")
    if path==".": return root.resolve()
    relative(path)
    p=(root/path).resolve()
    if not p.is_relative_to(root.resolve()): raise ValueError("Path outside tool scope.")
    return p
def file_list(a,root):
    from itertools import islice
    folder=scoped(root,a.folder)
    return {"entries":[{"name":p.name,"directory":p.is_dir()} for p in islice(folder.iterdir(),100) if not p.is_symlink()]}
def file_read(a,root):
    from .engine import parse_file
    p=scoped(root,a.path)
    if not p.is_file() or p.stat().st_size>1000000: raise ValueError("Missing or oversized file.")
    return parse_file(p)
def sql_lookup(a,root):
    """Only administrator-provisioned queries over a separately configured SQLite database."""
    cfg=json.loads(os.getenv("FLOWPILOT_MCP_SQL_LOOKUPS") or "{}").get(a.name)
    if not cfg: raise ValueError("Unknown named database query.")
    p=Path(cfg["database"]).resolve()
    from .config import ROOT
    # Protect the FlowPilot credential/queue database, even if mistakenly configured.
    if p.is_relative_to(ROOT): raise ValueError("Database must be outside FlowPilot data directory.")
    db=sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=5)
    try:
        db.execute("PRAGMA query_only=ON")
        allowed={sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION}
        def authorizer(action,arg1,arg2,dbname,source):
            if action==sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in {"load_extension","writefile","readfile"}: return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY
        db.set_authorizer(authorizer)
        deadline=__import__("time").monotonic()+3
        db.set_progress_handler(lambda: int(__import__("time").monotonic()>deadline),1000)
        cur=db.execute(cfg["sql"],a.parameters)
        return {"columns":[c[0] for c in cur.description],"rows":cur.fetchmany(100)}
    finally: db.close()
def api_read(a,root):
    from .connectors import api_get
    return api_get(a.connection,a.endpoint)

TOOLS={
 "drive_list":(DriveList,drive_list,"List Google Drive file metadata"),
 "calendar_list":(CalendarList,calendar_list,"List primary Google Calendar events in a time range"),
 "imap_search":(ImapSearch,imap_search,"Search approved IMAP inbox headers without marking read"),
 "gmail_search":(GmailSearch,gmail_search,"Search Gmail using read-only OAuth"),
 "gmail_read":(Message,gmail_read,"Read one Gmail message"),
 "gmail_attachment":(Attachment,gmail_attachment,"Read bounded Gmail attachment as base64"),
 "outlook_list":(OutlookList,outlook_list,"List Outlook inbox messages"),
 "outlook_read":(Message,outlook_read,"Read one Outlook message"),
 "outlook_attachments":(Message,outlook_attachments,"List Outlook attachment metadata"),
 "outlook_attachment":(Attachment,outlook_attachment,"Read bounded Outlook attachment"),
 "file_list":(Files,file_list,"List files in scoped folder"),
 "file_read":(File,file_read,"Parse scoped file"),
 "sql_lookup":(Lookup,sql_lookup,"Execute configured read-only named SQLite query"),
 "api_read":(Api,api_read,"Read configured REST endpoint"),
}

def enabled_tools(root):
    result={}
    for name,entry in TOOLS.items():
        if name=="drive_list" and not os.getenv("FLOWPILOT_DRIVE_TOKEN"): continue
        if name=="calendar_list" and not os.getenv("FLOWPILOT_CALENDAR_TOKEN"): continue
        if name=="imap_search" and not os.getenv("FLOWPILOT_MCP_IMAP_CONNECTIONS"): continue
        if name.startswith("gmail_") and not os.getenv("FLOWPILOT_GMAIL_TOKEN"): continue
        if name.startswith("outlook_") and not os.getenv("FLOWPILOT_OUTLOOK_TOKEN"): continue
        if name.startswith("file_") and root is None: continue
        if name=="sql_lookup" and not os.getenv("FLOWPILOT_MCP_SQL_LOOKUPS"): continue
        if name=="api_read" and not os.getenv("FLOWPILOT_API_CONNECTIONS"): continue
        result[name]=entry
    return result
def tool_descriptions(root):
    return [{"name":n,"description":d,"inputSchema":model.model_json_schema(),"annotations":{"readOnlyHint":True}} for n,(model,fn,d) in enabled_tools(root).items()]
def invoke(name,args,root):
    entry=enabled_tools(root).get(name)
    if not entry: raise ValueError("Tool not configured or allowed.")
    model,fn,_=entry
    try: a=model.model_validate(args)
    except Exception: raise ValueError("Invalid tool arguments.") from None
    result=fn(a,root)
    encoded=json.dumps(result,ensure_ascii=False,default=str)
    if len(encoded.encode())>750000: raise ValueError("Tool result too large.")
    return {"structuredContent":json.loads(encoded),"content":[{"type":"text","text":encoded}]}
