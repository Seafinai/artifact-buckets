"""Hands out the Claude Code plugin from the server itself, with this server's address built in.

People connect Claude Code with one line (an install script for Windows or for macOS and Linux), and IT
can push the same plugin to every computer with Claude Code's managed settings. Nobody sets an
environment variable, clones a repository or types the server address.

  /claude/marketplace.json            plugin marketplace (Claude Code "url" marketplace source)
  /claude/artifact-buckets-<v>.zip    the plugin, .mcp.json pointing at <base_url>/mcp (sha256-pinned)
  /claude/install.ps1, install.sh     one-line installers
  /claude/managed-settings.json       the policy IT pushes (Intune, Group Policy, Jamf)
  /claude/setup.md                    the same steps written for Claude Code, so a person can just ask
                                      "Set up Artifact Buckets from <server>/claude/setup.md"
  /claude/ca.crt                      only when AB_INSTALL_CA_FILE is set: a self-signed server
                                      certificate (not a CA, valid only for this server's address)

With a self-signed certificate, the setup line doesn't come from this server at all: it fetches a small connect
script from connect_url (GitHub, over HTTPS) and hands it this server's address and certificate fingerprint. The
script checks the fingerprint before it trusts the server, then fetches install.ps1 or install.sh from here over
that pinned connection. So no part of setup travels over plain http, where it could be swapped on the way.

All of it is public and holds nothing secret: the plugin is the same for everyone, and signing in
still happens in the browser.
"""
from __future__ import annotations

import functools
import hashlib
import io
import json
import os
import re
import zipfile
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from . import config

MARKETPLACE = "artifact-buckets"
PLUGIN = "artifact-buckets"
SERVER = "artifact-buckets"  # MCP server name inside the plugin
router = APIRouter()


def plugin_dir() -> str:
    return os.path.realpath(config.settings.plugin_dir)


