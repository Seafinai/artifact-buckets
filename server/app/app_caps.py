"""The rest of Claude's artifact runtime, for apps opened in the web app: stored files (`assets`), pages that save
themselves (`artifact`), calling Artifact Buckets' own tools (`mcp`), asking Claude (`sample`, with an admin's API
key), live presence and messages between viewers (`room`) and looking people up (`user`).

Each call runs as the signed-in person, on an app they can open, and only for a capability the app declares.
"""
from __future__ import annotations

import collections
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import apps, audit, config, fs, mcp, paths
from .db import AppState, User
from .errors import AppError, BadRequest, Conflict, Forbidden, NotFound, TooLarge, TooManyAttempts, Unavailable
from .perms import RANK, Actor

# ---- assets ---------------------------------------------------------------------

MAX_ASSET = 20 * 1024 * 1024
MAX_ASSET_FILES = 5000
ASSET_TYPES = re.compile(r"^(image/(png|jpeg|gif|webp|avif|svg\+xml)|video/(mp4|webm|quicktime)|audio/(mpeg|ogg|wav|webm|mp4)|"
                         r"application/(pdf|json)|font/(woff2?|ttf|otf)|text/(css|csv|markdown|plain)|text/javascript)$")
EXT = {"image/jpeg": ".jpg", "image/svg+xml": ".svg", "text/markdown": ".md", "text/plain": ".txt", "text/javascript": ".js",
       "video/quicktime": ".mov", "audio/mpeg": ".mp3", "font/woff2": ".woff2"}


def _assets_dir(f) -> str:
    return paths.join(paths.parent(f.path), "assets")


def _can_upload(m: dict[str, Any], role: str) -> bool:
    cfg = m["config"].get("assets") or {}
    return RANK[role] >= RANK["editor"] or cfg.get("upload") == "interact"


