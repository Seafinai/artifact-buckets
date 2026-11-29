"""Claude artifact apps kept in Artifact Buckets, and running them in the web app.

An app bundle is a folder holding `artifact.json` (format `claude-artifact-app`), the app's published files, its
shared data as `data/<collection>.json` and uploaded files under `assets/` (see docs/artifact-apps.md).

People who can open the folder can run the app. It runs in a sandboxed frame with an opaque origin and no network
access of its own: its files come from `/app/<token>/...`, a short-lived link bound to the person and the app, and
everything else (its database, who is viewing, saving a file) goes through the web app, which checks the person's
access on every call. Sharing an app is sharing its folder.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit, config, fs, paths
from .db import AppDoc, AppState, File, Grant, User, utcnow
from .errors import BadRequest, Conflict, Forbidden, NotFound, TooLarge
from .perms import Actor, role_for
from .security import sign, unsign

MANIFEST = "artifact.json"
FORMAT = "claude-artifact-app"
RUNTIME = "__runtime.js"
TOKEN_SALT = "app"
TOKEN_AGE = 12 * 3600
MAX_MANIFEST = 256 * 1024
MAX_DOC = 1024 * 1024
MAX_DOCS = 25_000
MAX_SEED_FILE = 32 * 1024 * 1024
SEG = re.compile(r"^[A-Za-z0-9_\-.~:@+]{1,200}$")
TEXT_TYPES = ("text/", "application/javascript", "application/json", "image/svg+xml")

# What the app's own frame may do. No connect-src: it reaches nothing but the files of its bundle and the
# libraries Claude artifacts may load; data goes through postMessage to the web app around it.
CDNS = "https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com https://cdn.tailwindcss.com https://code.jquery.com"
FRAME_CSP = ("sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox; default-src 'none'; "
             f"script-src 'self' 'unsafe-inline' {CDNS}; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com {CDNS}; "
             "font-src 'self' data: https://fonts.gstatic.com; img-src 'self' data: blob:; media-src 'self' data: blob:; "
             "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'")

_cache: dict[tuple[int, str], dict[str, Any] | None] = {}
RUNTIME_JS = os.path.join(os.path.dirname(__file__), "app_runtime.js")


# ---- manifests ----------------------------------------------------------------

def _safe_rel(rel: Any) -> str | None:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or len(rel) > 512:
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return None
    return rel


def parse_manifest(raw: bytes) -> dict[str, Any] | None:
    """The manifest, cleaned, or None if this isn't an app bundle we can run."""
    try:
        m = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(m, dict) or m.get("format") != FORMAT or not isinstance(m.get("format_version", 1), int):
        return None
    files = [r for r in (m.get("files") or []) if _safe_rel(r)]
    entry = _safe_rel(m.get("entry") or "index.html")
    if not entry:
        return None
    if entry not in files:
        files.insert(0, entry)
    caps = m.get("capabilities") if isinstance(m.get("capabilities"), dict) else {}
    data = m.get("data") if isinstance(m.get("data"), dict) else {}
    cols = [c for c in (data.get("collections") or []) if isinstance(c, str) and _collection_ok(c)]
    assets = []
    for a in m.get("assets") or []:
        if isinstance(a, dict) and re.fullmatch(r"[0-9a-f]{8,64}", str(a.get("id", ""))) and _safe_rel(a.get("file")):
            assets.append({"id": a["id"], "file": a["file"]})
    src = m.get("source") if isinstance(m.get("source"), dict) else {}
    url = src.get("url") if isinstance(src.get("url"), str) and src["url"].startswith("https://") else None
    return {
        "title": str(m.get("title") or "Untitled app")[:120],
        "description": str(m.get("description") or "")[:400],
        "icon": str(m.get("icon") or "")[:40],
        "entry": entry, "files": files, "capabilities": sorted(k for k in caps if isinstance(k, str))[:20],
        "config": {k: v for k, v in caps.items() if isinstance(k, str) and isinstance(v, dict)},
        "collections": cols, "assets": assets, "contract": str(m.get("contract") or "")[:32], "source_url": url,
    }


