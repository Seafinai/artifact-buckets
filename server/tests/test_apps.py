"""Claude artifact apps: found by their manifest, shared through their folder, run from a signed link, data kept."""
import json

from fastapi.testclient import TestClient

APP = "/users/alice/apps/equipment-checkout"
MANIFEST = {
    "format": "claude-artifact-app", "format_version": 1, "title": "Equipment Checkout", "icon": "checklist",
    "description": "Who has the shared gear right now.", "entry": "index.html", "contract": "0.2.99",
    "capabilities": {"db": {}, "user": {"scopes": ["profile"]}, "desktop": {}},
    "files": ["index.html", "app.js"], "data": {"collections": ["checkouts"]},
    "assets": [{"id": "0123456789abcdef0123456789abcdef", "file": "assets/logo.svg"}],
}
INDEX = ('<!doctype html><html><head><meta charset=utf8></head><body><title>Equipment Checkout</title>'
         '<img src="/_blob/0123456789abcdef0123456789abcdef"><script src="app.js"></script></body></html>')


def save(web, path, content):
    r = web.post("/api/fs/save-text", json={"path": path, "content": content})
    assert r.status_code == 200, r.text


def bundle(web, folder=APP, manifest=MANIFEST):
    save(web, f"{folder}/artifact.json", json.dumps(manifest))
    save(web, f"{folder}/index.html", INDEX)
    save(web, f"{folder}/app.js", "console.log('hi')")
    save(web, f"{folder}/assets/logo.svg", "<svg xmlns='http://www.w3.org/2000/svg'/>")
    save(web, f"{folder}/data/checkouts.json", json.dumps({"projector": {"item": "Projector", "holder": "Sales"}}))
    save(web, f"{folder}/notes.txt", "not part of the app")


def test_apps_are_found_and_marked(make_user):
    alice = make_user("alice")
    bundle(alice)
    save(alice, "/users/alice/apps/broken/artifact.json", '{"format": "something-else"}')
    apps = alice.get("/api/apps").json()["apps"]
    assert [a["title"] for a in apps] == ["Equipment Checkout"]
    a = apps[0]
    assert a["path"] == APP and a["role"] == "owner" and "db" in a["capabilities"]
    listing = alice.get("/api/fs/list", params={"path": "/users/alice/apps"}).json()
    assert {f["name"]: bool(f.get("app")) for f in listing["folders"]} == {"broken": False, "equipment-checkout": True}
    assert listing["folders"][1]["app"] == {"title": "Equipment Checkout", "icon": "checklist"}


def test_sharing_the_folder_shares_the_app(make_user):
    alice, bob = make_user("alice"), make_user("bob")
    bundle(alice)
    assert bob.get("/api/apps").json()["apps"] == []
    assert bob.get("/api/apps/open", params={"path": APP}).status_code == 404
    r = alice.post("/api/fs/share", json={"path": APP, "kind": "user", "name": "bob", "role": "viewer"})
    assert r.status_code == 200, r.text
    apps = bob.get("/api/apps").json()["apps"]
    assert apps[0]["role"] == "viewer"
    assert alice.get("/api/apps").json()["apps"][0]["shared_with"][0]["role"] == "viewer"


def test_open_serves_sandboxed_files_with_runtime(app, make_user):
    alice = make_user("alice")
    bundle(alice)
    o = alice.get("/api/apps/open", params={"path": APP}).json()
    assert o["me"]["id"].startswith("u_") and o["url"].endswith("/index.html")
    anon = TestClient(app)  # the frame's requests carry no cookie: the link alone works
    r = anon.get(o["url"])
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert csp.startswith("sandbox allow-scripts") and "connect-src 'none'" in csp and "allow-same-origin" not in csp
    body = r.text
    base = o["url"].rsplit("/", 1)[0]
    assert body.index("__runtime.js") < body.index("app.js")
    assert f'"{base}/_blob/0123456789abcdef0123456789abcdef"' in body
    assert anon.get(f"{base}/_blob/0123456789abcdef0123456789abcdef").headers["content-type"].startswith("image/svg+xml")
    assert anon.get(f"{base}/app.js").status_code == 200
    assert anon.get(f"{base}/__runtime.js").text.lstrip().startswith("// Artifact Buckets runtime")
    assert anon.get(f"{base}/assets/logo.svg").status_code == 200
    for bad in ("notes.txt", "artifact.json", "data/checkouts.json", "../apps/equipment-checkout/app.js"):
        assert anon.get(f"{base}/{bad}").status_code in (404, 403), bad
    assert anon.get(o["url"].replace("/app/", "/app/x")).status_code == 403