def _asset_rows(db: Session, f) -> list[dict[str, Any]]:
    d = paths.disk(_assets_dir(f))
    out = []
    if not os.path.isdir(d):
        return out
    for e in sorted(os.scandir(d), key=lambda e: e.name):
        if e.is_file() and not e.name.startswith("."):
            aid = e.name.split(".", 1)[0]
            st = e.stat()
            out.append({"id": aid, "file": f"assets/{e.name}", "contentType": mimetypes.guess_type(e.name)[0] or "application/octet-stream",
                        "sizeBytes": st.st_size, "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime))})
    return out


def assets_upload(db: Session, actor: Actor, app_id: int, data: bytes, content_type: str) -> dict[str, Any]:
    f, m, role = apps.app_by_id(db, actor, app_id, "assets")
    if not _can_upload(m, role):
        raise Forbidden("not_uploader: Only people who can edit this app's folder can add files to it")
    ctype = (content_type or "").split(";")[0].strip().lower()
    if not ASSET_TYPES.match(ctype):
        raise BadRequest("unsupported_type: That kind of file can't be added to an app")
    if len(data) > MAX_ASSET:
        raise TooLarge("too_large: Files can be up to 20 MB")
    if len(_asset_rows(db, f)) >= MAX_ASSET_FILES:
        raise TooLarge("quota_or_state: This app holds as many files as it can")
    aid = secrets.token_hex(16)
    ext = EXT.get(ctype) or mimetypes.guess_extension(ctype) or ""
    path = paths.join(_assets_dir(f), aid + ext)
    # Contributors (when the app allows them) add files as the app's folder would: the write is checked here.
    writer = actor if RANK[role] >= RANK["editor"] else _folder_writer(db, f, actor)
    fs.save_file(db, writer, path, data, fs.SaveMeta(source="web", tags=["app-asset"]))
    audit.log(db, actor, "app.asset.upload", path, size=len(data))
    db.commit()
    return {"id": aid, "file": f"assets/{aid}{ext}", "sizeBytes": len(data), "contentType": ctype}


def _folder_writer(db: Session, f, actor: Actor) -> Actor:
    """An app that lets everyone upload (`assets: {upload: "interact"}`) stores the file on behalf of the person
    who saved the app; the upload itself is audited as the uploader."""
    owner = db.get(User, f.saved_by) if f.saved_by else None
    if owner is None or owner.status != "active":
        raise Forbidden("not_uploader: This app can't take files right now")
    return Actor(user=owner, via="web")


def assets_list(db: Session, actor: Actor, app_id: int) -> dict[str, Any]:
    f, _, _ = apps.app_by_id(db, actor, app_id, "assets")
    rows = _asset_rows(db, f)
    return {"assets": rows, "usage": {"files": len(rows), "bytes": sum(r["sizeBytes"] for r in rows),
                                      "maxFiles": MAX_ASSET_FILES, "maxBytes": MAX_ASSET * MAX_ASSET_FILES}}


def assets_delete(db: Session, actor: Actor, app_id: int, ref: str) -> dict[str, Any]:
    f, _, role = apps.app_by_id(db, actor, app_id, "assets")
    if RANK[role] < RANK["editor"]:
        raise Forbidden("not_uploader: Only people who can edit this app's folder can remove its files")
    aid = str(ref).rsplit("/", 1)[-1].split(".", 1)[0]
    row = next((r for r in _asset_rows(db, f) if r["id"] == aid), None)
    if row is None:
        return {"deleted": False}
    fs.delete(db, actor, paths.join(paths.parent(f.path), *row["file"].split("/")), confirm=True)
    return {"deleted": True}


# ---- artifact: a page that saves itself ---------------------------------------------------

MAX_PAGE = 4 * 1024 * 1024
RUNTIME_TAG = re.compile(rb'<script src="/app/[^"]+/__runtime\.js"></script>')


def publish(db: Session, actor: Actor, app_id: int, html: str, base: int | None) -> dict[str, Any]:
    f, m, role = apps.app_by_id(db, actor, app_id, "artifact")
    if RANK[role] < RANK["editor"]:
        raise Forbidden("not_writer: Only people who can edit this app's folder can save it")
    if not isinstance(html, str) or not html.lstrip()[:15].lower().startswith("<!doctype html"):
        raise BadRequest("invalid_content: A page starts with <!doctype html>")
    raw = RUNTIME_TAG.sub(b"", html.encode())
    if len(raw) > MAX_PAGE:
        raise TooLarge("too_large: A page can be up to 4 MB")
    cur = apps.page_version(db, f, m)
    if base is not None and base != cur:
        raise Conflict("conflict: Someone saved a newer version of this app")
    out = fs.save_file(db, actor, paths.join(paths.parent(f.path), *m["entry"].split("/")), raw, fs.SaveMeta(source="web"))
    st = db.get(AppState, f.id)
    if st is not None:
        st.rev += 1
    audit.log(db, actor, "app.publish", paths.parent(f.path), version=out.get("version"))
    db.commit()
    return {"version": str(out.get("version")), "page": out.get("version")}


# ---- mcp: Artifact Buckets' own tools ----------------------------------------------------------

SELF_NAMES = {"artifact buckets", "artifact-buckets", "host:artifact-buckets", "buckets"}


def _self_server(m: dict[str, Any], server: str) -> dict[str, Any] | None:
    if str(server).strip().lower() not in SELF_NAMES:
        return None
    for s in (m["config"].get("mcp") or {}).get("servers") or []:
        if isinstance(s, dict) and str(s.get("server", "")).strip().lower() in SELF_NAMES:
            return s
    return None


def _allowed_tools(entry: dict[str, Any], actor: Actor) -> list[str]:
    # Only the everyday tools, as the person: no admin or audit tools from inside an app.
    everyday = [n for n in mcp.visible_tools(actor) if mcp.TOOLS[n][0] == "user"]
    want = entry.get("tools")
    if isinstance(want, list) and want and want != ["*"]:
        return [t for t in everyday if t in want]
    return everyday


def mcp_list(db: Session, actor: Actor, app_id: int) -> dict[str, Any]:
    _, m, _ = apps.app_by_id(db, actor, app_id, "mcp")
    servers = []
    for s in (m["config"].get("mcp") or {}).get("servers") or []:
        if not isinstance(s, dict):
            continue
        name = str(s.get("server", ""))
        if _self_server(m, name):
            servers.append({"server": name, "kind": "connector", "authStatus": "connected",
                            "tools": [{"name": t, "description": mcp.TOOLS[t][1], "annotations": {"readOnlyHint": mcp.TOOLS[t][3]}}
                                      for t in _allowed_tools(s, actor)]})
    return {"servers": servers}


def mcp_describe(db: Session, actor: Actor, app_id: int, server: str, tool: str) -> dict[str, Any]:
    _, m, _ = apps.app_by_id(db, actor, app_id, "mcp")
    entry = _self_server(m, server)
    if entry is None:
        raise NotFound("server_not_connected")
    if tool not in _allowed_tools(entry, actor):
        raise Forbidden("not_in_manifest")
    _, desc, schema, ro = mcp.TOOLS[tool]
    return {"name": tool, "description": desc, "inputSchema": schema, "annotations": {"readOnlyHint": ro}}


def mcp_call(db: Session, actor: Actor, app_id: int, server: str, tool: str, args: Any) -> dict[str, Any]:
    _, m, _ = apps.app_by_id(db, actor, app_id, "mcp")
    entry = _self_server(m, server)
    if entry is None:
        raise NotFound("server_not_connected: Only Artifact Buckets' own tools are available outside Claude")
    if tool not in _allowed_tools(entry, actor):
        raise Forbidden("not_in_manifest: This app doesn't list that tool")
    if not isinstance(args, dict):
        args = {}
    a = Actor(user=actor.user, via="app", ip=actor.ip)
    try:
        mcp._validate(mcp.TOOLS[tool][2], args)
        result = mcp.call(db, a, tool, args)
    except AppError:
        db.rollback()
        raise
    except (OverflowError, ValueError) as e:
        db.rollback()
        raise BadRequest(str(e)) from e
    text = json.dumps(result, default=str)
    return {"content": [{"type": "text", "text": text}], "structuredContent": result if isinstance(result, dict) else {"result": result},
            "payload": result}


# ---- sample: asking Claude ---------------------------------------------------------------

TIERS = {"quick": ("claude-haiku-5-5", "low"), "default": (None, "medium"), "complex": (None, "high"), "inherit": (None, "medium")}
_calls: dict[int, collections.deque] = collections.defaultdict(collections.deque)
_lock = threading.Lock()
MAX_PROMPT = 400_000
MAX_IMAGES = 5
MAX_IMAGE = 5 * 1024 * 1024


def sample_limits(db: Session, actor: Actor, app_id: int) -> dict[str, Any]:
    _, m, _ = apps.app_by_id(db, actor, app_id, "sample")
    images = bool((m["config"].get("sample") or {}).get("images"))
    return {"available": bool(config.settings.anthropic_api_key), "maxPromptBytes": MAX_PROMPT,
            **({"images": {"maxCount": MAX_IMAGES, "maxInputBytes": MAX_IMAGE}} if images else {}),
            "tools": {"maxTools": 16}, "modelTiers": ["quick", "default", "complex"]}


def _rate(user_id: int) -> None:
    now = time.time()
    with _lock:
        q = _calls[user_id]
        while q and q[0] < now - 3600:
            q.popleft()
        if len(q) >= config.settings.app_sample_per_hour:
            raise TooManyAttempts("rate_limited: You've asked Claude from apps a lot this hour. Try again later.")
        q.append(now)


def sample(db: Session, actor: Actor, app_id: int, body: dict[str, Any]) -> dict[str, Any]:
    """One Messages API call. The app's runtime runs the tool loop itself: it executes the page's tools and calls
    again with the results, so the server keeps no conversation."""
    f, m, _ = apps.app_by_id(db, actor, app_id, "sample")
    key = config.settings.anthropic_api_key
    if not key:
        raise Unavailable("not_granted: Asking Claude from apps isn't turned on for this server")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BadRequest("bad_request: Nothing to ask")
    if len(json.dumps(messages)) > MAX_PROMPT * 2:
        raise TooLarge("too_large: That prompt is too long")
    images = body.get("images") or []
    if images and not (m["config"].get("sample") or {}).get("images"):
        raise BadRequest("bad_request: This app doesn't send images")
    if len(images) > MAX_IMAGES:
        raise BadRequest(f"bad_request: Up to {MAX_IMAGES} images")
    _rate(actor.user.id)
    tier = body.get("modelTier") if body.get("modelTier") in TIERS else "default"
    model, effort = TIERS[tier]
    model = model or config.settings.app_sample_model
    if body.get("effort") in ("low", "medium", "high"):
        effort = body["effort"]
    msgs = [x for x in messages if isinstance(x, dict) and x.get("role") in ("user", "assistant")]
    if images and msgs and msgs[0]["role"] == "user":
        first = msgs[0]["content"] if isinstance(msgs[0]["content"], list) else [{"type": "text", "text": str(msgs[0]["content"])}]
        img_blocks = [{"type": "image", "source": {"type": "base64", "media_type": i.get("type", "image/png"), "data": i.get("data", "")}}
                      for i in images if isinstance(i, dict)]
        msgs[0] = {"role": "user", "content": img_blocks + first}
    tools = []
    for t in body.get("tools") or []:
        if isinstance(t, dict) and isinstance(t.get("name"), str):
            tools.append({"name": t["name"][:64], "description": str(t.get("description", ""))[:2000],
                          "input_schema": t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}}})
    import anthropic
    client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=120.0)
    kwargs: dict[str, Any] = {"model": model, "max_tokens": 16000, "messages": msgs, "output_config": {"effort": effort}}
    if tools:
        kwargs["tools"] = tools[:16]
    if model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"):
        kwargs["betas"] = ["server-side-fallback-2026-07-01"]
        kwargs["fallbacks"] = "default"
    try:
        r = client.beta.messages.create(**kwargs) if "betas" in kwargs else client.messages.create(**kwargs)
    except anthropic.RateLimitError as e:
        raise TooManyAttempts("rate_limited: Claude is busy. Try again in a moment.") from e
    except anthropic.APIStatusError as e:
        raise Unavailable(f"upstream_error: Claude couldn't answer ({e.status_code})") from e
    except anthropic.APIConnectionError as e:
        raise Unavailable("upstream_error: Couldn't reach Claude from the server") from e
    content = [b.to_dict() for b in r.content]
    audit.log(db, actor, "app.sample", paths.parent(f.path), model=r.model, tier=tier,
              input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens)
    db.commit()
    return {"content": content, "stop_reason": r.stop_reason, "model": r.model, "modelTierApplied": tier}