def _manifest(f: File) -> dict[str, Any] | None:
    key = (f.id, f.sha256)
    if key not in _cache:
        try:
            with open(paths.disk(f.path), "rb") as fh:
                raw = fh.read(MAX_MANIFEST + 1)
            _cache[key] = parse_manifest(raw) if len(raw) <= MAX_MANIFEST else None
        except OSError:
            _cache[key] = None
        if len(_cache) > 2000:
            _cache.clear()
    return _cache[key]


def _shared_with(db: Session, folder: str) -> list[dict[str, Any]]:
    """Grants on the app's folder or a folder above it, excluding the owner's own home."""
    rows = db.scalars(select(Grant).where(Grant.folder_path.in_(paths.ancestors(folder))).order_by(Grant.id))
    parts = folder.strip("/").split("/")
    home_owner = db.scalar(select(User.id).where(User.username == parts[1])) if parts[0] == "users" and len(parts) > 1 else None
    seen, out = {("user", home_owner)}, []
    for g in rows:
        if (g.principal_type, g.principal_id) in seen:
            continue
        seen.add((g.principal_type, g.principal_id))
        out.append({**fs.principal_label(db, g.principal_type, g.principal_id), "role": g.role})
    return out


def info(db: Session, f: File, m: dict[str, Any], role: str) -> dict[str, Any]:
    folder = paths.parent(f.path)
    by = db.get(User, f.saved_by) if f.saved_by else None
    return {
        "id": f.id, "path": folder, "name": paths.name(folder), "title": m["title"], "description": m["description"],
        "icon": m["icon"], "capabilities": m["capabilities"], "role": role, "source_url": m["source_url"],
        "saved_by": (by.display_name or by.username) if by else None,
        "updated_at": f.updated_at.isoformat() + "Z", "shared_with": _shared_with(db, folder),
    }


def app_badge(db: Session, folder: str) -> dict[str, str] | None:
    """Title and icon when the folder is an app bundle, for folder listings."""
    f = fs.file_row(db, paths.join(folder, MANIFEST))
    m = _manifest(f) if f is not None else None
    return {"title": m["title"], "icon": m["icon"]} if m else None


def list_apps(db: Session, actor: Actor, limit: int = 500) -> list[dict[str, Any]]:
    q = (select(File).where(File.path.like("%/" + MANIFEST), ~File.path.like("/.trash/%"))
         .order_by(File.updated_at.desc()).limit(5000))
    out, roles = [], {}
    for f in db.scalars(q):
        folder = paths.parent(f.path)
        if folder not in roles:
            roles[folder] = role_for(db, actor, folder)
        if roles[folder] is None:
            continue
        m = _manifest(f)
        if m is not None:
            out.append(info(db, f, m, roles[folder]))
            if len(out) >= limit:
                break
    return out


def get(db: Session, actor: Actor, folder: str) -> tuple[File, dict[str, Any], str]:
    folder = paths.normalize(folder)
    role = role_for(db, actor, folder)
    f = fs.file_row(db, paths.join(folder, MANIFEST)) if role else None
    m = _manifest(f) if f is not None else None
    if f is None or m is None or role is None:
        raise NotFound("No app here, or you do not have access")
    return f, m, role


# ---- opening ------------------------------------------------------------------

def user_key(u: User) -> str:
    return f"u_{u.id}"


def launch(db: Session, actor: Actor, folder: str) -> dict[str, Any]:
    f, m, role = get(db, actor, folder)
    _state(db, f, m)
    token = sign({"a": f.id, "u": actor.user.id}, TOKEN_SALT)
    audit.log(db, actor, "app.open", paths.parent(f.path), title=m["title"])
    db.commit()
    u = actor.user
    return {
        **info(db, f, m, role), "url": f"/app/{token}/{m['entry']}", "page": page_version(db, f, m),
        "config": m["config"],
        "env": {"sample": bool(config.settings.anthropic_api_key), "dictation": config.settings.app_dictation},
        "me": {"id": user_key(u), "name": u.display_name or u.username, "email": u.email},
    }