def test_link_stops_working_when_access_ends(app, make_user):
    alice, bob = make_user("alice"), make_user("bob")
    bundle(alice)
    alice.post("/api/fs/share", json={"path": APP, "kind": "user", "name": "bob", "role": "viewer"})
    url = bob.get("/api/apps/open", params={"path": APP}).json()["url"]
    assert TestClient(app).get(url).status_code == 200
    acc = alice.get("/api/fs/access", params={"path": APP}).json()["access"]
    gid = next(g["grant_id"] for g in acc if g["principal"].get("name") == "bob")
    assert alice.delete(f"/api/grants/{gid}").status_code == 200
    assert TestClient(app).get(url).status_code == 403


def test_data_seeded_shared_and_private(make_user):
    alice, bob = make_user("alice"), make_user("bob")
    bundle(alice)
    alice.post("/api/fs/share", json={"path": APP, "kind": "user", "name": "bob", "role": "viewer"})
    aid = alice.get("/api/apps/open", params={"path": APP}).json()["id"]
    docs = alice.get(f"/api/apps/{aid}/docs", params={"collection": "checkouts"}).json()["docs"]
    assert docs == [{"id": "projector", "exists": True, "data": {"item": "Projector", "holder": "Sales"}, "version": 1}]
    # Anyone who can open the app can use it, viewers included.
    r = bob.put(f"/api/apps/{aid}/doc", json={"path": "checkouts/laptop", "data": {"item": "Laptop", "holder": "Bob"}})
    assert r.status_code == 200, r.text
    rev = r.json()["rev"]
    assert alice.get(f"/api/apps/{aid}/rev").json()["rev"] == rev
    r = alice.put(f"/api/apps/{aid}/doc", json={"path": "checkouts/laptop", "data": {"holder": None}, "merge": True})
    assert r.json()["version"] == 2
    r = bob.put(f"/api/apps/{aid}/doc", json={"path": "checkouts/laptop", "data": {"x": 1}, "if_version": 1})
    assert r.status_code == 409
    # Private space: data/users/me is the viewer's own and nobody else's.
    assert bob.put(f"/api/apps/{aid}/doc", json={"path": "data/users/me/prefs", "data": {"theme": "dark"}}).status_code == 200
    bob_key = bob.get("/api/apps/open", params={"path": APP}).json()["me"]["id"]
    assert alice.get(f"/api/apps/{aid}/doc", params={"path": f"data/users/{bob_key}/prefs"}).status_code == 403
    assert bob.get(f"/api/apps/{aid}/doc", params={"path": "data/users/me/prefs"}).json()["data"] == {"theme": "dark"}
    assert bob.get(f"/api/apps/{aid}/doc", params={"path": "checkouts"}).status_code == 400
    assert alice.delete(f"/api/apps/{aid}/doc", params={"path": "checkouts/laptop"}).status_code == 200
    # Someone without access gets nothing.
    carol = make_user("carol")
    assert carol.get(f"/api/apps/{aid}/docs", params={"collection": "checkouts"}).status_code == 404


def test_data_survives_a_move_and_saves_back_to_the_bundle(make_user):
    alice = make_user("alice")
    bundle(alice)
    aid = alice.get("/api/apps/open", params={"path": APP}).json()["id"]
    alice.put(f"/api/apps/{aid}/doc", json={"path": "checkouts/speaker", "data": {"item": "Speaker", "holder": "Ops"}})
    alice.put(f"/api/apps/{aid}/doc", json={"path": "data/users/me/prefs", "data": {"private": True}})
    new = "/users/alice/apps/gear"
    assert alice.post("/api/fs/move", json={"src": APP, "dst": new}).status_code == 200
    assert alice.get("/api/apps/open", params={"path": new}).json()["id"] == aid
    r = alice.post("/api/apps/save-data", json={"path": new})
    assert r.status_code == 200, r.text
    saved = json.loads(alice.get("/api/fs/download", params={"path": f"{new}/data/checkouts.json"}).content)
    assert set(saved) == {"projector", "speaker"}
    files = alice.get("/api/fs/list", params={"path": f"{new}/data"}).json()
    assert [f["name"] for f in files["files"]] == ["checkouts.json"]  # private data stays out


def test_runtime_is_valid_javascript_shape():
    from app import apps
    src = open(apps.RUNTIME_JS).read()
    assert "Object.defineProperty(window, 'claude'" in src and "postMessage" in src


def test_install_manifest_and_icon(app, make_user):
    alice, bob = make_user("alice"), make_user("bob")
    bundle(alice)
    r = alice.get("/api/apps/manifest", params={"path": APP})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["name"] == "Equipment Checkout" and m["display"] == "standalone"
    assert m["start_url"] == m["id"] and m["start_url"].startswith("/app?path=")
    assert bob.get("/api/apps/manifest", params={"path": APP}).status_code == 404
    icon = TestClient(app).get(m["icons"][0]["src"])
    assert icon.status_code == 200 and icon.text.startswith("<svg") and "image/svg+xml" in icon.headers["content-type"]
    assert "&lt;" in TestClient(app).get("/app-icon.svg", params={"t": "<script>", "i": ""}).text
