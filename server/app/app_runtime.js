// Artifact Buckets runtime for Claude artifact apps.
// Loaded first in the app's sandboxed frame. It gives the page Claude's artifact runtime as far as it can run
// here (data, people, stored files, saving itself, presence, Artifact Buckets' own tools, asking Claude, read
// aloud, dictation, downloads) and answers null for the rest, as Claude does when a capability isn't available. Every call goes to the Artifact Buckets page around the frame, which checks
// the person's access before it touches anything.
(() => {
  'use strict';
  const parentWin = window.parent;
  if (parentWin === window) return;
  let seq = 0;
  const pending = new Map();
  const revListeners = new Set();
  const evListeners = new Map();
  const onEv = (name, fn) => {
    if (!evListeners.has(name)) evListeners.set(name, new Set());
    evListeners.get(name).add(fn);
    return () => evListeners.get(name).delete(fn);
  };
  const BASE = ((document.currentScript && document.currentScript.src) || '').replace(/__runtime\.js.*$/, '');
  let helloResolve;
  const hello = new Promise((r) => (helloResolve = r));

  function call(op, args) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, { resolve, reject });
      parentWin.postMessage({ ab: 1, id, op, args }, '*');
    });
  }

  window.addEventListener('message', (e) => {
    if (e.source !== parentWin) return;
    const m = e.data;
    if (!m || m.ab !== 1) return;
    if (m.ev === 'hello') { helloResolve(m.info); return; }
    if (m.ev === 'rev') { revListeners.forEach((fn) => { try { fn(m.rev); } catch (_) {} }); return; }
    if (m.ev) { (evListeners.get(m.ev) || []).forEach((fn) => { try { fn(m); } catch (_) {} }); return; }
    const p = pending.get(m.id);
    if (!p) return;
    pending.delete(m.id);
    if (m.ok) p.resolve(m.result); else p.reject(m.error || { code: 'unavailable', message: 'Request failed' });
  });
  parentWin.postMessage({ ab: 1, op: 'hello' }, '*');

  const clone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));
  const META = Object.freeze({ fromCache: false, hasPendingWrites: false });
  const docSnap = (d) => Object.freeze({
    id: d.id, exists: !!d.exists, metadata: META,
    data: () => (d.exists ? clone(d.data) : undefined),
  });
  const err = (code, message) => ({ code, message });
  const newId = () => {
    const a = new Uint8Array(15); crypto.getRandomValues(a);
    return Array.from(a, (b) => 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'[b % 62]).join('').slice(0, 20);
  };

  // ---- db --------------------------------------------------------------------------
  const OPS = {
    '==': (a, b) => a === b, eq: (a, b) => a === b, '!=': (a, b) => a !== b, ne: (a, b) => a !== b,
    '<': (a, b) => a < b, lt: (a, b) => a < b, '<=': (a, b) => a <= b, lte: (a, b) => a <= b,
    '>': (a, b) => a > b, gt: (a, b) => a > b, '>=': (a, b) => a >= b, gte: (a, b) => a >= b,
    in: (a, b) => Array.isArray(b) && b.includes(a), 'not-in': (a, b) => Array.isArray(b) && !b.includes(a),
    'array-contains': (a, b) => Array.isArray(a) && a.includes(b),
  };
  const field = (obj, f) => f.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);

  function querySnap(docs, prev) {
    const snaps = docs.map(docSnap);
    const before = new Map((prev || []).map((d, i) => [d.id, { d, i }]));
    const changes = [];
    docs.forEach((d, i) => {
      const old = before.get(d.id);
      if (!old) changes.push({ type: 'added', doc: snaps[i], oldIndex: -1, newIndex: i });
      else {
        if (JSON.stringify(old.d.data) !== JSON.stringify(d.data)) changes.push({ type: 'modified', doc: snaps[i], oldIndex: old.i, newIndex: i });
        before.delete(d.id);
      }
    });
    for (const { d, i } of before.values()) changes.push({ type: 'removed', doc: docSnap({ id: d.id, exists: false }), oldIndex: i, newIndex: -1 });
    return Object.freeze({ docs: snaps, size: snaps.length, empty: !snaps.length, metadata: META, docChanges: () => changes.slice() });
  }

  function watch(fetcher, next, error, toSnap) {
    let last, lastKey, alive = true;
    const run = async () => {
      if (!alive) return;
      try {
        const v = await fetcher();
        const key = JSON.stringify(v);
        if (key === lastKey || !alive) return;
        const snap = toSnap(v, last);
        last = v; lastKey = key;
        next(snap);
      } catch (e) { if (alive && error) error(e); }
    };
    revListeners.add(run);
    run();
    return () => { alive = false; revListeners.delete(run); };
  }

  function makeQuery(path, filters, order, lim) {
    const fetchDocs = async () => {
      let docs = (await call('db.list', { collection: path })).docs;
      for (const [f, op, v] of filters) {
        const fn = OPS[op];
        if (!fn) throw err('invalid_argument', `Unknown operator ${op}`);
        docs = docs.filter((d) => fn(field(d.data, f), v));
      }
      for (const [f, dir] of order.slice().reverse()) {
        docs = docs.slice().sort((a, b) => {
          const x = field(a.data, f), y = field(b.data, f);
          const c = x === y ? 0 : x === undefined ? 1 : y === undefined ? -1 : x < y ? -1 : 1;
          return dir === 'desc' ? -c : c;
        });
      }
      return lim == null ? docs : docs.slice(0, lim);
    };
    return {
      where: (f, op, v) => makeQuery(path, [...filters, [f, op, v]], order, lim),
      orderBy: (f, dir = 'asc') => makeQuery(path, filters, [...order, [f, dir]], lim),
      limit: (n) => makeQuery(path, filters, order, n),
      get: async () => querySnap(await fetchDocs()),
      onSnapshot: (next, error) => watch(fetchDocs, next, error, (v, prev) => querySnap(v, prev)),
    };
  }

  function docRef(path) {
    const parts = path.split('/');
    const ref = {
      id: parts[parts.length - 1], path,
      get: async () => docSnap(await call('db.get', { path })),
      set: async (data) => { await call('db.set', { path, data: clone(data) }); },
      update: async (data) => { await call('db.update', { path, data: clone(data) }); },
      delete: async () => { await call('db.delete', { path }); },
      acquire: async ({ holder, ttlMs = 30000, data = {} }) => {
        const cur = await call('db.get', { path });
        const now = Date.now();
        const held = cur.exists && cur.data.__lock && cur.data.__lock.holder !== holder && cur.data.__lock.expiresAt > now;
        if (held) return { acquired: false, holder: cur.data.__lock.holder, expiresAt: new Date(cur.data.__lock.expiresAt).toISOString() };
        const expiresAt = now + ttlMs;
        try {
          const r = await call('db.set', { path, data: { ...(cur.exists ? cur.data : {}), ...clone(data), __lock: { holder, expiresAt } }, if_version: cur.exists ? cur.version : 0 });
          return { acquired: true, version: r.version, expiresAt: new Date(expiresAt).toISOString(), holder };
        } catch (_) { return { acquired: false }; }
      },
      onSnapshot: (next, error) => watch(() => call('db.get', { path }), next, error, (v) => docSnap(v)),
      collection: (sub) => collRef(`${path}/${sub}`),
    };
    return Object.freeze(ref);
  }

  function collRef(path) {
    return Object.freeze({
      ...makeQuery(path, [], [], null), path,
      doc: (id) => docRef(`${path}/${id || newId()}`),
      add: async (data) => { const r = docRef(`${path}/${newId()}`); await r.set(data); return r; },
    });
  }

  const db = Object.freeze({ doc: (p) => docRef(String(p).replace(/^\/+|\/+$/g, '')), collection: (p) => collRef(String(p).replace(/^\/+|\/+$/g, '')) });

  // ---- user ------------------------------------------------------------------------------
  function userNs(info) {
    const me = info.me;
    const viewer = Object.freeze({ id: me.id, name: me.name || '', avatarUrl: '', color: '', email: me.email || null, isOwner: info.role === 'owner', canEdit: info.role !== 'viewer' });
    const self = Object.freeze({ id: me.id, name: me.name || '', avatarUrl: '', color: '', email: me.email || null, isMe: true, guest: false, roles: null });
    return Object.freeze({
      isOwner: async () => viewer.isOwner, canEdit: async () => viewer.canEdit, can: async () => null,
      me: async () => viewer, id: async () => me.id, name: async () => viewer.name, avatarUrl: async () => null,
      email: async () => viewer.email,
      profiles: async (ids) => {
        const want = [].concat(ids).filter((x) => typeof x === 'string');
        try { return Object.freeze((await call('people', { ids: want })).profiles || {}); }
        catch (_) { const out = {}; if (want.includes(me.id)) out[me.id] = self; return out; }
      },
      search: async (q) => {
        try { return (await call('people', { q: String(q || '') })).results || []; } catch (_) { return []; }
      },
    });
  }

  // ---- downloads ---------------------------------------------------------------------------
  const bytesOf = async (data) => {
    if (data instanceof Blob) return data.arrayBuffer();
    if (ArrayBuffer.isView(data)) return data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
    return data;
  };
  const downloads = Object.freeze({
    save: async ({ filename, data }) => {
      await call('downloads.save', { filename: String(filename || 'download'), data: await bytesOf(data) });
      return { status: 'saved' };
    },
  });

  // ---- assets: files the app stores ------------------------------------------------------------
  // Claude serves a stored file at /_blob/<id>. Here it comes from the app's own folder, through this frame's link.
  const blobUrl = (id) => `/_blob/${id}`;
  const fixBlob = (v) => (typeof v === 'string' && v.startsWith('/_blob/') ? BASE + v.slice(1) : v);
  function watchBlobs() {
    const ATTRS = ['src', 'href', 'poster', 'data'];
    const fix = (el) => {
      if (el.nodeType !== 1) return;
      for (const a of ATTRS) { const v = el.getAttribute(a); if (v && v.startsWith('/_blob/')) el.setAttribute(a, fixBlob(v)); }
      const ss = el.getAttribute('srcset'); if (ss && ss.includes('/_blob/')) el.setAttribute('srcset', ss.replace(/(^|[\s,])\/_blob\//g, `$1${BASE}_blob/`));
    };
    const scan = (root) => { fix(root); if (root.querySelectorAll) root.querySelectorAll('[src],[href],[poster],[srcset],[data]').forEach(fix); };
    new MutationObserver((list) => {
      for (const m of list) {
        if (m.type === 'attributes') fix(m.target);
        else m.addedNodes.forEach(scan);
      }
    }).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: [...ATTRS, 'srcset'] });
    if (document.documentElement) scan(document.documentElement);
  }
  watchBlobs();

  function assetsNs(info) {
    const cfg = info.config.assets || {};
    if (info.role === 'viewer' && cfg.upload !== 'interact') return null;
    const out = (a) => Object.freeze({ id: a.id, url: blobUrl(a.id), contentType: a.contentType, sizeBytes: a.sizeBytes, ...(a.createdAt ? { createdAt: a.createdAt } : {}) });
    return Object.freeze({
      upload: async (blob, opts = {}) => {
        if (!(blob instanceof Blob)) throw err('invalid_request', 'upload() takes a Blob or File');
        const r = await call('assets.upload', { data: await blob.arrayBuffer(), type: opts.type || blob.type || 'application/octet-stream' });
        return out(r);
      },
      list: async () => { const r = await call('assets.list', {}); return Object.freeze({ assets: r.assets.map(out), usage: r.usage }); },
      delete: async (ref) => call('assets.delete', { ref: String(ref) }),
    });
  }

  // ---- artifact: the page saves itself -------------------------------------------------------
  function artifactNs(info) {
    let page = info.page;
    onEv('page', (m) => { page = m.page; });
    return Object.freeze({
      publish: async (doc) => {
        if (info.role === 'viewer') throw err('not_writer', 'Only people who can edit this app can save it');
        let html = doc;
        if (doc && typeof doc === 'object') {
          const entry = doc['index.html'];
          if (Object.keys(doc).some((k) => k !== 'index.html')) throw err('read_only_path', 'Here an app saves only its page');
          html = typeof entry === 'string' ? entry : entry instanceof Blob ? await entry.text() : entry && entry.content;
          if (html instanceof Blob) html = await html.text();
        }
        if (typeof html !== 'string') throw err('invalid_content', 'publish() takes the whole page as a string');
        const r = await call('artifact.publish', { html, base: page });
        page = r.page;
        return { version: r.version };
      },
      edit: async () => { throw err('not_granted', 'Editing in place is not available here'); },
      sync: async (fn) => { if (typeof fn === 'function') await fn(); },
      metadata: async () => ({}),
    });
  }

  // ---- mcp: Artifact Buckets' own tools ---------------------------------------------------------
  function mcpNs() {
    const KNOWN = new Set(['server_not_connected', 'not_in_manifest', 'not_granted', 'rate_limited', 'upstream_error', 'bad_request', 'cancelled']);
    const toolErr = (e, server) => {
      const code = KNOWN.has(e.code) ? e.code : 'tool_error';
      return { code, server, message: e.message || 'The tool failed', retryable: code === 'rate_limited' || code === 'upstream_error' };
    };
    const cache = new Map();
    const key = (s, t, i) => JSON.stringify([s, t, i === undefined ? null : i]);
    const callTool = async (server, tool, input, opts = {}) => {
      try {
        const r = await call('mcp.call', { server, tool, args: clone(input) || {} });
        if (opts.cache !== false) cache.set(key(server, tool, input), { r, at: Date.now() });
        return Object.freeze({ ...r, cache: { storedAt: Date.now(), revalidating: false } });
      } catch (e) { throw toolErr(e, server); }
    };
    const watchers = new Set();
    const ns = {
      callTool,
      listTools: async (server) => {
        const r = await call('mcp.tools', {});
        return { servers: server ? r.servers.filter((s) => s.server === server) : r.servers };
      },
      describeTool: async (server, tool) => { try { return await call('mcp.describe', { server, tool }); } catch (e) { throw toolErr(e, server); } },
      server: async (name) => {
        const r = await ns.listTools(name);
        if (!r.servers.length) throw { code: 'server_not_connected', server: name, message: `${name} isn't available here. Only Artifact Buckets' own tools are.` };
        const handle = {};
        for (const t of r.servers[0].tools) handle[t.name] = async (input, opts) => (await callTool(name, t.name, input, opts)).payload;
        return Object.freeze(handle);
      },
      watchTool: (server, tool, input, handler, opts = {}) => {
        let alive = true, timer;
        const w = { run: null };
        const run = async () => {
          if (!alive) return;
          try { const r = await callTool(server, tool, input); if (alive) handler({ type: 'data', result: r }); }
          catch (e) { if (alive) handler({ type: 'error', error: e }); }
          if (alive && opts.refetchInterval) timer = setTimeout(run, Math.max(5000, opts.refetchInterval));
        };
        w.run = run; w.match = (s, t, i) => (!s || s === server) && (!t || t === tool) && (i === undefined || key(s, t, i) === key(server, tool, input));
        watchers.add(w);
        const hit = cache.get(key(server, tool, input));
        if (hit) handler({ type: 'data', result: Object.freeze({ ...hit.r, cache: { storedAt: hit.at, revalidating: true } }) });
        run();
        return () => { alive = false; clearTimeout(timer); watchers.delete(w); };
      },
      invalidate: async (server, tool, input) => {
        for (const k of [...cache.keys()]) { const [s, t] = JSON.parse(k); if ((!server || s === server) && (!tool || t === tool)) cache.delete(k); }
        watchers.forEach((w) => { if (w.match(server, tool, input)) w.run(); });
      },
    };
    return Object.freeze(ns);
  }

  // ---- sample: asking Claude ------------------------------------------------------------------
  const b64 = (buf) => { let s = ''; const a = new Uint8Array(buf); for (let i = 0; i < a.length; i += 0x8000) s += String.fromCharCode.apply(null, a.subarray(i, i + 0x8000)); return btoa(s); };
  function sampleNs(limits) {
    const memo = new Map();
    async function ask(input, opts = {}) {
      const signal = opts.signal;
      const stop = () => { if (signal && signal.aborted) throw err('cancelled', 'Cancelled'); };
      let messages = typeof input === 'string' ? [{ role: 'user', content: input }] : clone(input);
      if (!Array.isArray(messages) || !messages.length || messages[messages.length - 1].role !== 'user') throw err('invalid_request', 'The input ends with a user message');
      const tools = opts.tools || [];
      const defs = tools.map((t) => ({ name: t.name, description: t.description || '', inputSchema: t.inputSchema || { type: 'object', properties: {} } }));
      let images;
      if (opts.images) {
        if (!limits.images) throw err('images_unavailable', 'This app doesn’t send images');
        images = [];
        for (const b of Array.from(opts.images instanceof Blob ? [opts.images] : opts.images)) images.push({ type: b.type || 'image/png', data: b64(await b.arrayBuffer()) });
      }
      const ckey = opts.cache !== false && !tools.length && !images ? JSON.stringify([messages, opts.modelTier, opts.effort]) : null;
      const hit = ckey && memo.get(ckey);
      if (hit && Date.now() - hit.at < 300000) { if (opts.onText) opts.onText({ text: hit.r.text, delta: hit.r.text }); return hit.r; }
      for (let turn = 0; turn < 16; turn++) {
        stop();
        let r;
        try { r = await call('sample', { messages, tools: defs, images, modelTier: opts.modelTier, effort: opts.effort }); }
        catch (e) { throw err(e.code === 'too_large' ? 'prompt_too_large' : e.code || 'upstream_error', e.message); }
        stop();
        const uses = r.content.filter((b) => b.type === 'tool_use');
        if (r.stop_reason === 'tool_use' && uses.length) {
          messages = [...messages, { role: 'assistant', content: r.content }];
          const results = [];
          for (const u of uses) {
            const t = tools.find((x) => x.name === u.name);
            try {
              if (!t) throw new Error(`No tool named ${u.name}`);
              const out = await t.execute(u.input || {}, { signal: signal || new AbortController().signal });
              results.push({ type: 'tool_result', tool_use_id: u.id, content: typeof out === 'string' ? out : JSON.stringify(out === undefined ? null : out) });
            } catch (e) { results.push({ type: 'tool_result', tool_use_id: u.id, is_error: true, content: String((e && e.message) || e) }); }
          }
          messages.push({ role: 'user', content: results });
          continue;
        }
        const text = r.content.filter((b) => b.type === 'text').map((b) => b.text).join('');
        if (r.stop_reason === 'refusal') throw err('refused', 'Claude declined to answer');
        if (!text) throw err('empty_completion', 'Claude gave no answer');
        if (opts.onText) opts.onText({ text, delta: text });
        const res = Object.freeze({ text, truncated: r.stop_reason === 'max_tokens', modelTierApplied: r.modelTierApplied, modelApplied: r.model });
        if (ckey) memo.set(ckey, { r: res, at: Date.now() });
        return res;
      }
      throw err('upstream_error', 'Too many tool rounds');
    }
    ask.json = async (input, opts = {}) => {
      const tail = '\n\nAnswer with JSON only: no prose, no code fences.';
      const inp = typeof input === 'string' ? input + tail : clone(input).map((m, i, a) => (i === a.length - 1 ? { ...m, content: m.content + tail } : m));
      const r = await ask(inp, opts);
      const t = r.text.trim().replace(/^```(?:json)?\s*|\s*```$/g, '');
      try { return JSON.parse(t); } catch (_) { throw { code: 'invalid_json', message: 'Claude’s answer wasn’t JSON', text: r.text }; }
    };
    ask.limits = async () => limits;
    return Object.freeze(ask);
  }

  // ---- room: who has the app open right now -------------------------------------------------------
  function roomNs(info) {
    const rooms = new Map();
    const topicOk = (topic) => info.role !== 'viewer' || ((info.config.room || {}).topics || {})[topic] === 'interact';
    function make(name) {
      const peerId = newId();
      let since = null, peers = [], connected = false, inflight = false, timer = null, left = false, started = false;
      let outbox = [], patch = null, waiters = [];
      const topicH = new Map(), peerH = new Set(), connH = new Set();
      const sender = (p) => ({ peer: p.peer, by: p.by, isMe: p.by === info.me.id, sameTab: p.peer === peerId, kind: 'viewer', guest: false });
      const setConn = (c) => { if (c !== connected) { connected = c; connH.forEach((fn) => { try { fn(c); } catch (_) {} }); } };
      async function tick() {
        if (left || inflight) return;
        inflight = true; clearTimeout(timer);
        const emit = outbox; outbox = [];
        const w = waiters; waiters = [];
        const body = { room: name, peer: peerId, since: since === null ? undefined : since, emit: emit.map((e) => ({ topic: e.topic, data: e.data })), presence: patch || undefined };
        patch = null;
        try {
          const r = await call('room.sync', body);
          w.forEach((x) => x.resolve());
          setConn(true);
          if (since !== null) for (const e of r.events) {
            if (e.peer === peerId) continue;
            const msg = Object.freeze({ ...sender(e), topic: e.topic, data: e.data });
            (topicH.get(e.topic) || []).forEach((fn) => { try { fn(msg); } catch (_) {} });
          }
          since = r.seq;
          const next = r.peers.map((p) => Object.freeze({ ...sender(p), presence: Object.freeze(p.presence || {}), updatedAt: p.updatedAt }));
          const old = new Map(peers.map((p) => [p.peer, p]));
          const now = new Map(next.map((p) => [p.peer, p]));
          const joined = next.filter((p) => !old.has(p.peer));
          const leftP = peers.filter((p) => !now.has(p.peer));
          const updated = next.filter((p) => old.has(p.peer) && old.get(p.peer).updatedAt !== p.updatedAt);
          peers = next;
          if (joined.length || leftP.length || updated.length) peerH.forEach((fn) => { try { fn({ peers, joined, left: leftP, updated }); } catch (_) {} });
        } catch (e) {
          w.forEach((x) => x.reject(err(e.code === 'forbidden' ? 'not_permitted' : e.code || 'upstream_error', e.message)));
          setConn(false);
        } finally {
          inflight = false;
          if (!left) timer = setTimeout(tick, outbox.length || patch ? 50 : document.hidden ? 5000 : 1000);
        }
      }
      const start = () => { if (!started && !left) { started = true; tick(); } };
      const kick = () => { start(); if (!inflight) { clearTimeout(timer); timer = setTimeout(tick, 0); } };
      const queued = () => new Promise((resolve, reject) => { waiters.push({ resolve, reject }); kick(); });
      const r = {
        name,
        emit: async (topic, data) => {
          if (!topicOk(String(topic))) throw err('not_permitted', `Only editors can send ${topic}`);
          outbox.push({ topic: String(topic), data: clone(data) });
          return queued();
        },
        on: (topic, fn) => { start(); if (!topicH.has(topic)) topicH.set(topic, new Set()); topicH.get(topic).add(fn); return () => topicH.get(topic).delete(fn); },
        presence: async (p) => { patch = { ...(patch || {}), ...clone(p) }; return queued(); },
        peers: () => { start(); return peers; },
        onPeers: (fn) => { start(); peerH.add(fn); if (peers.length) fn({ peers, joined: peers, left: [], updated: [] }); return () => peerH.delete(fn); },
        connected: () => connected,
        onConnection: (fn) => { start(); connH.add(fn); return () => connH.delete(fn); },
        leave: async () => { left = true; clearTimeout(timer); rooms.delete(name); try { await call('room.sync', { room: name, peer: peerId, leave: true }); } catch (_) {} },
      };
      addEventListener('pagehide', () => { if (!left) call('room.sync', { room: name, peer: peerId, leave: true }).catch(() => {}); });
      rooms.set(name, r);
      return r;
    }
    const lobby = make('');
    return Object.freeze({
      emit: lobby.emit, on: lobby.on, presence: lobby.presence, peers: lobby.peers, onPeers: lobby.onPeers,
      connected: lobby.connected, onConnection: lobby.onConnection,
      join: async (name) => {
        name = String(name || '').slice(0, 80);
        if (!name) throw err('invalid_argument', 'A room needs a name');
        const r = rooms.get(name) || make(name);
        r.peers();
        return Object.freeze({ ...r });
      },
      sendToClaudeSession: async () => { throw err('claude_unavailable', 'There is no Claude session here'); },
      canSendToClaudeSession: async () => 'unsupported',
    });
  }

  // ---- tts and dictation: the browser's own speech, through the page around the app --------------------
  function ttsNs() {
    const states = new Set(), lines = new Set();
    onEv('tts', (m) => { if (m.state) states.forEach((fn) => fn({ state: m.state, reason: m.reason })); if (m.line != null) lines.forEach((fn) => fn({ line: m.line, id: m.id })); });
    const norm = (t, o = {}) => (Array.isArray(t) ? t : [{ text: String(t), ...o }]).map((l) => ({ text: String(l.text || '').slice(0, 2000), rate: l.rate || o.rate, language: l.language || o.language, voice: l.voice || o.voice, id: l.id }));
    return Object.freeze({
      speak: (t, o) => call('tts.speak', { lines: norm(t, o), replace: true }),
      add: (t, o) => call('tts.speak', { lines: norm(t, o), replace: false }),
      stop: () => { call('tts.stop', {}).catch(() => {}); },
      pause: () => { call('tts.pause', {}).catch(() => {}); },
      resume: () => { call('tts.resume', {}).catch(() => {}); },
      setRate: (r) => { call('tts.rate', { rate: r }).catch(() => {}); },
      onState: (fn) => { states.add(fn); return () => states.delete(fn); },
      onLine: (fn) => { lines.add(fn); return () => lines.delete(fn); },
      onPosition: () => () => {},
    });
  }
  function dictationNs() {
    const h = { partial: new Set(), final: new Set(), state: new Set() };
    let active = false;
    onEv('dictation', (m) => {
      if (m.kind === 'state') active = m.state === 'listening' || m.state === 'starting';
      (h[m.kind] || []).forEach((fn) => { try { fn(m.kind === 'state' ? { state: m.state, reason: m.reason } : { text: m.text }); } catch (_) {} });
    });
    const sub = (k) => (fn) => { h[k].add(fn); return () => h[k].delete(fn); };
    return Object.freeze({
      start: (o = {}) => call('dictation.start', { language: o.language }),
      stop: () => call('dictation.stop', {}),
      active: () => active,
      onPartial: sub('partial'), onFinal: sub('final'), onState: sub('state'),
    });
  }

  // ---- desktop: only installing, which here means the browser's own install ----------------------------
  const desktopNs = Object.freeze({
    install: Object.freeze({
      state: () => call('desktop.install.state', {}),
      request: () => call('desktop.install.request', {}),
    }),
  });

  // ---- permissions ----------------------------------------------------------------------------------
  function permissionsNs(info) {
    const map = Object.fromEntries(info.capabilities.map((c) => [c, available(info, c) ? 'granted' : 'unavailable']));
    return Object.freeze({
      state: async (name) => (name ? map[name] || 'unavailable' : { ...map }),
      request: async (names) => (names ? Object.fromEntries([].concat(names).map((n) => [n, map[n] || 'unavailable'])) : { ...map }),
      manage: async () => { throw err('unavailable', 'There is no permissions panel here'); },
    });
  }

  const ALWAYS = new Set(['db', 'user', 'downloads', 'artifact', 'self', 'assets', 'room', 'mcp', 'desktop']);
  const available = (info, c) => ALWAYS.has(c) || (c === 'sample' && info.env.sample) || (c === 'tts' && info.env.tts) || (c === 'dictation' && info.env.dictation);

  const cache = new Map();
  const claude = Object.freeze({
    use: (name) => {
      if (!cache.has(name)) {
        cache.set(name, hello.then(async (info) => {
          if (name === 'permissions') return permissionsNs(info);
          if (name === 'user') return userNs(info); // basic viewer info needs no declaration
          if (!info.capabilities.includes(name) || !available(info, name)) return null;
          switch (name) {
            case 'db': return db;
            case 'downloads': return downloads;
            case 'assets': return assetsNs(info);
            case 'artifact': case 'self': return artifactNs(info);
            case 'mcp': return mcpNs();
            case 'room': return roomNs(info);
            case 'tts': return ttsNs();
            case 'dictation': return dictationNs();
            case 'desktop': return desktopNs;
            case 'sample': {
              try { const l = await call('sample.limits', {}); return l.available ? sampleNs(l) : null; } catch (_) { return null; }
            }
            default: return null;
          }
        }));
      }
      return cache.get(name);
    },
  });
  Object.defineProperty(window, 'claude', { value: claude, writable: false, configurable: false });
})();