@functools.lru_cache(maxsize=4)
def _build(src: str, base_url: str, mtime: float) -> tuple[bytes, str, str]:
    """Zip the plugin with this server's address baked in. Fixed timestamps and order, so the same
    plugin and address always give the same bytes and the same sha256 (no needless updates)."""
    with open(os.path.join(src, ".claude-plugin", "plugin.json"), encoding="utf-8") as f:
        version = json.load(f)["version"]
    files: list[tuple[str, bytes]] = []
    for root, dirs, names in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__",))
        for n in sorted(names):
            full = os.path.join(root, n)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            with open(full, "rb") as f:
                data = f.read()
            if rel == ".mcp.json":
                data = (json.dumps({"mcpServers": {SERVER: {"type": "http", "url": f"{base_url}/mcp"}}}, indent=2) + "\n").encode()
            files.append((rel, data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in files:
            info = zipfile.ZipInfo(rel, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    blob = buf.getvalue()
    return blob, hashlib.sha256(blob).hexdigest(), version


def bundle() -> tuple[bytes, str, str]:
    src = plugin_dir()
    mtime = max((os.path.getmtime(os.path.join(r, n)) for r, _, ns in os.walk(src) for n in ns), default=0.0)
    return _build(src, config.settings.base_url, mtime)


def zip_name(version: str) -> str:
    return f"{PLUGIN}-{version}.zip"


def marketplace_url() -> str:
    return config.settings.plugin_marketplace or f"{config.settings.base_url}/claude/marketplace.json"


def install_base() -> str:
    """Where the one-line installers are fetched from: normally the server itself. A server with its own certificate
    always uses itself (over HTTPS): older installs set a plain http address here, which is no longer used."""
    if _ca() is not None:
        return config.settings.base_url.rstrip("/")
    return (config.settings.install_url or config.settings.base_url).rstrip("/")


def _ca() -> tuple[bytes, str] | None:
    path = config.settings.install_ca_file
    if not path or not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        pem = f.read()
    import base64
    import re
    m = re.search(rb"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", pem, re.S)
    if not m:
        return None
    der = base64.b64decode(b"".join(m.group(1).split()))
    return pem, hashlib.sha256(der).hexdigest().upper()


def managed_settings() -> dict[str, Any]:
    return {
        "extraKnownMarketplaces": {MARKETPLACE: {"source": {"source": "url", "url": marketplace_url()}, "autoUpdate": True}},
        "enabledPlugins": {f"{PLUGIN}@{MARKETPLACE}": True},
    }


# Pasted into a Claude that can't run commands (a chat, not Claude Code), the message asks for one short answer.
PROMPT_HEAD = "For Claude Code. "
PROMPT_TAIL = (". If you can't run commands here, don't explain the steps: reply only that this needs Claude Code "
               "(a terminal, or the Code tab in the Claude desktop app), or the Add to Claude Desktop button on the "
               "Artifact Buckets Connect page.")


def connect_lines(pin: str) -> dict[str, str]:
    """The setup and removal lines for a server with a self-signed certificate: a connect script from connect_url
    (public HTTPS), given this server's address and the certificate's SHA-256 fingerprint to check it against."""
    cu, base = config.settings.connect_url, config.settings.base_url
    guide = f"{cu}/README.md for the server {base} with certificate fingerprint {pin}"
    return {
        "windows": f"& ([scriptblock]::Create((irm {cu}/connect.ps1))) {base} {pin}",
        "unix": f"curl -fsSL {cu}/connect.sh | sh -s -- {base} {pin}",
        "uninstall_windows": f"& ([scriptblock]::Create((irm {cu}/connect.ps1))) {base} {pin} remove",
        "uninstall_unix": f"curl -fsSL {cu}/connect.sh | sh -s -- {base} {pin} remove",
        "prompt": f"{PROMPT_HEAD}Set up Artifact Buckets on this computer by following {guide}{PROMPT_TAIL}",
        "remove_prompt": f"Remove Artifact Buckets from this computer by following {guide}",
    }


def setup_info() -> dict[str, Any]:
    """What the Connect page shows."""
    b = install_base()
    c = _ca()
    info = {
        "windows": f"irm {b}/claude/install.ps1 | iex",
        "prompt": f"{PROMPT_HEAD}Set up Artifact Buckets on this computer by following {b}/claude/setup.md{PROMPT_TAIL}",
        "unix": f"curl -fsSL {b}/claude/install.sh | sh",
        "uninstall_windows": f"irm {b}/claude/uninstall.ps1 | iex",
        "uninstall_unix": f"curl -fsSL {b}/claude/uninstall.sh | sh",
        "remove_prompt": f"Remove Artifact Buckets from this computer by following {b}/claude/setup.md",
        "marketplace": marketplace_url(),
        "plugin": f"{PLUGIN}@{MARKETPLACE}",
        "managed_settings": managed_settings(),
        "private_ca": c is not None,
        "fingerprint": c[1] if c else None,
    }
    if c:
        info.update(connect_lines(c[1]))
    info["web"] = web_info(private_ca=c is not None)
    return info


def web_info(private_ca: bool) -> dict[str, Any]:
    """Claude on the web, desktop and mobile connect from Anthropic's servers, so they need this server at a public
    https address with a certificate from a public authority. Say why not, when we can tell it won't work."""
    import ipaddress
    from urllib.parse import urlparse
    base = config.settings.base_url
    u = urlparse(base)
    host = (u.hostname or "").lower()
    why = None
    if not config.settings.claude_web:
        why = "off"
    elif u.scheme != "https":
        why = "http"
    else:
        try:
            ip = ipaddress.ip_address(host)
            why = "ip" if not ip.is_global else None
        except ValueError:
            if "." not in host or host.endswith((".local", ".lan", ".internal", ".home.arpa", ".localdomain", ".corp")):
                why = "private_name"
        if why is None and private_ca:
            why = "self_signed"
    return {"url": f"{base}/mcp", "ready": why is None, "why": why}


def _plain_http(request: Request) -> Response | None:
    """With a self-signed certificate, setup scripts are only handed out over HTTPS (the connect script fetches
    them over a connection pinned to the certificate). An old setup line that still asks over plain http gets
    told where the new one is, instead of a script someone on the network could have swapped."""
    if _ca() is None or request.url.scheme == "https":
        return None
    return PlainTextResponse("This setup line is out of date. Copy the new one from the Connect page in Artifact Buckets.\n",
                             status_code=410, headers={"Cache-Control": "no-store"})


@router.get("/claude/marketplace.json")
def marketplace() -> JSONResponse:
    blob, sha, version = bundle()
    body = {
        "name": MARKETPLACE,
        "owner": {"name": "Artifact Buckets"},
        "metadata": {"description": f"Claude Code plugin for the Artifact Buckets server at {config.settings.base_url}"},
        "plugins": [{
            "name": PLUGIN,
            "version": version,
            "description": "Save what Claude Code makes into Artifact Buckets, and find, organize and share it.",
            "source": {"source": "archive", "url": f"{config.settings.base_url}/claude/{zip_name(version)}", "sha256": sha},
        }],
    }
    return JSONResponse(body, headers={"Cache-Control": "no-cache"})


@router.get("/claude/managed-settings.json")
def managed() -> JSONResponse:
    return JSONResponse(managed_settings(), headers={"Cache-Control": "no-cache"})


@router.get("/claude/ca.crt")
def ca(request: Request) -> Response:
    # Not over plain http either: nothing needs it there now (the connect script reads the certificate from the
    # TLS handshake), and an install upgraded once by an older CLI still routes it from http to here.
    refused = _plain_http(request)
    if refused:
        return refused
    c = _ca()
    if c is None:
        return JSONResponse({"error": "not_found", "message": "This server uses a public certificate"}, status_code=404)
    return Response(c[0], media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": 'attachment; filename="artifact-buckets-ca.crt"'})


@router.get("/claude/install.ps1")
def install_ps1(request: Request) -> Response:
    return _plain_http(request) or PlainTextResponse(_script(PS1), headers={"Cache-Control": "no-cache"})


@router.get("/claude/setup.md")
def setup_md(request: Request) -> Response:
    return _plain_http(request) or PlainTextResponse(_setup_md(), media_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-cache"})


def _setup_md() -> str:
    c = _ca()
    b = install_base()
    base = config.settings.base_url
    hostport = base.split("://", 1)[1].split("/", 1)[0]
    host, port = (hostport.rsplit(":", 1) + ["443"])[:2] if ":" in hostport else (hostport, "443")
    sync_sha = _file_sha(os.path.join(plugin_dir(), "sync", "sync.ps1")).upper()
    mcp = f"plugin:{PLUGIN}:{SERVER}"
    out = [f"""# Connect Claude Code to Artifact Buckets

These steps are written for Claude Code, run on the person's own computer. Artifact Buckets is the team file
server at {base}. When this is done, Claude Code can save files to it and find, open and share them, and
(if the person wants) the files Claude already made here are copied to their folders.

Keep it light for the person: say in a sentence or two what you're about to do, then do it. Every step is safe
to repeat. The person makes one choice, on one page in their browser; don't ask them questions in the terminal
that the page already asks. If they told you up front to keep some folders out (a client's work, say), remind
them to untick those on that page.

{_use_script(b, c)}
Then confirm `claude mcp list` shows `plugin:{PLUGIN}:{SERVER}` as Connected, and tell the person what happened
(the script prints it). Only if the script can't run here (for example, scripts are blocked), do the numbered
steps below by hand; they are exactly what the script does. To remove everything later, see the last section.
"""]
    n = 1
    if c:
        out.append(f"""## {n}. Check this server's certificate and point Claude Code at it

This server uses its own certificate: a self-signed server certificate, not a certificate authority. Its Basic
Constraints say CA:FALSE and it names only this server (`{host}` and its IP addresses), so it can vouch for
this one server and nothing else. Nothing is added to the system's or the browser's trust store.

- Get the certificate the server presents to `~/.artifact-buckets/server.crt` (on Windows
  `%USERPROFILE%\\.artifact-buckets\\server.crt`): `openssl s_client -connect {host}:{port} </dev/null | openssl x509 > <path>`,
  or {base}/claude/ca.crt downloaded with certificate checks off (`curl -k`). The fingerprint check below is what
  makes either safe.
- Its SHA-256 fingerprint (of the DER bytes) must be `{c[1]}`, the value the person gave you from the Connect page.
- It must not be a CA, and its subject alternative names must be only `{host}` and IP addresses. On Windows:
  `$c = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 <path>; $c.Extensions | % {{ $_.Format($false) }}`;
  elsewhere `openssl x509 -in <path> -noout -text`.
- If any check fails, stop and tell the person. Change nothing.
- Claude Code reads extra certificates from `NODE_EXTRA_CA_CERTS` when it starts. Set it for the person's
  account to the file's full path (Windows: `[Environment]::SetEnvironmentVariable('NODE_EXTRA_CA_CERTS', '<path>', 'User')`;
  macOS and Linux: the line `export NODE_EXTRA_CA_CERTS="<path>"  # Artifact Buckets server certificate` in
  `~/.profile`, plus `~/.zshrc` on macOS and `~/.bashrc` if it exists). If it's already set to another file,
  don't overwrite it: tell the person. Also set it in the environment of the commands below.

The browser will warn once about this certificate when the page in step {n + 2} opens; that's expected.
""")
        n += 1
    out.append(f"""## {n}. Install the plugin

```
claude plugin marketplace add {marketplace_url()}
claude plugin install {PLUGIN}@{MARKETPLACE}
```

If the marketplace is already there, run `claude plugin marketplace update {MARKETPLACE}` instead of adding it.
The plugin has an MCP server entry pointing at {base}/mcp, three skills (`buckets`, `buckets-apps`, `buckets-admin`), two
commands (`/artifact-buckets:buckets-setup`, `/artifact-buckets:buckets-open`) and one background hook. The hook runs the plugin's sync script
(`sync/sync.sh` or `sync/sync.ps1`) when a session starts and after each reply; until this computer is
connected with syncing on, it exits straight away and does nothing.

## {n + 1}. Check whether it's already connected

If `claude mcp list` already shows `{mcp}` as Connected, skip to the last step, unless the person asked to
turn on syncing (or sync again): then do the "Connect this computer" step and the copy step, and skip signing in.

## {n + 2}. Connect this computer (one page in the browser)

1. Save the sync script to `~/.artifact-buckets/` (on Windows `%USERPROFILE%\\.artifact-buckets\\`).
   Windows: download {b}/claude/sync.ps1; its SHA-256 must be `{sync_sha}` (otherwise delete it and stop){' (the hash check is what makes this download safe, so certificate checks can be off for it)' if c else ''}.
   macOS and Linux: download {base}/claude/sync.sh{' with `curl --cacert ~/.artifact-buckets/server.crt`' if c else ''}.
   It's the same script the plugin ships.
2. Run it with `link {base}` (Windows:
   `powershell -NoProfile -ExecutionPolicy Bypass -File "$HOME\\.artifact-buckets\\sync.ps1" link {base}`;
   macOS and Linux: `sh ~/.artifact-buckets/sync.sh link {base}`). It first looks through Claude Code's history
   for files Claude made here that aren't in git (this can take a minute the first time), then opens a page in
   the browser and waits, up to ten minutes. Run it with a ten-minute timeout or in the background.
3. Tell the person what the page shows: the folders Claude's files would be copied from, each with a tick
   box. They untick anything that shouldn't leave this computer and press **Connect and copy**, or
   **Connect without syncing** to only connect Claude Code. Files kept in git, secrets (`.env`, keys,
   certificates, anything named secret or credential), build folders and hidden folders are always left out,
   and the computer can only ever add files to the person's own `projects` and `inbox` folders.
4. The command prints "Connected" when they press it, or stops if they decline (then stop too).

## {n + 3}. Sign in

Run `claude mcp login {mcp}`. Because the person just connected this computer in the same browser, it goes
through without another click. (If it shows a sign-in or Connect page anyway, they press Connect.)
It only finishes in a terminal, so from your shell tool give it one:

- Linux: `script -qec "claude mcp login {mcp}" /dev/null </dev/null`
- macOS: `script -q /dev/null claude mcp login {mcp} </dev/null`
- Windows (PowerShell): `Start-Process powershell -ArgumentList '-NoProfile','-Command',"claude mcp login '{mcp}'" -Wait`
  (a console window opens and closes by itself)

Don't go by its exit code (it can end with 130 after signing in fine); check `claude mcp list` instead.

`claude mcp list` should now show `{mcp}` as Connected. If it doesn't, ask the person to open a new Claude
Code window within ten minutes, type `/mcp`, choose artifact-buckets and then Authenticate.

## {n + 4}. Copy the existing files

If `~/.artifact-buckets/sync.conf` has a `mode=sync` line (they chose to sync), run the script with `run`.
It copies the folders they kept and prints what it copied. From now on the plugin's hook copies new and
changed files after each reply. The person can pause it with `off`, resume with `on`, or turn the computer
off under Connect Claude Code in the web app.

Tell the person it's done and where their files went (their folders are at {base}), and that a new Claude Code
window (or `/reload-plugins` in this one) picks up the plugin. Something to try: "save this to my buckets".

## Removing Artifact Buckets from this computer

Only when the person asks. Files already on the server stay there.

{_use_removal(b, c)} Then check: `claude plugin list` no longer
shows `{PLUGIN}`, `~/.artifact-buckets` is gone, and `NODE_EXTRA_CA_CERTS` no longer points into it. Tell the
person to close open Claude Code windows. Only if the script can't run, do these steps by hand:

1. If `~/.artifact-buckets/sync.ps1` or `sync.sh` exists, run it with `unlink`. That ends this computer's sync
   and its Claude Code sign-in on the server. Then `claude mcp logout plugin:{PLUGIN}:{SERVER}`.
2. `claude plugin uninstall {PLUGIN}@{MARKETPLACE}`, then `claude plugin marketplace remove {MARKETPLACE}`, then delete the leftover folder
   `~/.claude/plugins/cache/{MARKETPLACE}`.
3. Remove `NODE_EXTRA_CA_CERTS` if it points at `.artifact-buckets/server.crt`, and the
   `# Artifact Buckets server certificate` line from shell profiles. Older versions of setup also added the
   certificate to the person's own trust list (Windows `Cert:\\CurrentUser\\Root`, the macOS login keychain);
   remove only a certificate whose SHA-256 fingerprint is {('`' + c[1] + '`') if c else 'this server certificate'}'s.
4. Delete `~/.artifact-buckets`.
""")
    return "\n".join(out)


def _use_script(b: str, c: tuple[bytes, str] | None) -> str:
    if c:
        cu = config.settings.connect_url
        return f"""**Use the connect script.** This server has its own certificate, so setup starts from a script on GitHub
({cu}/connect.sh, or connect.ps1 on Windows) that checks the certificate's fingerprint before trusting the
server, then runs the server's own setup script over that checked connection. It does every step below,
checks each one, and asks nothing in the terminal; it's short, so read it before running it. Save it outside
`~/.artifact-buckets` and run it with a ten-minute timeout (the person presses Connect in the browser while it waits):

- Windows: `powershell -NoProfile -ExecutionPolicy Bypass -File <path to connect.ps1> {config.settings.base_url} {c[1]}`
- macOS and Linux: `sh <path to connect.sh> {config.settings.base_url} {c[1]}`
"""
    return f"""**Use the setup script.** It does every step below, checks each one, and asks nothing in the terminal; it's
short, so read it before running it. Save it to `~/.artifact-buckets/` and run it with a ten-minute timeout
(the person presses Connect in the browser while it waits):

- Windows: download {b}/claude/install.ps1, then
  `powershell -NoProfile -ExecutionPolicy Bypass -File "$HOME\\.artifact-buckets\\install.ps1"`
- macOS and Linux: download {b}/claude/install.sh, then `sh ~/.artifact-buckets/install.sh`
"""


def _use_removal(b: str, c: tuple[bytes, str] | None) -> str:
    if c:
        cu = config.settings.connect_url
        return f"""**Use the connect script**, the same way as setup, with `remove` added after the fingerprint: download
{cu}/connect.ps1 (Windows, run with `powershell -NoProfile -ExecutionPolicy Bypass -File <path> {config.settings.base_url} {c[1]} remove`)
or {cu}/connect.sh (`sh <path> {config.settings.base_url} {c[1]} remove`), read it, and run it. Save it outside
`~/.artifact-buckets`, which it deletes."""
    return f"""**Use the removal script**, the same way as setup: download {b}/claude/uninstall.ps1 (Windows, run with
`powershell -NoProfile -ExecutionPolicy Bypass -File <path>`) or {b}/claude/uninstall.sh (`sh <path>`), read it,
and run it. Save it outside `~/.artifact-buckets`, which it deletes."""


@router.get("/claude/uninstall.ps1")
def uninstall_ps1(request: Request) -> Response:
    return _plain_http(request) or PlainTextResponse(_script(UNINSTALL_PS1), headers={"Cache-Control": "no-cache"})


@router.get("/claude/uninstall.sh")
def uninstall_sh(request: Request) -> Response:
    return _plain_http(request) or PlainTextResponse(_script(UNINSTALL_SH), headers={"Cache-Control": "no-cache"})


@router.get("/claude/install.sh")
def install_sh(request: Request) -> Response:
    return _plain_http(request) or PlainTextResponse(_script(SH), headers={"Cache-Control": "no-cache"})


@router.get("/claude/sync.ps1")
def sync_ps1(request: Request) -> Response:
    return _plain_http(request) or _sync_script("sync.ps1")


@router.get("/claude/sync.sh")
def sync_sh(request: Request) -> Response:
    return _plain_http(request) or _sync_script("sync.sh")


def _sync_script(name: str) -> Response:
    """The sync script from the plugin, for setup to save in ~/.artifact-buckets before the plugin is in use."""
    path = os.path.join(plugin_dir(), "sync", name)
    if not os.path.isfile(path):
        return JSONResponse({"error": "not_found", "message": "Not found"}, status_code=404)
    with open(path, "rb") as f:
        data = f.read()
    return Response(data, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-cache"})


@router.get("/claude/{name}")
def plugin_zip(name: str) -> Response:
    blob, sha, version = bundle()
    if name != zip_name(version):
        return JSONResponse({"error": "not_found", "message": "Not found"}, status_code=404)
    return Response(blob, media_type="application/zip", headers={"Cache-Control": "public, max-age=300", "ETag": f'"{sha}"'})


def _file_sha(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def _script(template: str) -> str:
    c = _ca()
    vals = {
        "SERVER": config.settings.base_url,
        "MARKETPLACE_URL": marketplace_url(),
        "MARKETPLACE": MARKETPLACE,
        "PLUGIN": f"{PLUGIN}@{MARKETPLACE}",
        "MCP_NAME": f"plugin:{PLUGIN}:{SERVER}",
        "CA_SHA": c[1] if c else "",
        "INSTALL_BASE": install_base(),
        "REMOVE_WINDOWS": setup_info()["uninstall_windows"],
        "REMOVE_UNIX": setup_info()["uninstall_unix"],
        "PLUGIN_RE": re.escape(f"{PLUGIN}@{MARKETPLACE}"),
        "SYNC_PS1_SHA": _file_sha(os.path.join(plugin_dir(), "sync", "sync.ps1")).upper(),
    }
    for k, v in vals.items():
        template = template.replace("{{" + k + "}}", v.replace("'", ""))
    return template


PS1 = r"""# Artifact Buckets: connect Claude Code on this computer. Safe to run again.
# Works in Windows PowerShell 5.1 and PowerShell 7. Asks nothing in the terminal: the one choice (which of
# Claude's existing files to copy) is made on a page in the browser.
$Server = '{{SERVER}}'
$CaSha = '{{CA_SHA}}'

function Step($m) { Write-Host "  $m" }
function Stop-Setup($m) { Write-Host ""; Write-Host "  $m" -ForegroundColor Yellow; Write-Host "" }

Write-Host ""
Write-Host "  Artifact Buckets" -ForegroundColor White
Write-Host "  Connecting Claude Code to $Server" -ForegroundColor DarkGray
Write-Host ""

if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
  Stop-Setup "Claude Code isn't installed yet. Install it first (irm https://claude.ai/install.ps1 | iex), then run this again."; return
}
$dir = Join-Path $HOME '.artifact-buckets'
New-Item -ItemType Directory -Force -Path $dir | Out-Null

if ($CaSha) {
  # Only for a server with its own (self-signed) certificate. The connect script (from the Connect page) has
  # already checked it against the fingerprint and saved it, and it runs this script in its own scope, with
  # Get-AbHttps for downloads pinned to that certificate. Claude Code is told about it through
  # NODE_EXTRA_CA_CERTS; nothing goes into the Windows certificate store, so Windows asks nothing.
  $ca = Join-Path $dir 'server.crt'
  if (-not (Get-Command Get-AbHttps -ErrorAction SilentlyContinue) -or -not (Test-Path -LiteralPath $ca)) {
    Stop-Setup "This server has its own certificate. Use the setup line from the Connect page: it checks the certificate first."; return
  }
  try {
    $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $ca
    $sha = [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($cert.RawData)).Replace('-', '')
    if ($sha -ne $CaSha) { Stop-Setup "The server's certificate didn't match what was expected. Nothing was changed."; return }
    $cur = [Environment]::GetEnvironmentVariable('NODE_EXTRA_CA_CERTS', 'User')
    if ($cur -and $cur -ne $ca) { Stop-Setup "NODE_EXTRA_CA_CERTS is already set to $cur. Add this server's certificate ($ca) to that file, then run this again."; return }
    [Environment]::SetEnvironmentVariable('NODE_EXTRA_CA_CERTS', $ca, 'User')
    $env:NODE_EXTRA_CA_CERTS = $ca
  } catch { Stop-Setup "Couldn't set up the server's certificate: $($_.Exception.Message)"; return }
  Step "Server certificate checked"
}

# The plugin's source is this server. One left from a different server (a computer moved to a new server) is
# replaced, so the plugin, its connection and its skills all point here.
$known = (claude plugin marketplace list 2>&1 | Out-String)
if ($known -match '{{MARKETPLACE}}' -and $known.Contains('{{MARKETPLACE_URL}}')) { claude plugin marketplace update {{MARKETPLACE}} 2>&1 | Out-Null }
else {
  if ($known -match '{{MARKETPLACE}}') { claude plugin marketplace remove {{MARKETPLACE}} 2>&1 | Out-Null }
  claude plugin marketplace add '{{MARKETPLACE_URL}}' 2>&1 | Out-Null
}
if ($LASTEXITCODE -ne 0) { Stop-Setup "Couldn't reach $Server from Claude Code. Check the address opens in your browser, then run this again."; return }
claude plugin install {{PLUGIN}} 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-Setup "Couldn't install the plugin. Run: claude plugin install {{PLUGIN}}  to see why."; return }
Step "Plugin installed"

$sync = Join-Path $dir 'sync.ps1'
$ps = Join-Path $PSHOME 'powershell.exe'; if (-not (Test-Path $ps)) { $ps = 'powershell.exe' }
function Sync-Do { & $ps -NoProfile -ExecutionPolicy Bypass -File $sync @args }
# From the server (over the pinned connection when it has its own certificate), checked against the
# fingerprint this script carries.
try {
  if ($CaSha) { [IO.File]::WriteAllBytes($sync, (Get-AbHttps "$Server/claude/sync.ps1" $CaSha)) }
  else { Invoke-WebRequest -UseBasicParsing -Uri '{{INSTALL_BASE}}/claude/sync.ps1' -OutFile $sync -ErrorAction Stop }
} catch { Stop-Setup "Couldn't download the sync script from $Server ($($_.Exception.Message))."; return }
if ((Get-FileHash -LiteralPath $sync -Algorithm SHA256).Hash -ne '{{SYNC_PS1_SHA}}') {
  Remove-Item -LiteralPath $sync -Force; Stop-Setup "The sync script didn't match what was expected. Nothing was changed."; return
}

$status = (claude mcp list 2>&1 | Out-String)
if ($status -match ([regex]::Escape('{{MCP_NAME}}') + '[^\r\n]*Connected')) { Step "Already connected" }
else {
  # One page in the browser: connect this computer, and pick which of Claude's files to bring in.
  Sync-Do link $Server
  if ($LASTEXITCODE -ne 0) { Stop-Setup "Not connected. Run this again when you're ready."; return }
  # The page just approved this computer, so Claude Code's sign-in goes through without another click.
  Step "Finishing sign-in..."
  # Claude Code's sign-in needs a real console. Run here when this window is one; otherwise (say, when
  # Claude Code itself runs this script) in a console window of its own that closes when it's done.
  # Its exit code isn't reliable (it can end with 130 after a good sign-in), so ask Claude Code afterwards.
  if (-not [Console]::IsInputRedirected -and -not [Console]::IsOutputRedirected) {
    claude mcp login '{{MCP_NAME}}'
  } else {
    # claude.exe (native) or claude.cmd (npm); never claude.ps1, which Start-Process would open as a document.
    $exe = (Get-Command claude -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if ($exe) { $argv = @('mcp', 'login', '{{MCP_NAME}}') }
    else { $exe = $ps; $argv = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', "claude mcp login '{{MCP_NAME}}'") }
    try { Start-Process -FilePath $exe -ArgumentList $argv -Wait -ErrorAction Stop } catch { }
  }
  $signed = (claude mcp list 2>&1 | Out-String) -match ([regex]::Escape('{{MCP_NAME}}') + '[^\r\n]*Connected')
  if ($signed) { Step "Signed in" }
  # The link is made either way, so the first copy runs even when the sign-in still needs finishing.
  $conf = Join-Path $dir 'sync.conf'
  if ((Test-Path $conf) -and ((Get-Content -Raw $conf) -match '(?m)^mode=sync')) { Write-Host ""; Sync-Do run }
  if (-not $signed) { Stop-Setup "Sign-in didn't finish. Open a new terminal, start Claude Code, run /mcp, choose artifact-buckets, then Authenticate."; return }
}

Write-Host ""
Write-Host "  Done. Claude Code can now save to Artifact Buckets." -ForegroundColor Green
Write-Host "  Open a new Claude Code window and try: save this to my buckets" -ForegroundColor DarkGray
Write-Host '  To remove it later: {{REMOVE_WINDOWS}}' -ForegroundColor DarkGray
Write-Host ""
"""


SH = r"""#!/bin/sh
# Artifact Buckets: connect Claude Code on this computer. Safe to run again.
# Asks nothing in the terminal: the one choice (which of Claude's existing files to copy) is made in the browser.
set -eu
SERVER='{{SERVER}}'
CA_SHA='{{CA_SHA}}'

say() { printf '  %s\n' "$1"; }
quit() { printf '\n  %s\n\n' "$1" >&2; exit 1; }

connected() { claude mcp list 2>/dev/null | grep -F '{{MCP_NAME}}' | grep -q Connected; }

# Claude Code's sign-in only finishes in a terminal. Use this one when there is one (curl | sh from a
# terminal); otherwise (say, when Claude Code itself runs this) give it a pseudo-terminal of its own.
# Without a terminal the sign-in can only finish through a browser on this computer. With no desktop to open one
# (an SSH session, a server), don't wait on it: say how to finish instead. Either way, give up after three minutes.
signin() {
  if (: </dev/tty) 2>/dev/null; then   # in a subshell: a failed redirect would end this script
    claude mcp login '{{MCP_NAME}}' </dev/tty >/dev/tty 2>&1
  elif [ "$(uname)" = Darwin ]; then
    script -q /dev/null claude mcp login '{{MCP_NAME}}' </dev/null >/dev/null 2>&1 &
    waitfor $!
  elif [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}${BROWSER:-}" ]; then
    return 1
  elif command -v script >/dev/null 2>&1; then
    script -qec "claude mcp login '{{MCP_NAME}}'" /dev/null </dev/null >/dev/null 2>&1 &
    waitfor $!
  else
    return 1
  fi
}
waitfor() { # waitfor PID: up to 180 s, then stop it
  _i=0
  while kill -0 "$1" 2>/dev/null; do
    _i=$((_i + 1)); [ $_i -le 180 ] || { kill "$1" 2>/dev/null; pkill -P "$1" 2>/dev/null; return 1; }
    sleep 1
  done
}

printf '\n  Artifact Buckets\n  Connecting Claude Code to %s\n\n' "$SERVER"
command -v claude >/dev/null 2>&1 || quit "Claude Code isn't installed yet. Install it first (curl -fsSL https://claude.ai/install.sh | bash), then run this again."
dir="$HOME/.artifact-buckets"; mkdir -p "$dir"
CURL_CA=

if [ -n "$CA_SHA" ]; then
  # Only for a server with its own (self-signed) certificate. The connect script (from the Connect page) has
  # already checked it against the fingerprint and saved it; this checks it again. Claude Code reads
  # NODE_EXTRA_CA_CERTS only at startup, so it goes in the shell profile (a settings.json env entry comes too
  # late for TLS). Nothing is added to the system or keychain trust store, so nothing asks for a password.
  ca="$dir/server.crt"
  [ -f "$ca" ] || quit "This server has its own certificate. Use the setup line from the Connect page: it checks the certificate first."
  sha=$(openssl x509 -in "$ca" -noout -fingerprint -sha256 2>/dev/null | sed 's/.*=//' | tr -d ':' | tr a-f A-F)
  [ "$sha" = "$CA_SHA" ] || quit "The server's certificate didn't match what was expected. Nothing was changed."
  if [ -n "${NODE_EXTRA_CA_CERTS:-}" ] && [ "$NODE_EXTRA_CA_CERTS" != "$ca" ]; then
    quit "NODE_EXTRA_CA_CERTS is already set to $NODE_EXTRA_CA_CERTS. Add this server's certificate ($ca) to that file, then run this again."
  fi
  line="export NODE_EXTRA_CA_CERTS=\"$ca\"  # Artifact Buckets server certificate"
  for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zshrc"; do
    [ -f "$rc" ] || [ "$rc" = "$HOME/.profile" ] || { [ "$rc" = "$HOME/.zshrc" ] && [ "$(uname)" = Darwin ]; } || continue
    if ! grep -qsE "Artifact Buckets (lab|server) certificate" "$rc"; then
      # Start on a new line if the file doesn't end with one; add nothing else, so removing it leaves no trace.
      [ ! -s "$rc" ] || [ -z "$(tail -c 1 "$rc")" ] || printf '\n' >> "$rc"
      [ -e "$rc" ] || printf '%s\n' "$rc" >> "$dir/created-profiles"   # so removing it can delete only what it made
      printf '%s\n' "$line" >> "$rc"
    fi
  done
  export NODE_EXTRA_CA_CERTS="$ca"
  CURL_CA="--cacert $ca --capath /dev/null"   # only this certificate, not the system's authorities too
  say "Server certificate checked"
fi

# The plugin's source is this server. One left from a different server (a computer moved to a new server) is
# replaced, so the plugin, its connection and its skills all point here.
known=$(claude plugin marketplace list 2>/dev/null || true)
if printf '%s' "$known" | grep -q '{{MARKETPLACE}}' && printf '%s' "$known" | grep -qF '{{MARKETPLACE_URL}}'; then
  claude plugin marketplace update {{MARKETPLACE}} >/dev/null 2>&1 || quit "Couldn't reach $SERVER from Claude Code."
else
  if printf '%s' "$known" | grep -q '{{MARKETPLACE}}'; then claude plugin marketplace remove {{MARKETPLACE}} >/dev/null 2>&1 || true; fi
  claude plugin marketplace add '{{MARKETPLACE_URL}}' >/dev/null 2>&1 || quit "Couldn't reach $SERVER from Claude Code. Check the address opens in your browser, then run this again."
fi
claude plugin install {{PLUGIN}} >/dev/null 2>&1 || quit "Couldn't install the plugin. Run: claude plugin install {{PLUGIN}}  to see why."
say "Plugin installed"

sync="$dir/sync.sh"
# shellcheck disable=SC2086
curl -fsSL $CURL_CA "$SERVER/claude/sync.sh" -o "$sync" || quit "Couldn't download the sync script from $SERVER."

if connected; then
  say "Already connected"
else
  # One page in the browser: connect this computer, and pick which of Claude's files to bring in.
  sh "$sync" link "$SERVER" </dev/null || quit "Not connected. Run this again when you're ready."
  # The page just approved this computer, so Claude Code's sign-in goes through without another click.
  say "Finishing sign-in..."
  signin || true   # its exit code isn't reliable (130 after a good sign-in), so ask Claude Code instead
  if connected; then say "Signed in"; fi
  # The link is made either way, so the first copy runs even when the sign-in still needs finishing.
  if grep -qs '^mode=sync' "$dir/sync.conf"; then printf '\n'; sh "$sync" run || true; fi
  connected || quit "Sign-in didn't finish. Open a new terminal, start Claude Code, run /mcp, choose artifact-buckets, then Authenticate."
fi

printf '\n  Done. Claude Code can now save to Artifact Buckets.\n  Open a new terminal, start Claude Code and try: save this to my buckets\n'
printf '  To remove it later: %s\n\n' '{{REMOVE_UNIX}}'
"""


UNINSTALL_PS1 = r"""# Artifact Buckets: remove it from Claude Code on this computer. Safe to run again.
# Files already saved to the server stay there.
$Server = '{{SERVER}}'
$CaSha = '{{CA_SHA}}'
function Step($m) { Write-Host "  $m" }

Write-Host ""
Write-Host "  Artifact Buckets" -ForegroundColor White
Write-Host "  Removing it from Claude Code on this computer" -ForegroundColor DarkGray
Write-Host ""
$dir = Join-Path $HOME '.artifact-buckets'
$sync = Join-Path $dir 'sync.ps1'
$ps = Join-Path $PSHOME 'powershell.exe'; if (-not (Test-Path $ps)) { $ps = 'powershell.exe' }

# 1. End this computer's sync link and sign-in on the server (while the certificate is still here).
if (Test-Path -LiteralPath $sync) { & $ps -NoProfile -ExecutionPolicy Bypass -File $sync unlink }

# 2. The plugin (its MCP connection, skills and sync hook) and the marketplace it came from.
if (Get-Command claude -ErrorAction SilentlyContinue) {
  claude mcp logout '{{MCP_NAME}}' 2>&1 | Out-Null   # the sign-in Claude Code keeps on this computer
  $list = (claude plugin list 2>&1 | Out-String)
  if ($list -match '{{PLUGIN_RE}}') { claude plugin uninstall {{PLUGIN}} 2>&1 | Out-Null; Step "Plugin removed" }
  $known = (claude plugin marketplace list 2>&1 | Out-String)
  if ($known -match '{{MARKETPLACE}}') { claude plugin marketplace remove {{MARKETPLACE}} 2>&1 | Out-Null; Step "Plugin source removed" }
}
Remove-Item -Recurse -Force (Join-Path $HOME '.claude\plugins\cache\{{MARKETPLACE}}') -ErrorAction SilentlyContinue   # the plugin's leftover download

# 3. The server certificate: the NODE_EXTRA_CA_CERTS setting if it points here, and (from older versions of
#    setup) the copy in your own Windows trust list, matched by fingerprint so nothing else is touched.
$ca = Join-Path $dir 'server.crt'
if ([Environment]::GetEnvironmentVariable('NODE_EXTRA_CA_CERTS', 'User') -eq $ca) {
  [Environment]::SetEnvironmentVariable('NODE_EXTRA_CA_CERTS', $null, 'User'); Step "Certificate setting removed"
}
$shas = @($CaSha)
if (Test-Path -LiteralPath $ca) {
  try { $c = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $ca
        $shas += [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($c.RawData)).Replace('-', '') } catch { }
}
foreach ($c in @(Get-ChildItem Cert:\CurrentUser\Root -ErrorAction SilentlyContinue)) {
  $h = [BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($c.RawData)).Replace('-', '')
  if ($shas -contains $h) {
    Step "Removing the certificate from your trusted list. Windows will ask you to confirm: choose Yes."
    Step "(The box can open behind this window. If nothing shows, press Alt+Tab.)"
    try { Remove-Item -LiteralPath "Cert:\CurrentUser\Root\$($c.Thumbprint)" -ErrorAction Stop; Step "Certificate removed" } catch { Step "Left the certificate in place ($($_.Exception.Message))" }
  }
}

# 4. Its own folder: the sync script, its settings and what it remembers.
if (Test-Path -LiteralPath $dir) {
  Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
  if (Test-Path -LiteralPath $dir) { Step "Couldn't remove all of $dir (a file may be open). Delete it when nothing is using it." }
  else { Step "Removed $dir" }
}

Write-Host ""
Write-Host "  Done. Artifact Buckets is removed from this computer." -ForegroundColor Green
Write-Host "  Your files on $Server are still there. Close open Claude Code windows to finish." -ForegroundColor DarkGray
Write-Host ""
"""


UNINSTALL_SH = r"""#!/bin/sh
# Artifact Buckets: remove it from Claude Code on this computer. Safe to run again.
# Files already saved to the server stay there.
set -u
SERVER='{{SERVER}}'
CA_SHA='{{CA_SHA}}'
say() { printf '  %s\n' "$1"; }
printf '\n  Artifact Buckets\n  Removing it from Claude Code on this computer\n\n'
dir="$HOME/.artifact-buckets"

# 1. End this computer's sync link and sign-in on the server (while the certificate is still here).
[ -f "$dir/sync.sh" ] && sh "$dir/sync.sh" unlink

# 2. The plugin (its MCP connection, skills and sync hook) and the marketplace it came from.
if command -v claude >/dev/null 2>&1; then
  claude mcp logout '{{MCP_NAME}}' </dev/null >/dev/null 2>&1 || true   # the sign-in Claude Code keeps here
  if claude plugin list 2>/dev/null | grep -qE '{{PLUGIN_RE}}'; then claude plugin uninstall {{PLUGIN}} >/dev/null 2>&1 && say "Plugin removed"; fi
  if claude plugin marketplace list 2>/dev/null | grep -q '{{MARKETPLACE}}'; then
    claude plugin marketplace remove {{MARKETPLACE}} >/dev/null 2>&1 && say "Plugin source removed"; fi
fi
rm -rf "$HOME/.claude/plugins/cache/{{MARKETPLACE}}"   # the plugin's leftover download

# 3. The certificate line setup added to the shell profile, and (from older versions of setup on macOS) the
#    keychain entry, matched by fingerprint so nothing else is touched.
for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.zshrc"; do
  if grep -qsE "Artifact Buckets (lab|server) certificate" "$rc"; then
    sed -i.ab-bak -E '/Artifact Buckets (lab|server) certificate/d' "$rc" && rm -f "$rc.ab-bak" && say "Removed the certificate line from $rc"
    # Delete the file only if setup created it just for that line and nothing else was added since.
    if [ ! -s "$rc" ] && grep -qsxF "$rc" "$dir/created-profiles"; then rm -f "$rc"; fi
  fi
done
if [ "$(uname)" = Darwin ] && [ -n "$CA_SHA" ]; then
  sha1=$(security find-certificate -a -Z "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null | awk '/SHA-256 hash:/{s=$3} /SHA-1 hash:/{h=$3} /^keychain:/{ if (s == "'"$CA_SHA"'") print h; s="" } END { if (s == "'"$CA_SHA"'") print h }' | head -n 1)
  if [ -n "$sha1" ]; then security delete-certificate -Z "$sha1" "$HOME/Library/Keychains/login.keychain-db" >/dev/null 2>&1 && say "Removed the certificate from your keychain"; fi
fi

# 4. Its own folder: the sync script, its settings and what it remembers.
if [ -d "$dir" ]; then rm -rf "$dir" && say "Removed $dir" || say "Couldn't remove all of $dir."; fi

printf '\n  Done. Artifact Buckets is removed from this computer.\n  Your files on %s are still there. Open a new terminal to finish.\n\n' "$SERVER"
"""
