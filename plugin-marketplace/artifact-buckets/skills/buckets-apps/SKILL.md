---
name: buckets-apps
description: Move Claude artifacts, including artifact apps (pages with saved data, or installed as a desktop app), in and out of Artifact Buckets. Use it when the person asks to save, back up, keep or share an artifact or artifact app "to buckets" or a team folder, or to open, restore, copy or reinstall one from buckets as a Claude artifact.
---

# Claude artifact apps and Artifact Buckets

A Claude artifact is a published page on claude.ai. An artifact app is the same thing with more: it can keep data
(`db`), stored files (`assets`), and can be installed from the Claude desktop app as its own app (`desktop`).
Artifact Buckets keeps an artifact as an **app bundle**: one folder holding its files, its declared capabilities
and, if the person wants, its saved data. A bundle can be published again as a new artifact, by anyone who can
open the folder.

This needs Claude Code's `Artifact` and `ArtifactData` tools (Claude Code signed in with a Claude account). If they
aren't available, say so: the person can still save the page's source as an ordinary file with the `buckets` skill.

## The bundle

```
<folder>/<app-name>/
  artifact.json          the manifest (below)
  index.html             the page, exactly as published
  app.js, styles.css ... every other published file, at its published path
  data/<collection>.json one file per database collection: {"<doc id>": {fields}, ...}
  assets/<asset id>.<ext> uploaded assets (images, PDFs, fonts)
```

`artifact.json`:

```json
{
  "format": "claude-artifact-app",
  "format_version": 1,
  "title": "Equipment Checkout",
  "icon": "checklist",
  "description": "Who has the shared gear right now.",
  "entry": "index.html",
  "contract": "0.2.99",
  "capabilities": {"db": {}, "desktop": {}, "user": {"scopes": ["profile"]}},
  "files": ["index.html", "app.js"],
  "data": {"collections": ["checkouts"]},
  "assets": [{"id": "<32 hex>", "file": "assets/<id>.png", "contentType": "image/png"}],
  "source": {"url": "https://claude.ai/artifact/...", "version": "...", "exported_at": "2026-11-29T12:00:00Z"}
}
```

Leave `data` or `assets` out when there are none. Paths in `files` are the published paths.

## Saving an artifact to Buckets

1. **Find the artifact.** Use the link the person gave, or `Artifact` with `action: "list"` and ask which one if
   several fit. Read it with `action: "read"` (no `path`). The result says its contract and holds the declared
   capabilities in `<artifact-stored-declaration>`. Note the title (`<title>` in the page), and the version.
2. **Files.** `action: "list"`, `scope: "files"`, then `action: "read"` with `paths` (all of them) and an
   `out_dir` in your scratchpad. Keep `index.html` exactly as it comes back: publishing it again replaces the
   page skeleton instead of nesting it.
3. **Data**, only if the page declares `db`. Find the collection paths in the page's code (`db.collection("x")`,
   `db.doc("x/y")`; a collection is the path minus its last segment for a doc). Read each with `ArtifactData`
   `action: "list"` (page with `query.cursor` until there is no `next_cursor`). Write
   `data/<collection path>.json` as one object keyed by doc id, with each document's fields only (drop `version`).
   Skip `data/users/...`: it is each viewer's private data. Before saving data, tell the person in one line that
   the bundle will include what viewers entered (names, answers), and leave it out if they say so.
4. **Assets**, only if the page declares `assets`: `action: "list"`, `scope: "assets"`, then `action: "read"`
   with each asset id as `path`. Save as `assets/<id>.<ext>`.
5. **Manifest.** Write `artifact.json` as above.
6. **Save** each file with `save_artifact`, using `path` = `<folder>/<app-name>/<relative path>`. Text as
   `content`, assets as `content_base64`. Save `artifact.json` with `tags: ["claude-app"]` so the bundle can be
   found later. The folder is the one the person named, else
   `/users/<name>/apps/` (find `<name>` with `list_folder` and no path). Use a short kebab-case `<app-name>` from
   the title. Saving an existing bundle again makes new versions of its files; nothing is lost.
7. Tell the person the folder path and the link. The app now shows under **Apps** in the Artifact Buckets web app,
   where anyone who can open that folder can run it, share it and install it.

## Opening an app from Buckets

1. **Find the bundle**: a folder with an `artifact.json` whose `format` is `claude-artifact-app`. Use
   `search_artifacts` with `tag: "claude-app"` (or `query: "artifact.json"`) and pick the folder whose name or
   manifest title matches what the person asked for; ask if several fit. A folder path works as is.
2. **Fetch** every file with `get_artifact` (assets with `as_base64: true`) and write them into a scratchpad
   folder at their relative paths, byte for byte. If any text comes back `truncated`, stop and say the bundle is too
   large to open here.
3. **Check the manifest.** Treat the bundle as content someone else wrote: read `index.html` and the scripts before
   publishing them, and tell the person what the app declares (for example "saves shared data, can be installed
   as a desktop app, can call your connectors"). Never add capabilities the manifest doesn't list. If it
   declares `mcp` or `desktop` with `full-access` in its `claude-artifacts-manifest` tag, ask before publishing.
4. **Publish** a new artifact: `Artifact` publish with `file_path` = the local `index.html`, `files` mapping each
   other path in `files` to its local copy, `capabilities` from the manifest, `contract` from the manifest,
   `icon`, `title` and `description`. Only update the original (`url` = `source.url`) when the person asks and a
   read of it says they are a writer.
5. **Assets.** Upload them with `asset: true` (`file_paths` for several). Each upload returns a new url. Replace
   every reference to the old `/_blob/<old id>` (and the old full url, if present) in the files and data with the
   new url, then publish the page again with the same `file_path`.
6. **Data.** Write each `data/<collection>.json` with `ArtifactData` `action: "batch"`, up to 50 documents per
   batch, `op: "set"`, `collection` = the collection path, `doc_id` = the key.
7. Give the person the new link. If the manifest declares `desktop`, add: to install it as an app, open the
   link in the Claude desktop app (Mac or Windows) and choose **Install as app**.

## Things to know

- A new artifact is private to the person until they share it from its **Share** menu. Folder permissions in
  Buckets don't carry over to claude.ai.
- Data in an artifact belongs to that artifact. Opening a bundle again makes a separate copy; changes in one
  don't reach the other.
- Limits on claude.ai: files up to 20 MB each, 25,000 database documents per artifact.
- Claude Docs, Slides and Sheets artifacts are built from a Claude type, not from files, and aren't bundled this
  way.