def _state(db: Session, f: File, m: dict[str, Any]) -> AppState:
    """The app's data store; the first time an app is opened, filled from the bundle's data files."""
    st = db.get(AppState, f.id)
    if st is not None:
        return st
    st = AppState(file_id=f.id, rev=1)
    db.add(st)
    db.flush()
    folder = paths.parent(f.path)
    n = 0
    for col in m["collections"]:
        if col.split("/")[:2] == ["data", "users"]:
            continue
        fp = paths.disk(paths.join(folder, "data", *col.split("/")) + ".json")
        try:
            if os.path.getsize(fp) > MAX_SEED_FILE:
                continue
            with open(fp, "rb") as fh:
                docs = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(docs, dict):
            continue
        for doc_id, data in docs.items():
            if n >= MAX_DOCS or not SEG.match(str(doc_id)) or not isinstance(data, dict):
                continue
            db.add(AppDoc(file_id=f.id, collection=col, doc_id=str(doc_id), data=data))
            n += 1
    db.flush()
    return st


# ---- the app's database ---------------------------------------------------------

def _collection_ok(c: str) -> bool:
    parts = c.split("/")
    return len(parts) % 2 == 1 and len(parts) <= 15 and all(SEG.match(p) and p not in (".", "..") for p in parts)


def _resolve(actor: Actor, path: str, want: str) -> tuple[str, str | None]:
    """Split a db path into (collection, doc id). `want` is "doc" or "collection".
    `data/users/me/...` is the viewer's own private space; nobody else's is reachable."""
    if not isinstance(path, str):
        raise BadRequest("Path must be text")
    parts = path.strip("/").split("/")
    if not all(SEG.match(p) and p not in (".", "..") for p in parts) or len(parts) > 16:
        raise BadRequest("Invalid path")
    if parts[:2] == ["data", "users"] and len(parts) >= 3:
        if parts[2] == "me":
            parts[2] = user_key(actor.user)
        if parts[2] != user_key(actor.user):
            raise Forbidden("That is another person's private data")
    if want == "doc":
        if len(parts) % 2:
            raise BadRequest("A document path has an even number of segments")
        return "/".join(parts[:-1]), parts[-1]
    if len(parts) % 2 == 0:
        raise BadRequest("A collection path has an odd number of segments")
    return "/".join(parts), None


def app_by_id(db: Session, actor: Actor, app_id: int, cap: str | None = None) -> tuple[File, dict[str, Any], str]:
    """The app, its manifest and the person's role on its folder; NotFound unless they can open it,
    Forbidden if `cap` is given and the app doesn't declare that capability."""
    f = db.get(File, app_id)
    role = role_for(db, actor, paths.parent(f.path)) if f is not None else None
    m = _manifest(f) if (f is not None and role) else None
    if f is None or role is None or m is None:
        raise NotFound("No app here, or you do not have access")
    if cap and cap not in m["capabilities"] and not (cap == "artifact" and "self" in m["capabilities"]):
        raise Forbidden(f"This app doesn't declare {cap}")
    return f, m, role


def _app(db: Session, actor: Actor, app_id: int) -> tuple[File, str, AppState]:
    f, m, role = app_by_id(db, actor, app_id, "db")
    return f, role, _state(db, f, m)


def _doc_out(d: AppDoc | None, doc_id: str) -> dict[str, Any]:
    if d is None:
        return {"id": doc_id, "exists": False}
    return {"id": d.doc_id, "exists": True, "data": d.data, "version": d.version}


def page_version(db: Session, f: File, m: dict[str, Any]) -> int:
    e = fs.file_row(db, paths.join(paths.parent(f.path), *m["entry"].split("/")))
    return e.version if e else 0


