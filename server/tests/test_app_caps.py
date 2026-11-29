"""The rest of Claude's artifact runtime for apps opened here: stored files, pages that save themselves, Artifact
Buckets' own tools, asking Claude, presence and people lookup. Each runs as the person, for declared capabilities only."""
import json
import types

from fastapi.testclient import TestClient

from app import app_caps, config

APP = "/users/alice/apps/field-reports"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def manifest(**caps):
    return {"format": "claude-artifact-app", "format_version": 1, "title": "Field Reports", "icon": "chart",
            "entry": "index.html", "files": ["index.html"], "capabilities": {"db": {}, "user": {}, **caps}}


def make_app(web, **caps):
    for path, content in ((f"{APP}/artifact.json", json.dumps(manifest(**caps))),
                          (f"{APP}/index.html", "<!doctype html><html><head></head><body><p>v1</p></body></html>")):
        r = web.post("/api/fs/save-text", json={"path": path, "content": content})
        assert r.status_code == 200, r.text
    return web.get("/api/apps/open", params={"path": APP}).json()


def share(owner, name, role):
    r = owner.post("/api/fs/share", json={"path": APP, "kind": "user", "name": name, "role": role})
    assert r.status_code == 200, r.text


def err(r):
    return r.json()["message"].split(":", 1)[0]


def test_undeclared_capabilities_are_refused(make_user):
    alice = make_user("alice")
    o = make_app(alice)
    base = f"/api/apps/{o['id']}"
    assert alice.post(f"{base}/assets", content=PNG, headers={"content-type": "image/png"}).status_code == 403
    assert alice.post(f"{base}/publish", json={"html": "<!doctype html><p>x"}).status_code == 403
    assert alice.get(f"{base}/mcp/tools").status_code == 403
    assert alice.post(f"{base}/room", json={"peer": "peer-aaaaaaaa"}).status_code == 403
    assert o["env"] == {"sample": False, "dictation": False}


def test_assets_upload_serve_list_delete(app, make_user):
    alice, bob = make_user("alice"), make_user("bob")
    o = make_app(alice, assets={})
    share(alice, "bob", "viewer")
    base = f"/api/apps/{o['id']}"
    r = alice.post(f"{base}/assets", content=PNG, headers={"content-type": "image/png"})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["contentType"] == "image/png" and a["sizeBytes"] == len(PNG) and len(a["id"]) == 32
    frame = o["url"].rsplit("/", 1)[0]
    got = TestClient(app).get(f"{frame}/_blob/{a['id']}")
    assert got.status_code == 200 and got.content == PNG and "sandbox" in got.headers["content-security-policy"]
    assert [x["id"] for x in alice.get(f"{base}/assets").json()["assets"]] == [a["id"]]
    # Viewers can't add files unless the app lets everyone upload; nobody can add a type that isn't allowed.
    r = bob.post(f"{base}/assets", content=PNG, headers={"content-type": "image/png"})
    assert r.status_code == 403 and err(r) == "not_uploader"
    r = alice.post(f"{base}/assets", content=b"MZ", headers={"content-type": "application/x-msdownload"})
    assert r.status_code == 400 and err(r) == "unsupported_type"
    assert bob.delete(f"{base}/assets", params={"ref": a["id"]}).status_code == 403
    assert alice.delete(f"{base}/assets", params={"ref": f"/_blob/{a['id']}"}).json() == {"deleted": True}
    assert alice.get(f"{base}/assets").json()["assets"] == []


def test_contributor_uploads_when_the_app_allows(make_user):
    alice, bob = make_user("alice"), make_user("bob")
    o = make_app(alice, assets={"upload": "interact"})
    share(alice, "bob", "viewer")
    r = bob.post(f"/api/apps/{o['id']}/assets", content=PNG, headers={"content-type": "image/png"})
    assert r.status_code == 200, r.text
    assert len(alice.get(f"/api/apps/{o['id']}/assets").json()["assets"]) == 1


def test_app_saves_itself(app, make_user):
    alice, bob = make_user("alice"), make_user("bob")
    o = make_app(alice, artifact={})
    share(alice, "bob", "viewer")
    base = f"/api/apps/{o['id']}"
    page = o["page"]
    assert alice.get(f"{base}/rev").json()["page"] == page
    html = '<!doctype html><html><head><script src="/app/tok/__runtime.js"></script></head><body><p>v2</p></body></html>'
    r = bob.post(f"{base}/publish", json={"html": html, "base": page})
    assert r.status_code == 403 and err(r) == "not_writer"
    r = alice.post(f"{base}/publish", json={"html": "<p>no doctype", "base": page})
    assert r.status_code == 400 and err(r) == "invalid_content"
    r = alice.post(f"{base}/publish", json={"html": html, "base": page})
    assert r.status_code == 200, r.text
    new = r.json()["page"]
    assert new != page and bob.get(f"{base}/rev").json()["page"] == new
    # A view that saw the old version loses the race instead of overwriting.
    r = alice.post(f"{base}/publish", json={"html": html.replace("v2", "v3"), "base": page})
    assert r.status_code == 409 and err(r) == "conflict"
    body = TestClient(app).get(alice.get("/api/apps/open", params={"path": APP}).json()["url"]).text
    assert "<p>v2</p>" in body and "/app/tok/" not in body and body.count("__runtime.js") == 1


