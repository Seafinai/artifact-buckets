<script>
  import { api, ApiError } from '../lib/api.js';
  import { session } from '../lib/session.svelte.js';
  import { route } from '../lib/router.svelte.js';
  import { toast, fail } from '../lib/toast.svelte.js';
  import Icon from '../lib/Icon.svelte';
  import AppTile from '../lib/AppTile.svelte';
  import Modal from '../lib/Modal.svelte';
  import Copy from '../lib/Copy.svelte';
  import ShareDialog from '../lib/ShareDialog.svelte';

  const path = route.query.get('path') || '';
  const RANK = { viewer: 1, editor: 2, owner: 3 };
  const standalone = matchMedia('(display-mode: standalone), (display-mode: window-controls-overlay)').matches;

  let app = $state(null);
  let error = $state('');
  let frame = $state();
  let menu = $state(false);
  let dialog = $state(null);   // 'share' | 'install' | 'claude'
  let installEvt = $state(null);
  let installed = $state(false);
  let rev = 0;

  async function load() {
    try {
      app = await api.get('/api/apps/open', { path });
      rev = 0;
      document.title = app.title;
    } catch (e) {
      error = e.status === 404 ? 'This app doesn’t exist, or you don’t have access to it.' : e.message;
    }
  }
  load();

  // A manifest per app, so the browser can install it as its own app.
  $effect(() => {
    if (!app) return;
    const link = document.createElement('link');
    link.rel = 'manifest';
    link.crossOrigin = 'use-credentials';
    link.href = `/api/apps/manifest?path=${encodeURIComponent(app.path)}`;
    const theme = document.createElement('meta');
    theme.name = 'theme-color'; theme.content = '#0D0E10';
    document.head.append(link, theme);
    const onPrompt = (e) => { e.preventDefault(); installEvt = e; };
    const onInstalled = () => { installed = true; installEvt = null; toast(`${app.title} is installed. Find it with your other apps.`); };
    window.addEventListener('beforeinstallprompt', onPrompt);
    window.addEventListener('appinstalled', onInstalled);
    return () => {
      link.remove(); theme.remove(); document.title = 'Artifact Buckets';
      window.removeEventListener('beforeinstallprompt', onPrompt);
      window.removeEventListener('appinstalled', onInstalled);
    };
  });

  // ---- the bridge: the app's frame asks, this page checks and answers -------------------------
  // Server errors read "code: message" where the code is the one Claude's runtime uses; plain HTTP errors map here.
  function code(e) {
    if (!(e instanceof ApiError)) return e?.code || 'unavailable';
    const m = /^([a-z_]+): /.exec(e.message || '');
    if (m) return m[1];
    return { 401: 'not_granted', 403: 'not_granted', 404: 'invalid_argument', 409: 'conflict', 413: 'too_large', 429: 'rate_limited', 400: 'invalid_argument', 422: 'invalid_argument' }[e.status] || 'unavailable';
  }
  const message = (e) => (e?.message || 'Request failed').replace(/^[a-z_]+: /, '');
  const enc = encodeURIComponent;
  // Plain data only: the page's own state is reactive proxies, which can't cross into the frame.
  const send = (msg) => frame?.contentWindow?.postMessage(JSON.parse(JSON.stringify({ ab: 1, ...msg })), '*');

  async function handle(op, a) {
    const base = `/api/apps/${app.id}`;
    switch (op) {
      case 'db.get': return api.get(`${base}/doc`, { path: a.path });
      case 'db.list': return api.get(`${base}/docs`, { collection: a.collection });
      case 'db.set': return write(api.put(`${base}/doc`, { path: a.path, data: a.data, if_version: a.if_version ?? null }));
      case 'db.update': return write(api.put(`${base}/doc`, { path: a.path, data: a.data, merge: true }));
      case 'db.delete': return write(api.del(`${base}/doc?path=${enc(a.path)}`));
      case 'downloads.save': {
        const blob = new Blob([a.data]);
        const url = URL.createObjectURL(blob);
        const el = Object.assign(document.createElement('a'), { href: url, download: String(a.filename).replace(/[\\/:*?"<>|]+/g, '_').slice(0, 200) || 'download' });
        document.body.append(el); el.click(); el.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        toast(`${app.title} saved ${el.download}`);
        return { status: 'saved' };
      }
      case 'people': return api.get(`${base}/people`, { ids: (a.ids || []).join(','), q: a.q });
      case 'assets.upload': return api.post(`${base}/assets`, new Blob([a.data], { type: a.type }));
      case 'assets.list': return api.get(`${base}/assets`);
      case 'assets.delete': return api.del(`${base}/assets?ref=${enc(a.ref)}`);
      case 'artifact.publish': {
        const r = await api.post(`${base}/publish`, { html: a.html, base: a.base ?? null });
        app.page = r.page;
        setTimeout(reload, 150); // every open view reloads to the new version, this one too
        return r;
      }
      case 'mcp.tools': return api.get(`${base}/mcp/tools`);
      case 'mcp.describe': return api.get(`${base}/mcp/describe`, { server: a.server, tool: a.tool });
      case 'mcp.call': return api.post(`${base}/mcp/call`, { server: a.server, tool: a.tool, args: a.args || {} });
      case 'sample.limits': return api.get(`${base}/sample/limits`);
      case 'sample': return api.post(`${base}/sample`, a);
      case 'room.sync': return api.post(`${base}/room`, a, { quiet: true });
      case 'tts.speak': return speak(a);
      case 'tts.stop': speechSynthesis.cancel(); send({ ev: 'tts', state: 'idle', reason: 'stopped' }); return null;
      case 'tts.pause': speechSynthesis.pause(); send({ ev: 'tts', state: 'paused' }); return null;
      case 'tts.resume': speechSynthesis.resume(); send({ ev: 'tts', state: 'speaking' }); return null;
      case 'tts.rate': ttsRate = clampRate(a.rate); return null;
      case 'dictation.start': return dictate(a);
      case 'dictation.stop': return stopDictation();
      case 'desktop.install.state': return standalone || installed ? 'installed' : installEvt ? 'available' : 'unavailable';
      case 'desktop.install.request': return requestInstall();
      default: throw new ApiError(400, { message: `Not available here: ${op}` });
    }
  }
  // Read aloud, with the browser's own voices.
  let ttsRate = 1;
  const clampRate = (r) => Math.min(1.5, Math.max(0.7, Number(r) || 1));
  function speak({ lines, replace }) {
    if (!('speechSynthesis' in window)) throw { code: 'unavailable', message: 'This browser can’t read aloud' };
    if (rec) throw { code: 'busy', message: 'Dictation is on' };
    if (replace) speechSynthesis.cancel();
    return new Promise((resolve, reject) => {
      let left = lines.length;
      if (!left) return resolve(null);
      lines.forEach((l, i) => {
        const u = new SpeechSynthesisUtterance(l.text);
        u.rate = clampRate(l.rate || ttsRate);
        if (l.language) u.lang = l.language;
        u.onstart = () => send({ ev: 'tts', state: 'speaking', line: i, id: l.id ?? null });
        u.onend = () => {
          if (--left) return;
          resolve(null);
          if (!speechSynthesis.speaking && !speechSynthesis.pending) send({ ev: 'tts', state: 'idle', reason: 'completed' });
        };
        u.onerror = (e) => { left = -1; reject({ code: e.error === 'interrupted' || e.error === 'canceled' ? 'stopped' : 'upstream_error', message: 'Stopped reading' }); };
        speechSynthesis.speak(u);
      });
    });
  }

  // Dictation, with the browser's own speech recognition (an admin turns it on).
  let rec = null;
  function dictate({ language }) {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR || !app.env?.dictation) throw { code: 'unavailable', message: 'Dictation isn’t available here' };
    if (rec) return null;
    return new Promise((resolve, reject) => {
      const r = rec = new SR();
      r.continuous = true; r.interimResults = true;
      if (language) r.lang = language;
      let reason = 'stopped', started = false;
      send({ ev: 'dictation', kind: 'state', state: 'starting' });
      r.onstart = () => { started = true; send({ ev: 'dictation', kind: 'state', state: 'listening' }); resolve(null); };
      r.onresult = (e) => {
        let partial = '';
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const t = e.results[i][0].transcript;
          if (e.results[i].isFinal) send({ ev: 'dictation', kind: 'final', text: t.trim() });
          else partial += t;
        }
        if (partial) send({ ev: 'dictation', kind: 'partial', text: partial.trim() });
      };
      r.onerror = (e) => {
        reason = e.error === 'not-allowed' || e.error === 'service-not-allowed' ? 'not_granted' : e.error === 'aborted' ? 'viewer_stopped' : e.error === 'no-speech' ? 'stopped' : 'upstream_error';
        if (!started) reject({ code: reason === 'not_granted' ? 'not_granted' : 'unavailable', message: 'Dictation couldn’t start' });
      };
      r.onend = () => { if (rec === r) rec = null; send({ ev: 'dictation', kind: 'state', state: 'idle', reason }); };
      try { r.start(); } catch (e) { rec = null; reject({ code: 'no_gesture', message: 'Start dictation from a click' }); }
    });
  }
  function stopDictation() {
    if (!rec) return null;
    const r = rec;
    return new Promise((resolve) => { const done = r.onend; r.onend = (e) => { done(e); resolve(null); }; send({ ev: 'dictation', kind: 'state', state: 'finishing' }); r.stop(); });
  }

  async function requestInstall() {
    if (standalone || installed) return 'installed';
    if (!installEvt) { dialog = 'install'; return 'unavailable'; }
    installEvt.prompt();
    const r = await installEvt.userChoice.catch(() => null);
    if (r?.outcome === 'accepted') { installEvt = null; return 'installed'; }
    return 'cancelled';
  }

  async function write(p) {
    const r = await p;
    if (r?.rev) { rev = r.rev; send({ ev: 'rev', rev }); }
    return r;
  }

  function onMessage(e) {
    if (!app || !frame || e.source !== frame.contentWindow) return;
    const m = e.data;
    if (!m || m.ab !== 1 || typeof m.op !== 'string') return;
    if (m.op === 'hello') {
      send({ ev: 'hello', info: { me: app.me, role: app.role, capabilities: app.capabilities, config: app.config || {}, page: app.page,
        env: { sample: !!app.env?.sample, tts: 'speechSynthesis' in window, dictation: !!(app.env?.dictation && (window.SpeechRecognition || window.webkitSpeechRecognition)) } } });
      return;
    }
    handle(m.op, m.args || {}).then(
      (result) => send({ id: m.id, ok: true, result }),
      (err) => send({ id: m.id, ok: false, error: { code: code(err), message: message(err), ...(err?.body?.text ? { text: err.body.text } : {}) } }),
    );
  }

  // Changes other people make reach the app within a few seconds: new data, or a newly saved version of the app.
  const watches = $derived(!!app && ['db', 'artifact', 'self'].some((c) => app.capabilities.includes(c)));
  $effect(() => {
    if (!watches) return;
    const t = setInterval(async () => {
      if (document.hidden) return;
      try {
        const r = await api.get(`/api/apps/${app.id}/rev`, null, { quiet: true });
        if (r.page !== app.page) { app.page = r.page; reload(); return; }
        if (r.rev !== rev) { rev = r.rev; send({ ev: 'rev', rev }); }
      } catch { /* offline for a moment */ }
    }, 2500);
    return () => clearInterval(t);
  });
  $effect(() => () => { if ('speechSynthesis' in window) speechSynthesis.cancel(); rec?.abort(); });

  const canEdit = $derived(app && RANK[app.role] >= 2);
  const owner = $derived(app?.role === 'owner');
  const crumb = $derived(app ? app.path.replace(`/users/${session.user.username}`, 'Home').split('/').filter(Boolean).slice(0, -1).join(' / ').replace(/^shared \/ /, '') || 'Home' : '');
  const sharedCount = $derived(app?.shared_with?.length || 0);
  const claudePrompt = $derived(app ? `Open the ${app.title} app from buckets at ${app.path} as a Claude artifact` : '');

  async function install() {
    menu = false;
    if (installEvt) {
      installEvt.prompt();
      const r = await installEvt.userChoice.catch(() => null);
      if (r?.outcome === 'accepted') installEvt = null;
    } else dialog = 'install';
  }
  async function saveData() {
    menu = false;
    try {
      const r = await api.post('/api/apps/save-data', { path: app.path });
      toast(`Saved ${r.documents} ${r.documents === 1 ? 'entry' : 'entries'} into the app’s folder`);
    } catch (e) { fail(e); }
  }
  function reload() { menu = false; const u = app.url; app = { ...app, url: 'about:blank' }; setTimeout(() => (app = { ...app, url: u }), 30); }
</script>

<svelte:window onmessage={onMessage} onclick={(e) => { if (menu && !e.target.closest('.am')) menu = false; }} onkeydown={(e) => { if (e.key === 'Escape') menu = false; }} />

<div class="run" class:solo={standalone}>
  <header class="bar">
    {#if !standalone}
      <a class="btn icon back" href="/apps" aria-label="All apps" title="All apps"><Icon name="back" /></a>
    {/if}
    {#if app}
      <AppTile title={app.title} icon={app.icon} size={30} />
      <div class="ttl">
        <h1>{app.title}</h1>
        <span class="crumb">{crumb}</span>
      </div>
    {:else}
      <div class="ttl"><h1>{error ? 'App not found' : ' '}</h1></div>
    {/if}
    <span class="grow"></span>
    {#if app}
      <span class="people" title={sharedCount ? app.shared_with.map((p) => p.display_name || p.name).join(', ') : 'Only people with access to this folder'}>
        <Icon name={sharedCount ? 'users' : 'lock'} size={14} />{sharedCount ? `Shared with ${sharedCount === 1 ? (app.shared_with[0].display_name || app.shared_with[0].name) : sharedCount + ' people and groups'}` : 'Private'}
      </span>
      {#if owner}<button class="btn sm" onclick={() => (dialog = 'share')}><Icon name="share" size={14} />Share</button>{/if}
      {#if !standalone && !installed}
        <button class="btn sm pri" onclick={install}><Icon name="download" size={14} />Install</button>
      {/if}
      <div class="am">
        <button class="btn icon sm" aria-label="More" aria-haspopup="menu" aria-expanded={menu} onclick={() => (menu = !menu)}><Icon name="more" /></button>
        {#if menu}
          <div class="menu card" role="menu">
            <button role="menuitem" onclick={reload}><Icon name="refresh" size={14} />Reload app</button>
            <a role="menuitem" href={`/files?path=${enc(app.path)}`} target={standalone ? '_blank' : undefined}><Icon name="folder" size={14} />Show its files</a>
            {#if canEdit && app.capabilities.includes('db')}
              <button role="menuitem" onclick={saveData}><Icon name="db" size={14} />Save data into its folder</button>
            {/if}
            <button role="menuitem" onclick={() => { menu = false; dialog = 'claude'; }}><Icon name="sparkle" size={14} />Open in Claude</button>
          </div>
        {/if}
      </div>
    {/if}
  </header>

  <section class="stage" aria-label={app ? app.title : 'App'}>
    {#if error}
      <div class="msg"><p>{error}</p><a class="btn" href="/apps">See your apps</a></div>
    {:else if !app}
      <div class="msg"><span class="spin" aria-label="Loading"></span></div>
    {:else}
      <iframe bind:this={frame} title={app.title} src={app.url} sandbox="allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer" allow="clipboard-write"></iframe>
    {/if}
  </section>
</div>

{#if dialog === 'share' && app}
  <ShareDialog path={app.path} canShare={owner} onclose={() => (dialog = null)} onchange={load} />
{:else if dialog === 'install' && app}
  <Modal title="Install {app.title}" onclose={() => (dialog = null)} width={540}>
    <div class="steps">
      <div class="opt">
        <span class="oi"><Icon name="laptop" size={18} /></span>
        <div>
          <h3>As its own app on this computer</h3>
          <p class="note">It opens in its own window, with its own icon in the dock or Start menu, signed in as you. In Chrome or Edge, choose <b>Install</b> in the address bar (or the menu, then <b>Cast, save and share</b>, then <b>Install page as app</b>). In Safari on a Mac, choose <b>File</b>, then <b>Add to Dock</b>.</p>
          {#if location.protocol !== 'https:' && location.hostname !== 'localhost'}
            <p class="note warn"><Icon name="alert" size={13} />Browsers only install apps from an <span class="mono">https</span> address. Ask your admin to give Artifact Buckets one.</p>
          {/if}
        </div>
      </div>
      <div class="opt">
        <span class="oi"><Icon name="sparkle" size={18} /></span>
        <div>
          <h3>In the Claude desktop app</h3>
          <p class="note">Open it in Claude first (below), then open its link in the Claude desktop app and choose <b>Install as app</b>. That copy lives in Claude, with its own data.</p>
          <button class="btn sm" onclick={() => (dialog = 'claude')}>Open in Claude</button>
        </div>
      </div>
    </div>
  </Modal>
{:else if dialog === 'claude' && app}
  <Modal title="Open {app.title} in Claude" onclose={() => (dialog = null)} width={540}>
    <div class="steps">
      <p class="note" style="margin:0">Paste this into Claude Code. It publishes the app as a new Claude artifact of your own, with a copy of its current data, and gives you the link.</p>
      <Copy text={claudePrompt} label="the prompt" />
      <p class="note" style="margin:0">From there, the Claude desktop app can install it with <b>Install as app</b>. Changes there stay in Claude and don’t come back here. To bring them back, ask Claude Code to save it to buckets again.</p>
    </div>
  </Modal>
{/if}

<style>
  .run { display: flex; flex-direction: column; height: 100vh; height: 100dvh; background: var(--bg); }
  .bar { display: flex; align-items: center; gap: 12px; height: 56px; padding: 0 14px; border-bottom: 1px solid var(--line-soft); background: var(--bg-side); flex: none;
    app-region: drag; }
  .bar :is(button, a, .menu) { app-region: no-drag; }
  .solo .bar { padding-left: max(14px, env(titlebar-area-x, 0px)); height: max(48px, env(titlebar-area-height, 0px)); }
  .back { width: 32px; height: 32px; }
  .ttl { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .ttl h1 { font-size: 14px; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .crumb { font-size: 11.5px; color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .people { display: inline-flex; align-items: center; gap: 7px; font-size: 12px; color: var(--muted); white-space: nowrap; margin-right: 4px; }
  .am { position: relative; }
  .menu { position: absolute; right: 0; top: 38px; z-index: 20; min-width: 240px; padding: 6px; display: flex; flex-direction: column; box-shadow: 0 16px 40px rgba(0,0,0,.45); }
  .menu [role=menuitem] { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 10px; height: 34px; padding: 0 10px; border-radius: 7px; font-size: 13px; color: var(--text-2); cursor: pointer; }
  .menu [role=menuitem]:hover, .menu [role=menuitem]:focus-visible { background: var(--raise); color: var(--text); }
  .stage { flex: 1; min-height: 0; display: flex; background: #fff; }
  .stage iframe { flex: 1; width: 100%; height: 100%; border: 0; display: block; background: #fff; }
  .msg { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px; background: var(--bg); color: var(--muted); font-size: 13px; }
  .spin { width: 22px; height: 22px; border-radius: 50%; border: 2px solid var(--line-strong); border-top-color: var(--amber); animation: r .8s linear infinite; }
  @keyframes r { to { transform: rotate(360deg); } }
  .steps { display: flex; flex-direction: column; gap: 16px; }
  .opt { display: grid; grid-template-columns: 36px minmax(0, 1fr); gap: 14px; }
  .opt + .opt { padding-top: 16px; border-top: 1px solid var(--line-soft); }
  .opt h3 { font-size: 14px; font-weight: 600; margin: 6px 0 6px; }
  .opt .note { margin: 0 0 10px; }
  .oi { width: 36px; height: 36px; border-radius: 10px; display: inline-flex; align-items: center; justify-content: center; background: var(--raise); color: var(--amber); }
  .warn { display: flex; gap: 6px; align-items: baseline; color: var(--amber); }
  @media (max-width: 720px) {
    .people, .crumb { display: none; }
    .bar { gap: 8px; padding: 0 10px; }
  }
</style>
