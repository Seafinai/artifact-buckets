# Claude artifacts and artifact apps

A Claude artifact is a page Claude publishes on claude.ai. Many are small apps: a tracker, a sign-up sheet, a
dashboard. They can keep shared data, store uploaded files, and since late 2026 be installed from the Claude
desktop app as an app of their own (**Install as app**, Mac and Windows).

Claude has no export button for them. Artifact Buckets keeps them as **app bundles**: one folder per app, with its
files, what it's allowed to do, and (if you want) its saved data. Anyone who can open the folder can open the app
again in Claude, as a new artifact of their own.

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