def rev(db: Session, actor: Actor, app_id: int) -> dict[str, Any]:
    """What a running view polls: `rev` moves on every data change, `page` when the app's page is republished."""
    f, m, _ = app_by_id(db, actor, app_id)
    st = _state(db, f, m)
    db.commit()
    return {"rev": st.rev, "page": page_version(db, f, m)}


def get_doc(db: Session, actor: Actor, app_id: int, path: str) -> dict[str, Any]:
    f, _, _ = _app(db, actor, app_id)
    col, doc_id = _resolve(actor, path, "doc")
    d = db.scalar(select(AppDoc).where(AppDoc.file_id == f.id, AppDoc.collection == col, AppDoc.doc_id == doc_id))
    db.commit()
    return _doc_out(d, doc_id or "")


def list_docs(db: Session, actor: Actor, app_id: int, collection: str, limit: int = 5000) -> dict[str, Any]:
    f, _, st = _app(db, actor, app_id)
    col, _ = _resolve(actor, collection, "collection")
    rows = db.scalars(select(AppDoc).where(AppDoc.file_id == f.id, AppDoc.collection == col)
                      .order_by(AppDoc.doc_id).limit(limit))
    out = {"rev": st.rev, "docs": [_doc_out(d, d.doc_id) for d in rows]}
    db.commit()
    return out


def write_doc(db: Session, actor: Actor, app_id: int, path: str, data: Any, *, merge: bool,
              if_version: int | None = None) -> dict[str, Any]:
    f, _, st = _app(db, actor, app_id)
    col, doc_id = _resolve(actor, path, "doc")
    if not isinstance(data, dict):
        raise BadRequest("A document is an object")
    d = db.scalar(select(AppDoc).where(AppDoc.file_id == f.id, AppDoc.collection == col, AppDoc.doc_id == doc_id))
    if if_version is not None and (d.version if d else 0) != if_version:
        raise Conflict("Someone changed this document meanwhile")
    if merge and d is None:
        raise NotFound("No such document")
    body = {**(d.data if d else {}), **data} if merge else dict(data)
    body = {k: v for k, v in body.items() if not (isinstance(v, dict) and v.get("__delete__") is True)}
    if len(json.dumps(body, separators=(",", ":"))) > MAX_DOC:
        raise TooLarge("A document can hold up to 1 MB")
    if d is None:
        if db.scalar(select(func.count()).select_from(AppDoc).where(AppDoc.file_id == f.id)) >= MAX_DOCS:
            raise TooLarge(f"An app can keep up to {MAX_DOCS:,} documents")
        d = AppDoc(file_id=f.id, collection=col, doc_id=doc_id, data=body, version=1, updated_by=actor.user.id)
        db.add(d)
    else:
        d.data, d.version, d.updated_by, d.updated_at = body, d.version + 1, actor.user.id, utcnow()
    st.rev += 1
    db.commit()
    return {"id": doc_id, "version": d.version, "rev": st.rev}


def delete_doc(db: Session, actor: Actor, app_id: int, path: str) -> dict[str, Any]:
    f, _, st = _app(db, actor, app_id)
    col, doc_id = _resolve(actor, path, "doc")
    d = db.scalar(select(AppDoc).where(AppDoc.file_id == f.id, AppDoc.collection == col, AppDoc.doc_id == doc_id))
    if d is not None:
        db.delete(d)
        st.rev += 1
    db.commit()
    return {"rev": st.rev}


