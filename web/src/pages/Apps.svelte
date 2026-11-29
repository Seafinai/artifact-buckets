<script>
  import { api } from '../lib/api.js';
  import { session } from '../lib/session.svelte.js';
  import { navigate } from '../lib/router.svelte.js';
  import { fail } from '../lib/toast.svelte.js';
  import { ago } from '../lib/format.js';
  import Icon from '../lib/Icon.svelte';
  import AppTile from '../lib/AppTile.svelte';
  import RoleTag from '../lib/RoleTag.svelte';
  import Copy from '../lib/Copy.svelte';
  import ShareDialog from '../lib/ShareDialog.svelte';

  let apps = $state(null);
  let q = $state('');
  let tab = $state('all');
  let sharing = $state(null);
  const home = `/users/${session.user.username}`;

  async function load() {
    try { apps = (await api.get('/api/apps')).apps; } catch (e) { fail(e); apps = []; }
  }
  load();

  const mine = (a) => a.path === home || a.path.startsWith(home + '/');
  const shown = $derived((apps || []).filter((a) =>
    (tab === 'all' || (tab === 'mine' ? mine(a) : !mine(a))) &&
    (!q.trim() || `${a.title} ${a.description} ${a.path}`.toLowerCase().includes(q.trim().toLowerCase()))));
  const counts = $derived({ mine: (apps || []).filter(mine).length, shared: (apps || []).filter((a) => !mine(a)).length });

  const where = (a) => a.path.replace(home, 'Home').split('/').filter(Boolean).slice(0, -1).join(' / ').replace(/^shared \/ /, '') || 'Home';
  function sharedLine(a) {
    const s = a.shared_with || [];
    if (!s.length) return mine(a) ? 'Only you' : `From ${a.saved_by || 'a colleague'}`;
    const names = s.map((p) => (p.type === 'group' ? p.name : p.name === session.user.username ? 'you' : p.display_name || p.name));
    return names.length > 2 ? `${names.slice(0, 2).join(', ')} and ${names.length - 2} more` : names.join(' and ');
  }
  const openApp = (a) => navigate(`/app?path=${encodeURIComponent(a.path)}`);
</script>