# ---- room: who's here right now -----------------------------------------------------------------

ROOM_TTL = 12.0
EVENTS_KEPT = 300
MAX_ROOMS = 2000  # kept in memory, on this server process


class _Room:
    def __init__(self) -> None:
        self.seq = 0
        self.events: collections.deque = collections.deque(maxlen=EVENTS_KEPT)
        self.peers: dict[str, dict[str, Any]] = {}


_rooms: dict[tuple[int, str], _Room] = {}
_rooms_lock = threading.Lock()


def _room(app_id: int, name: str) -> _Room:
    name = str(name or "")[:80]
    with _rooms_lock:
        r = _rooms.get((app_id, name))
        if r is None:
            if len(_rooms) >= MAX_ROOMS:  # forget rooms nobody is in
                cut = time.time() - ROOM_TTL
                for k in [k for k, v in _rooms.items() if all(p["seen"] < cut for p in v.peers.values())]:
                    del _rooms[k]
                if len(_rooms) >= MAX_ROOMS:
                    raise TooManyAttempts("limit_reached: Too many rooms are open right now")
            r = _rooms[(app_id, name)] = _Room()
        now = time.time()
        for pid in [p for p, v in r.peers.items() if v["seen"] < now - ROOM_TTL]:
            del r.peers[pid]
        return r