def save_data(db: Session, actor: Actor, folder: str) -> dict[str, Any]:
    """Write the app's current shared data back into its bundle (data/<collection>.json), as new versions,
    so the bundle carries it when it is opened in Claude again. Private per-person data stays out."""
    f, m, _ = get(db, actor, folder)
    st = _state(db, f, m)
    by_col: dict[str, dict[str, Any]] = {}
    for d in db.scalars(select(AppDoc).where(AppDoc.file_id == f.id).order_by(AppDoc.collection, AppDoc.doc_id)):
        if d.collection.split("/")[:2] == ["data", "users"]:
            continue
        by_col.setdefault(d.collection, {})[d.doc_id] = d.data
    folder = paths.parent(f.path)
    meta = fs.SaveMeta(source="web")
    for col, docs in by_col.items():
        raw = (json.dumps(docs, indent=2, ensure_ascii=False) + "\n").encode()
        fs.save_file(db, actor, paths.join(folder, "data", *col.split("/")) + ".json", raw, meta)
    with open(paths.disk(f.path), "rb") as fh:
        man = json.load(fh)
    cols = sorted(set(m["collections"]) | set(by_col))
    if man.get("data", {}).get("collections") != cols:
        man["data"] = {**(man.get("data") or {}), "collections": cols}
        fs.save_file(db, actor, f.path, (json.dumps(man, indent=2) + "\n").encode(), fs.SaveMeta(source="web", tags=f.tags))
    db.refresh(st)
    return {"collections": len(by_col), "documents": sum(len(v) for v in by_col.values())}


# ---- serving the app's files ---------------------------------------------------------

def _token_app(db: Session, token: str) -> tuple[User, File, dict[str, Any]] | None:
    data = unsign(token, TOKEN_SALT, max_age=TOKEN_AGE)
    if not data:
        return None
    u = db.get(User, data.get("u"))
    f = db.get(File, data.get("a"))
    if u is None or u.status != "active" or f is None:
        return None
    if role_for(db, Actor(user=u, via="web"), paths.parent(f.path)) is None:
        return None
    m = _manifest(f)
    return (u, f, m) if m is not None else None


def serve(db: Session, token: str, rel: str) -> tuple[int, bytes, str]:
    """(status, body, content type) for one file of a running app."""
    got = _token_app(db, token)
    if got is None:
        return 403, b"This app link has expired. Open the app again from Artifact Buckets.", "text/plain"
    _, f, m = got
    if rel == RUNTIME:
        with open(RUNTIME_JS, "rb") as fh:
            return 200, fh.read(), "text/javascript"
    rel = _safe_rel(rel) or ""
    if rel.startswith("_blob/"):
        rel = _blob_file(f, m, rel[6:]) or ""
    if rel not in m["files"] and not rel.startswith("assets/"):
        return 404, b"Not part of this app", "text/plain"
    fp = paths.disk(paths.join(paths.parent(f.path), *rel.split("/")))
    if not os.path.isfile(fp):
        return 404, b"Not found", "text/plain"
    with open(fp, "rb") as fh:
        body = fh.read()
    mime = mimetypes.guess_type(rel)[0] or "application/octet-stream"
    if mime == "application/javascript":
        mime = "text/javascript"
    base = f"/app/{token}/"
    if mime.startswith(TEXT_TYPES) and b"/_blob/" in body:
        # Claude serves stored files at /_blob/<id>; here they live in the app's assets/ folder.
        body = re.sub(rb"(?<![\w/])/_blob/", (base + "_blob/").encode(), body)
    if rel == m["entry"]:
        body = inject_runtime(body, base + RUNTIME)
    return 200, body, mime


