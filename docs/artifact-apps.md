# Claude artifacts and artifact apps

A Claude artifact is a page Claude publishes on claude.ai. Many are small apps: a tracker, a sign-up sheet, a
dashboard. They can keep shared data, store uploaded files, and since late 2026 be installed from the Claude
desktop app as an app of their own (**Install as app**, Mac and Windows).

Claude has no export button for them. Artifact Buckets keeps them as **app bundles**: one folder per app, with its
files, what it's allowed to do, and (if you want) its saved data. Anyone who can open the folder can open the app
again in Claude, as a new artifact of their own.

## Using apps in Artifact Buckets

Every app bundle shows up under **Apps** in the web app, and as an app (not a plain folder) in **Files**.

- **Open** runs the app right there, with its shared data. Everyone who opens it sees the same data, and changes
  from other people appear within a few seconds. Data under `data/users/me` stays private to each person.
- **Share** is the folder's sharing: give a group or a person access to the app's folder (or a team folder above
  it) and the app appears in their **Apps**. Viewers can use the app and add to its data; Editors can also change
  its files.
- **Install** puts the app on the computer as an app of its own, with its own window and icon (Chrome and Edge:
  **Install** in the address bar; Safari on a Mac: **File**, **Add to Dock**). It opens signed in as that person.
  Browsers only install apps from an `https` address, so the server needs one ([public-https.md](public-https.md)).
- **Open in Claude** gives the line to paste into Claude Code, which publishes the app as a Claude artifact. From
  there, the Claude desktop app's **Install as app** works too.
- **Save data into its folder** (Editors) writes the app's current data back into `data/<collection>.json`, so the
  bundle carries it when someone opens it in Claude.

### How an app runs here

The app runs in a sandboxed frame with no origin of its own, so it can't read Artifact Buckets pages or call its
API, and it can't send data in the background: it may load only its own files and the script libraries Claude
artifacts may use. Links it opens leave in a new tab, as from any web page. Its files come from a signed link that names the person and the app, lasts 12 hours, and is checked again on
every request, so it stops working when the person loses access. Everything else goes through the page around it,
which checks the person's access on every call:

| Capability | Here |
|---|---|
| `db` | Shared data kept by the server, per app. Kept when the app's folder is moved or renamed; deleted with the app. |
| `user` | The signed-in person's id and name, and other people's names by id or search. |
| `assets` | Files the app stores (photos, PDFs, fonts) go in its `assets/` folder, versioned like any file. Editors add them; everyone can when the app declares `upload: "interact"`. |
| `artifact` | The app saves itself: a new version of its page, for people who can edit its folder. Everyone who has it open reloads to the new version. |
| `room` | Who has the app open right now, and short messages between them. Messages only editors can send, unless the app opens a topic to everyone. Nothing is kept. |
| `mcp` | Artifact Buckets' own tools (list, save, search and so on), with the viewer's own permissions, and only the tools the app lists. Other connectors aren't here. |
| `sample` | Asking Claude, once an admin sets an Anthropic API key (`AB_ANTHROPIC_API_KEY`). Calls are billed to that key, limited per person per hour (`AB_APP_SAMPLE_PER_HOUR`, 60) and in the audit log. Without a key the app gets `null` and hides the feature. |
| `tts` | Read aloud with the browser's own voices. |
| `dictation` | The browser's speech recognition. Off unless an admin sets `AB_APP_DICTATION=true`, because Chrome and Edge send the audio to the browser maker. |
| `downloads` | Saves the file through the browser. |
| `desktop` | Only `install`: it opens the same install as the **Install** button. |
| `permissions` | Reports what's available. |
| Others (other connectors, `comments`, `files`, the desktop app's file and terminal access) | Not available. The app gets `null`, as it would in Claude without that permission. |

[`examples/site-inspections`](examples/site-inspections) is a sample app that uses nearly all of them: photos,
live presence, a ping, a report saved to a team folder, a summary from Claude, read aloud, dictation and a page that
renames itself.

## Saving and opening, from Claude Code

The plugin's `buckets-apps` skill does both directions. Ask in plain words:

- *"Save my equipment checkout artifact to the facilities team folder in buckets."*
- *"Back up all my artifact apps to buckets, without their data."*
- *"Open the onboarding checklist app from buckets as a new artifact."*

It needs Claude Code signed in with a Claude account, which gives it the tools to read and publish artifacts.

Saving reads the artifact's files, its declared capabilities and its database, and saves them as a bundle (by
default under `/users/<you>/apps/`). Opening publishes the bundle as a new private artifact, uploads its files and
writes its data back, then gives you the link. If the app can be installed, open the link in the Claude desktop
app and choose **Install as app**.

Before opening a bundle someone else saved, Claude reads its code and tells you what it asks for (shared data,
the desktop app, your connectors). It asks first before publishing an app that can call your connectors or needs
full access to your computer.

## The bundle

```
apps/equipment-checkout/
  artifact.json          the manifest
  index.html             the page, as published
  app.js                 every other published file, at its published path
  data/checkouts.json    one file per database collection, keyed by document id
  assets/<id>.png        uploaded files
```

`artifact.json` (`format: "claude-artifact-app"`, `format_version: 1`) holds the title, icon, description,
runtime contract, declared capabilities, the list of files, the database collections, the assets and where the
app came from. It is tagged `claude-app`, so search finds every bundle. The full layout is in the skill:
[`buckets-apps/SKILL.md`](../plugin-marketplace/artifact-buckets/skills/buckets-apps/SKILL.md).

Every file in a bundle is an ordinary file in Artifact Buckets: versioned, permissioned, in the trash for 30 days
when deleted, and in the audit log.

## What isn't carried over

- **People's private data.** Each viewer's own part of an app's database (`data/users/…`) stays in Claude.
- **Sharing.** A new artifact is private until you share it from its **Share** menu.
- **The link.** Opening a bundle makes a new artifact with a new link and its own copy of the data. It doesn't sync
  with the original.
- **Docs, Slides and Sheets** are built from a Claude template rather than files, so they aren't bundled this way.

## From inside an app

An artifact app can also call Artifact Buckets directly, through the `mcp` capability, for example to save a report
it generates into a team folder. It runs with the viewer's own sign-in and permissions:

- on claude.ai, through the [custom connector](claude-apps.md), which needs a public address;
- in the Claude desktop app, through the Artifact Buckets desktop extension (`host:artifact-buckets`), which works
  on your own network.

## Limits

claude.ai allows files up to 20 MB each and 25,000 database documents per artifact. Saves through the connector
follow your Artifact Buckets quota and size limits.