def _topic_ok(m: dict[str, Any], role: str, topic: str) -> bool:
    topics = (m["config"].get("room") or {}).get("topics") or {}
    need = topics.get(topic) if isinstance(topics, dict) else None
    if need == "interact":
        return True
    return RANK[role] >= RANK["editor"]


def room_sync(db: Session, actor: Actor, app_id: int, body: dict[str, Any]) -> dict[str, Any]:
    """One round trip: the view's presence patch and outgoing messages in, everything new out."""
    _, m, role = apps.app_by_id(db, actor, app_id, "room")
    peer = str(body.get("peer") or "")[:40]
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,40}", peer):
        raise BadRequest("invalid_argument: bad peer id")
    r = _room(app_id, body.get("room") or "")
    me = apps.user_key(actor.user)
    now = time.time()
    with _rooms_lock:
        p = r.peers.get(peer)
        if p is not None and p["by"] != me:
            raise Forbidden("not_permitted")
        if body.get("leave"):
            r.peers.pop(peer, None)
        else:
            if p is None:
                p = r.peers[peer] = {"peer": peer, "by": me, "name": actor.user.display_name or actor.user.username,
                                     "presence": {}, "updatedAt": int(now * 1000), "seen": now}
            p["seen"] = now
            patch = body.get("presence")
            if isinstance(patch, dict) and patch:
                if len(json.dumps(patch)) > 8192:
                    raise TooLarge("limit_reached: presence is up to 8 KB")
                for k, v in patch.items():
                    if v is None:
                        p["presence"].pop(str(k), None)
                    else:
                        p["presence"][str(k)[:64]] = v
                p["updatedAt"] = int(now * 1000)
        for e in (body.get("emit") or [])[:20]:
            topic = str(e.get("topic", ""))[:64] if isinstance(e, dict) else ""
            if not topic:
                continue
            if not _topic_ok(m, role, topic):
                raise Forbidden(f"not_permitted: Only editors can send {topic}")
            data = e.get("data")
            if len(json.dumps(data)) > 16384:
                raise TooLarge("limit_reached: a message is up to 16 KB")
            r.seq += 1
            r.events.append({"seq": r.seq, "topic": topic, "data": data, "peer": peer, "by": me, "at": now})
        # A view's first call (no `since`) gets no history: a room carries moments, not a record.
        since = body.get("since")
        events = [e for e in r.events if e["seq"] > int(since)] if isinstance(since, int) else []
        peers = [{k: v for k, v in x.items() if k != "seen"} for x in r.peers.values()]
        return {"seq": r.seq, "events": events, "peers": peers}


# ---- people ---------------------------------------------------------------------------------------

def _profile(u: User, me: User) -> dict[str, Any]:
    return {"id": apps.user_key(u), "name": u.display_name or u.username, "avatarUrl": "", "color": "",
            "email": None, "isMe": u.id == me.id, "guest": False, "roles": None}


def people(db: Session, actor: Actor, app_id: int, *, ids: list[str] | None = None, q: str | None = None) -> dict[str, Any]:
    apps.app_by_id(db, actor, app_id, "user")
    out: dict[str, Any] = {}
    if ids:
        nums = [int(i[2:]) for i in ids[:64] if isinstance(i, str) and re.fullmatch(r"u_\d{1,12}", i)]
        for u in db.scalars(select(User).where(User.id.in_(nums), User.status == "active")):
            out[apps.user_key(u)] = _profile(u, actor.user)
        return {"profiles": out}
    q = (q or "").strip().lower()[:64]
    if len(q) < 2:
        return {"results": []}
    like = f"%{q}%"
    rows = db.scalars(select(User).where(User.status == "active", or_(User.username.ilike(like), User.display_name.ilike(like))).limit(20))
    return {"results": [_profile(u, actor.user) for u in rows]}