def _blob_file(f: File, m: dict[str, Any], ref: str) -> str | None:
    aid = ref.split("/", 1)[0].split(".", 1)[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", aid):
        return None
    for a in m["assets"]:
        if a["id"] == aid:
            return a["file"]
    d = paths.disk(paths.join(paths.parent(f.path), "assets"))
    if os.path.isdir(d):
        for name in os.listdir(d):
            if name.split(".", 1)[0] == aid:
                return f"assets/{name}"
    return None


def inject_runtime(html: bytes, src: str) -> bytes:
    """Put the runtime first, so `window.claude` exists before any of the app's own scripts run."""
    tag = f'<script src="{src}"></script>'.encode()
    m = re.search(rb"<head[^>]*>", html[:4096], re.I)
    if m:
        return html[:m.end()] + tag + html[m.end():]
    m = re.search(rb"<!doctype[^>]*>", html[:1024], re.I)
    if m:
        return html[:m.end()] + tag + html[m.end():]
    return tag + html


# ---- installing an app as its own desktop app (a web app manifest per app) ----------------------

GLYPHS = {
    "checklist": '<path d="M4 6.5l1.5 1.5L8 5.5M4 12.5l1.5 1.5L8 11.5M4 18.5l1.5 1.5L8 17.5"/><path d="M11 7h9M11 13h9M11 19h9"/>',
    "chart": '<path d="M4 20V10M10 20V4M16 20v-7M21 20H3"/>',
    "calendar": '<rect x="3.5" y="5" width="17" height="15" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>'
            '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "code": '<path d="M8.5 7L3.5 12l5 5M15.5 7l5 5-5 5"/>',
    "doc": '<path d="M7 3h7l5 5v11a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M14 3v5h5M9 13h6M9 17h6"/>',
    "users": '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.2a6.5 6.5 0 0 1 3.5 5.8"/>',
    "db": '<ellipse cx="12" cy="5.5" rx="8" ry="2.5"/><path d="M4 5.5v13c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5v-13"/><path d="M4 12c0 1.4 3.6 2.5 8 2.5s8-1.1 8-2.5"/>',
}
# Same words as the web app's AppTile.
ALIASES = {"list": "checklist", "todo": "checklist", "tasks": "checklist", "graph": "chart", "dashboard": "grid",
           "schedule": "calendar", "document": "doc", "notes": "doc", "team": "users", "people": "users", "data": "db"}
TINTS = [("#2A2214", "#F2A93B"), ("#1F2235", "#8AA4FF"), ("#1E2A24", "#4CC38A"), ("#2A1F2E", "#D59BE6"), ("#2E1D18", "#E5765C")]


def _hash(s: str) -> int:
    h = 7
    for c in s:
        h = (h * 31 + ord(c)) & 0xFFFFFFFF
    return h


def icon_svg(title: str, icon: str) -> str:
    """The app's tile as a square SVG, for the installed app's icon. Built only from the two words given."""
    title, icon = (title or "?")[:120], (icon or "").lower()[:40]
    bg, fg = TINTS[_hash(title or icon or "?") % len(TINTS)]
    g = GLYPHS.get(ALIASES.get(icon, icon))
    if g:
        mark = (f'<g transform="translate(128 128) scale(10.67)" fill="none" stroke="{fg}" stroke-width="1.6" '
                f'stroke-linecap="round" stroke-linejoin="round">{g}</g>')
    else:
        letter = (title.strip()[:1] or "?").upper()
        letter = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}.get(letter, letter)
        mark = (f'<text x="256" y="256" dy=".35em" text-anchor="middle" font-family="system-ui,sans-serif" '
                f'font-size="230" font-weight="600" fill="{fg}">{letter}</text>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><rect width="512" height="512" rx="112" '
            f'fill="#121316"/><rect width="512" height="512" rx="112" fill="{bg}" opacity=".9"/>{mark}</svg>')


def web_manifest(db: Session, actor: Actor, folder: str) -> dict[str, Any]:
    from urllib.parse import quote, urlencode
    _, m, _ = get(db, actor, folder)
    folder = paths.normalize(folder)
    start = "/app?" + urlencode({"path": folder})
    icon = "/app-icon.svg?" + urlencode({"t": m["title"], "i": m["icon"]})
    return {
        "id": start, "name": m["title"], "short_name": m["title"][:24], "description": m["description"],
        "start_url": start, "scope": "/", "display": "standalone", "display_override": ["window-controls-overlay", "standalone"],
        "background_color": "#0D0E10", "theme_color": "#0D0E10",
        "icons": [{"src": icon, "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
                  {"src": icon, "sizes": "512x512", "type": "image/svg+xml", "purpose": "any"}],
    }
