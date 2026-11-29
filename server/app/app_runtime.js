// Artifact Buckets runtime for Claude artifact apps.
// Loaded first in the app's sandboxed frame. It gives the page the parts of Claude's artifact runtime that an
// app needs to run here (`db`, `user`, `downloads`, `permissions`) and answers null for the rest, as Claude does
// when a capability isn't available. Every call goes to the Artifact Buckets page around the frame, which checks
// the person's access before it touches anything.
(() => {
  'use strict';
  const parentWin = window.parent;
  if (parentWin === window) return;
  let seq = 0;
  const pending = new Map();
  const revListeners = new Set();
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

  // ---- user, downloads, permissions -----------------------------------------------------
  function userNs(info) {
    const me = info.me;
    const viewer = Object.freeze({ id: me.id, name: me.name || '', avatarUrl: '', color: '', email: me.email || null, isOwner: info.role === 'owner', canEdit: info.role !== 'viewer' });
    const profile = Object.freeze({ id: me.id, name: me.name || '', avatarUrl: '', color: '', email: me.email || null, isMe: true, guest: false, roles: null });
    return Object.freeze({
      isOwner: async () => viewer.isOwner, canEdit: async () => viewer.canEdit, can: async () => null,
      me: async () => viewer, id: async () => me.id, name: async () => viewer.name, avatarUrl: async () => null,
      email: async () => viewer.email,
      profiles: async (ids) => { const out = {}; for (const id of [].concat(ids)) if (id === me.id) out[id] = profile; return out; },
      search: async () => [],
    });
  }

  const downloads = Object.freeze({
    save: async ({ filename, data }) => {
      let payload = data;
      if (data instanceof Blob) payload = await data.arrayBuffer();
      else if (ArrayBuffer.isView(data)) payload = data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
      await call('downloads.save', { filename: String(filename || 'download'), data: payload });
      return { status: 'saved' };
    },
  });

  function permissionsNs(info) {
    const map = Object.fromEntries(info.capabilities.map((c) => [c, SUPPORTED.has(c) ? 'granted' : 'unavailable']));
    return Object.freeze({
      state: async (name) => (name ? map[name] || 'unavailable' : { ...map }),
      request: async (names) => (names ? Object.fromEntries([].concat(names).map((n) => [n, map[n] || 'unavailable'])) : { ...map }),
      manage: async () => { throw err('unavailable', 'There is no permissions panel here'); },
    });
  }

  const SUPPORTED = new Set(['db', 'user', 'downloads']);
  const cache = new Map();
  const claude = Object.freeze({
    use: (name) => {
      if (!cache.has(name)) {
        cache.set(name, hello.then((info) => {
          if (name === 'permissions') return permissionsNs(info);
          if (name === 'user') return userNs(info); // basic viewer info needs no declaration
          if (!info.capabilities.includes(name) || !SUPPORTED.has(name)) return null;
          if (name === 'db') return db;
          if (name === 'downloads') return downloads;
          return null;
        }));
      }
      return cache.get(name);
    },
  });
  Object.defineProperty(window, 'claude', { value: claude, writable: false, configurable: false });
})();