def test_app_calls_buckets_tools_as_the_person(make_user):
    alice, bob = make_user("alice"), make_user("bob")
    o = make_app(alice, mcp={"servers": [{"server": "Artifact Buckets", "tools": ["list_folder", "save_artifact"]},
                                         {"server": "Slack", "tools": ["send_message"]}]})
    share(alice, "bob", "viewer")
    base = f"/api/apps/{o['id']}"
    servers = alice.get(f"{base}/mcp/tools").json()["servers"]
    assert [s["server"] for s in servers] == ["Artifact Buckets"]
    assert sorted(t["name"] for t in servers[0]["tools"]) == ["list_folder", "save_artifact"]
    r = alice.post(f"{base}/mcp/call", json={"server": "Artifact Buckets", "tool": "list_folder", "args": {"path": "/users/alice/apps"}})
    assert r.status_code == 200, r.text
    assert any(f["name"] == "field-reports" for f in r.json()["payload"]["folders"])
    # Runs with the viewer's own rights: Bob can't save into Alice's home through her app.
    r = bob.post(f"{base}/mcp/call", json={"server": "Artifact Buckets", "tool": "save_artifact",
                                           "args": {"path": "/users/alice/x.txt", "content": "hi"}})
    assert r.status_code == 403
    r = alice.post(f"{base}/mcp/call", json={"server": "Artifact Buckets", "tool": "delete", "args": {"path": APP}})
    assert r.status_code == 403 and err(r) == "not_in_manifest"
    r = alice.post(f"{base}/mcp/call", json={"server": "Slack", "tool": "send_message", "args": {}})
    assert r.status_code == 404 and err(r) == "server_not_connected"
    d = alice.get(f"{base}/mcp/describe", params={"server": "Artifact Buckets", "tool": "list_folder"}).json()
    assert d["inputSchema"]["type"] == "object"


def test_sample_off_without_a_key_then_one_call(make_user, monkeypatch):
    alice = make_user("alice")
    o = make_app(alice, sample={})
    base = f"/api/apps/{o['id']}"
    assert alice.get(f"{base}/sample/limits").json()["available"] is False
    r = alice.post(f"{base}/sample", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503 and err(r) == "not_granted"

    seen = {}

    class Fake:
        def __init__(self, **kw):
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=self.create))
            self.messages = self.beta.messages

        def create(self, **kw):
            seen.update(kw)
            block = types.SimpleNamespace(to_dict=lambda: {"type": "text", "text": "Three items are overdue."})
            return types.SimpleNamespace(content=[block], stop_reason="end_turn", model=kw["model"],
                                         usage=types.SimpleNamespace(input_tokens=10, output_tokens=5))

    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", Fake)
    monkeypatch.setattr(config.settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(config.settings, "app_sample_per_hour", 2)
    app_caps._calls.clear()
    assert alice.get("/api/apps/open", params={"path": APP}).json()["env"]["sample"] is True
    r = alice.post(f"{base}/sample", json={"messages": [{"role": "user", "content": "What's overdue?"}], "modelTier": "quick"})
    assert r.status_code == 200, r.text
    assert r.json()["content"][0]["text"] == "Three items are overdue."
    assert seen["model"] == "claude-haiku-5-5" and seen["output_config"] == {"effort": "low"}
    r = alice.post(f"{base}/sample", json={"messages": [{"role": "user", "content": "And now?"}]})
    assert seen["model"] == config.settings.app_sample_model and seen.get("fallbacks") == "default"
    r = alice.post(f"{base}/sample", json={"messages": [{"role": "user", "content": "Again"}]})
    assert r.status_code == 429 and err(r) == "rate_limited"
    r = alice.post(f"{base}/sample", json={"messages": [{"role": "user", "content": "x"}], "images": [{"type": "image/png", "data": ""}]})
    assert r.status_code == 400  # images only when the app declares them


def test_room_presence_and_messages(make_user):
    alice, bob = make_user("alice"), make_user("bob")
    o = make_app(alice, room={"topics": {"wave": "interact"}})
    share(alice, "bob", "viewer")
    base = f"/api/apps/{o['id']}/room"
    a = alice.post(base, json={"peer": "alice-peer-1", "presence": {"cursor": [1, 2]}}).json()
    since = a["seq"]
    b = bob.post(base, json={"peer": "bob-peer-001", "since": since, "emit": [{"topic": "wave", "data": {"hi": 1}}]}).json()
    assert {p["peer"] for p in b["peers"]} == {"alice-peer-1", "bob-peer-001"}
    assert next(p for p in b["peers"] if p["peer"] == "alice-peer-1")["presence"] == {"cursor": [1, 2]}
    a = alice.post(base, json={"peer": "alice-peer-1", "since": since}).json()
    assert [(e["topic"], e["data"], e["by"]) for e in a["events"]] == [("wave", {"hi": 1}, b["peers"][1]["by"])]
    r = bob.post(base, json={"peer": "bob-peer-001", "emit": [{"topic": "advance", "data": 1}]})
    assert r.status_code == 403 and err(r) == "not_permitted"
    assert bob.post(base, json={"peer": "alice-peer-1"}).status_code == 403  # someone else's peer
    other = bob.post(base, json={"peer": "bob-peer-002", "room": "table-2"}).json()
    assert [p["peer"] for p in other["peers"]] == ["bob-peer-002"]
    bob.post(base, json={"peer": "bob-peer-001", "leave": True})
    assert {p["peer"] for p in alice.post(base, json={"peer": "alice-peer-1"}).json()["peers"]} == {"alice-peer-1"}


def test_people_lookup(make_user):
    alice, _ = make_user("alice"), make_user("bobby")
    o = make_app(alice)
    base = f"/api/apps/{o['id']}/people"
    found = alice.get(base, params={"q": "bob"}).json()["results"]
    assert [p["name"] for p in found] == ["Bobby"] and found[0]["email"] is None
    me = o["me"]["id"]
    profiles = alice.get(base, params={"ids": f"{me},{found[0]['id']},u_999999"}).json()["profiles"]
    assert profiles[me]["isMe"] is True and set(profiles) == {me, found[0]["id"]}
