<script>
  import Icon from './Icon.svelte';
  // An app's mark: a tinted tile with the glyph its manifest names, or its first letter.
  let { title = '', icon = '', size = 44 } = $props();
  const GLYPH = { checklist: 'checklist', list: 'checklist', todo: 'checklist', tasks: 'checklist', chart: 'chart', graph: 'chart',
    dashboard: 'grid', grid: 'grid', calendar: 'calendar', schedule: 'calendar', code: 'code', doc: 'doc', document: 'doc',
    notes: 'doc', users: 'users', team: 'users', people: 'users', search: 'search', lock: 'lock', db: 'db', data: 'db' };
  const TINTS = [['#2A2214', '#F2A93B', '#5A4320'], ['#1F2235', '#8AA4FF', '#343B63'], ['#1E2A24', '#4CC38A', '#2D4A3B'],
    ['#2A1F2E', '#D59BE6', '#4B3352'], ['#2E1D18', '#E5765C', '#5A3024']];
  const hash = (s) => [...s].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7);
  const glyph = $derived(GLYPH[(icon || '').toLowerCase()]);
  const tint = $derived(TINTS[hash(title || icon || '?') % TINTS.length]);
  const letter = $derived(((title || '?').trim()[0] || '?').toUpperCase());
</script>

<span class="tile" aria-hidden="true"
  style="width:{size}px;height:{size}px;border-radius:{Math.round(size * 0.28)}px;background:linear-gradient(160deg,{tint[0]},#121316 130%);color:{tint[1]};box-shadow:inset 0 0 0 1px {tint[2]}">
  {#if glyph}<Icon name={glyph} size={Math.round(size * 0.46)} />{:else}<span class="l" style="font-size:{Math.round(size * 0.42)}px">{letter}</span>{/if}
</span>

<style>
  .tile { display: inline-flex; align-items: center; justify-content: center; flex: none; }
  .l { font-weight: 600; letter-spacing: -0.02em; line-height: 1; }
</style>