<div class="page">
  <header class="page-head">
    <div>
      <h1>Apps</h1>
      <p class="sub">Claude artifact apps your teams keep here. Everyone who can open an app’s folder can use it, and they all see the same data.</p>
    </div>
    {#if apps?.length}
      <div class="row wrap">
        <div class="segs" role="tablist" aria-label="Which apps">
          <button class="seg" class:on={tab === 'all'} role="tab" aria-selected={tab === 'all'} onclick={() => (tab = 'all')}>All</button>
          <button class="seg" class:on={tab === 'mine'} role="tab" aria-selected={tab === 'mine'} onclick={() => (tab = 'mine')}>Mine <span class="n">{counts.mine}</span></button>
          <button class="seg" class:on={tab === 'shared'} role="tab" aria-selected={tab === 'shared'} onclick={() => (tab = 'shared')}>Shared with me <span class="n">{counts.shared}</span></button>
        </div>
        <label class="search">
          <span class="sr">Search apps</span>
          <Icon name="search" style="position:absolute;left:12px;top:10px;color:var(--faint)" />
          <input class="field" type="search" placeholder="Search apps" bind:value={q} style="padding-left:36px" />
        </label>
      </div>
    {/if}
  </header>

  {#if apps === null}
    <div class="grid">{#each [0, 1, 2] as i (i)}<div class="card ghost"></div>{/each}</div>
  {:else if !apps.length}
    <section class="card start">
      <div class="start-art" aria-hidden="true">
        <AppTile title="Checkout" icon="checklist" size={52} />
        <AppTile title="Roster" icon="calendar" size={52} />
        <AppTile title="Pipeline" icon="chart" size={52} />
      </div>
      <div class="start-body">
        <h2>Keep your Claude apps here</h2>
        <p class="note">Ask Claude Code to save an artifact you made on claude.ai. It brings the app, its files and its saved data into a folder, and it shows up here, ready to open and share.</p>
        <Copy text="Save my equipment checkout artifact to buckets" label="the example prompt" />
        <p class="note">Needs the Artifact Buckets plugin in Claude Code, signed in with your Claude account. <a href="/connect">Connect Claude</a></p>
      </div>
    </section>
  {:else if !shown.length}
    <div class="card empty">No apps match{q ? ` “${q}”` : ''}.</div>
  {:else}
    <div class="grid">
      {#each shown as a (a.id)}
        <article class="card app">
          <button class="hit" onclick={() => openApp(a)} aria-label="Open {a.title}"></button>
          <div class="top">
            <AppTile title={a.title} icon={a.icon} />
            <div class="ttl">
              <h2>{a.title}</h2>
              <span class="where">{where(a)}</span>
            </div>
            {#if a.role === 'owner'}
              <button class="btn icon sm share" aria-label="Share {a.title}" title="Share" onclick={() => (sharing = a)}><Icon name="share" size={14} /></button>
            {/if}
          </div>
          {#if a.description}<p class="desc">{a.description}</p>{/if}
          <div class="foot">
            <span class="who"><Icon name={(a.shared_with || []).length ? 'users' : 'lock'} size={13} />{sharedLine(a)}</span>
            <span class="row" style="gap:8px">
              {#if a.role !== 'owner'}<RoleTag role={a.role} />{/if}
              <span class="when">{ago(a.updated_at)}</span>
            </span>
          </div>
        </article>
      {/each}
    </div>
  {/if}
</div>

{#if sharing}
  <ShareDialog path={sharing.path} canShare={true} onclose={() => (sharing = null)} onchange={load} />
{/if}

<style>
  .search { position: relative; width: 240px; }
  .n { margin-left: 6px; font-size: 11px; color: var(--faint); font-variant-numeric: tabular-nums; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 16px; }
  .ghost { height: 168px; background: linear-gradient(90deg, var(--card) 0%, var(--card-2) 50%, var(--card) 100%); background-size: 200% 100%; animation: sh 1.4s infinite linear; }
  @keyframes sh { to { background-position: -200% 0; } }
  .app { position: relative; padding: 18px; display: flex; flex-direction: column; gap: 12px; min-height: 168px; transition: border-color .15s, background .15s, transform .15s; }
  .app:hover { border-color: var(--line-hover); background: var(--card-2); }
  .app:has(.hit:focus-visible) { outline: 2px solid var(--amber); outline-offset: 2px; }
  .hit { all: unset; position: absolute; inset: 0; border-radius: 14px; cursor: pointer; }
  .hit:focus-visible { outline: none !important; }
  .top { display: flex; align-items: center; gap: 14px; min-width: 0; }
  .ttl { display: flex; flex-direction: column; gap: 4px; min-width: 0; flex: 1; }
  .ttl h2 { font-size: 15px; letter-spacing: -0.01em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .where { font-size: 12px; color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .share { position: relative; z-index: 1; opacity: 0; transition: opacity .15s; }
  .app:hover .share, .share:focus-visible { opacity: 1; }
  @media (hover: none) { .share { opacity: 1; } }
  .desc { margin: 0; font-size: 13px; line-height: 1.5; color: var(--text-2); display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .foot { margin-top: auto; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding-top: 12px; border-top: 1px solid var(--line-soft); }
  .who { display: inline-flex; align-items: center; gap: 7px; font-size: 12px; color: var(--muted); min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .when { font-size: 12px; color: var(--faint); white-space: nowrap; }
  .start { display: grid; grid-template-columns: 220px minmax(0, 1fr); gap: 32px; padding: 32px; align-items: center; }
  .start-art { display: flex; gap: 12px; justify-content: center; padding: 28px 0; border-radius: 12px; background: radial-gradient(120% 90% at 50% 0%, #1A1C20, #111214); border: 1px solid var(--line-soft); }
  .start-art :global(.tile:nth-child(2)) { transform: translateY(-10px); }
  .start-body { display: flex; flex-direction: column; gap: 12px; max-width: 560px; }
  .start-body h2 { font-size: 17px; letter-spacing: -0.01em; }
  @media (max-width: 760px) { .start { grid-template-columns: 1fr; padding: 22px; gap: 20px; } .search { width: 100%; } }
</style>
