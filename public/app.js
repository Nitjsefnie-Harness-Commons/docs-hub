// docs-hub SPA — hash-routed screens, live backend data.
// Routes:
//   #/                  → index
//   #/d/<slug>          → doc viewer (chrome + iframe)
//   #/d/<slug>/v<n>     → doc viewer at specific version
//   #/d/<slug>/versions → version history, ?from=<n> its page from v<n> down

/* global fmtBytes, age, countdown, refreshAges, absTime, esc, formatChip, visitMeta */
/* global apiSlug, fetchJSON, apiFetch, showSignIn, signedOut, FILTER, setSort, applyFilters */
/* global keepFocus, say, arrive */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ── data layer ──

const SITE = location.host || 'docs-hub';   // a page opened from a file has no host
let _docs = null;        // cached GET /api/list
const _versions = new Map();  // slug → { at, rows }: version rows by number, read since the publish at `at`
                              // a Map: the URL gives the slug, and `__proto__`
                              // as an object's key writes the prototype.
const LOG_PAGE = 100;    // versions on one page of the log
let _whoami = null;      // cached GET /api/whoami
let _lastSig = null;     // signature of the currently-rendered screen (poll gate)
let _renders = 0;        // renders begun: only the newest may draw

async function loadDocs(force = false) {
  if (_docs === null || force) {
    const j = await fetchJSON('/api/list');
    _docs = j.docs || [];
  }
  return _docs;
}

const findDoc = (slug) => (_docs || []).find((d) => d.slug === slug);
const findVersion = (slug, n) => _versions.get(slug)?.rows.get(n);

// The numbers of the versions a route shows, newest first. They run from 1 to the latest without a gap.
function shownVersions(route) {
  const latest = findDoc(route.slug)?.latest_version ?? 0;
  const top = route.name === 'versions' ? Math.min(route.from ?? latest, latest) : route.version ?? latest;
  return Array.from({ length: Math.min(route.name === 'versions' ? LOG_PAGE : 1, top) }, (_, i) => top - i);
}

async function fetchVersions(slug, top, limit) {
  try {
    const before = top ? `&before=${top + 1}` : '';
    return (await fetchJSON(`/api/versions/${apiSlug(slug)}?limit=${limit}${before}`)).versions || [];
  } catch (e) {
    if (signedOut) throw e;
    return [];
  }
}

// `early` holds rows asked for before the index was known, so they may be newer or older than it.
async function loadVersions(route, early = []) {
  const doc = findDoc(route.slug);
  if (!doc) return;
  const held = _versions.get(route.slug);
  const now = held?.at === doc.updated_at ? held : { at: doc.updated_at, rows: new Map() };
  const keep = (rows) => rows.forEach((v) => now.rows.set(v.version, v));
  // A publish gives the document and its version one time; under another the slug started over.
  keep(early.filter((v) => v.version !== doc.latest_version || v.created_at === doc.updated_at));
  const shown = shownVersions(route);
  if (shown.some((n) => !now.rows.has(n))) keep(await fetchVersions(route.slug, shown[0], shown.length));
  if (now.rows.size) _versions.set(route.slug, now);   // after a failure the old rows stay
}

async function loadWhoami(force = false) {
  if (_whoami === null || force) {
    try { _whoami = await fetchJSON('/api/whoami'); }
    catch { _whoami = _whoami || { user_id: null }; }
  }
  return _whoami;
}

// ── utilities ──

function uniq(arr) { return [...new Set(arr)]; }

// ── screens ──

function renderTopbar(opts = {}) {
  const crumbs = opts.crumbs || [];
  const crumbHtml = crumbs
    .map((c, i) => {
      const piece = c.href
        ? `<a href="${esc(c.href)}">${esc(c.label)}</a>`
        : `<span class="here">${esc(c.label)}</span>`;
      return (i ? '<span class="sep">/</span>' : '') + piece;
    })
    .join('');
  const who = esc(_whoami && _whoami.user_id != null ? _whoami.user_id : '—');
  return `
    <header class="topbar">
      <a href="#/" class="brand" style="color:inherit">
        <span class="prompt">$</span>
        <span class="host">${esc(SITE)}</span>
        <span class="cursor"></span>
      </a>
      <div class="crumbs">${crumbHtml}</div>
      <div class="meta">
        <span>user <span class="who">${who}</span></span>
        <span class="dot">·</span>
        <a href="/logout" title="Sign out">logout</a>
      </div>
    </header>
  `;
}

function renderIndex() {
  const docs = applyFilters(_docs);
  const total = _docs.length;
  const allProjects = uniq(_docs.map((d) => d.project).filter(Boolean)).sort();
  const allAgents   = uniq(_docs.map((d) => d.posted_by)).sort();
  const allTags     = uniq(_docs.flatMap((d) => d.tags)).sort();

  const opt = (val, label, sel) =>
    `<option value="${esc(val)}" ${val === sel ? 'selected' : ''}>${esc(label)}</option>`;

  const headers = [
    { key: 'title',   label: 'Title / Slug' },
    { key: 'project', label: 'Project' },
    { key: 'tags',    label: 'Tags' },
    { key: 'agent',   label: 'Agent' },
    { key: 'updated', label: 'Updated' },
    { key: 'version', label: 'Ver' },
    { key: 'size',    label: 'Size', align: 'right' },
    { key: 'visits',  label: 'Visits', align: 'right' },
  ];

  const headHtml = headers
    .map((h) => {
      const active = FILTER.sort === h.key;
      const glyph = active ? (FILTER.sortDir === 'asc' ? '▲' : '▼') : '▼';
      const cls = active ? '' : 'inactive';
      const style = h.align === 'right' ? 'text-align:right' : '';
      const sorted = active ? `aria-sort="${FILTER.sortDir}ending"` : '';
      const titleAttr = active
        ? `title="sort by ${h.label.toLowerCase()} — reverse"`
        : `title="sort by ${h.label.toLowerCase()}"`;
      return `<th class="${cls}" style="${style}" ${sorted} ${titleAttr}><button type="button" data-sort="${h.key}">${esc(h.label)}<span class="arrow">${glyph}</span></button></th>`;
    })
    .join('');

  const rowHtml = docs.length
    ? docs
        .map((d) => {
          const size = d.byte_size ? fmtBytes(d.byte_size) : '';
          const fmt = formatChip(d.format);
          const ttl = d.expires_at
            ? `<span class="ttl" title="expires ${esc(absTime(d.expires_at))} UTC">⏳ ${countdown(d.expires_at)}</span>`
            : '';
          return `
            <tr data-slug="${esc(d.slug)}">
              <td class="title-cell">
                <a class="t" href="#/d/${esc(d.slug)}">${esc(d.title)}</a>
                <div class="slug"><span class="prompt">›</span>${esc(d.slug)}${fmt}${ttl}</div>
              </td>
              <td class="proj">${esc(d.project || '—')}</td>
              <td class="tags">${d.tags.map((t) => `<button type="button" class="tag" data-tag="${esc(t)}" aria-pressed="${FILTER.tag === t}">${esc(t)}</button>`).join('')}</td>
              <td class="agent">${esc(d.posted_by)}</td>
              <td class="upd">
                <span class="rel">${age(d.updated_at)}</span>
                <span class="abs">${absTime(d.updated_at)} UTC</span>
              </td>
              <td class="ver">
                <a class="v" href="#/d/${esc(d.slug)}">v${d.latest_version}</a>
                <a class="hist" href="#/d/${esc(d.slug)}/versions" title="version history">log →</a>
              </td>
              <td class="size tnum">${size}</td>
              <td class="visits tnum">
                <span class="count">${d.visits}</span>
                ${d.last_visited_at ? `<span class="last" title="${esc(absTime(d.last_visited_at))} UTC">${age(d.last_visited_at)}</span>` : ''}
              </td>
            </tr>
          `;
        })
        .join('')
    : `<tr class="empty"><td colspan="${headers.length}">no docs match these filters · <a href="#" id="clear-filters">clear all</a></td></tr>`;

  return `
    ${renderTopbar({ crumbs: [{ label: 'index' }] })}
    <main class="main">
      <div class="filterbar">
        <div class="field">
          <label class="label" for="f-q">search</label>
          <input id="f-q" placeholder="title or slug…" value="${esc(FILTER.q)}" autocomplete="off">
        </div>
        <div class="field select">
          <label class="label" for="f-project">project</label>
          <select id="f-project">
            <option value="">all</option>
            ${allProjects.map((p) => opt(p, p, FILTER.project)).join('')}
          </select>
        </div>
        <div class="field select">
          <label class="label" for="f-agent">agent</label>
          <select id="f-agent">
            <option value="">all</option>
            ${allAgents.map((a) => opt(a, a, FILTER.agent)).join('')}
          </select>
        </div>
        <div class="field select">
          <label class="label" for="f-tag">tag</label>
          <select id="f-tag">
            <option value="">all</option>
            ${allTags.map((t) => opt(t, '#' + t, FILTER.tag)).join('')}
          </select>
        </div>
        <div class="count"><b class="accent">${docs.length}</b> / ${total} docs</div>
      </div>
      <table class="docs-table">
        <thead><tr>${headHtml}</tr></thead>
        <tbody>${rowHtml}</tbody>
      </table>
    </main>
  `;
}

function wireIndex() {
  $('#f-q')?.addEventListener('input', (e) => filterBy({ q: e.target.value }));
  $('#f-project')?.addEventListener('change', (e) => filterBy({ project: e.target.value }));
  $('#f-agent')?.addEventListener('change', (e) => filterBy({ agent: e.target.value }));
  $('#f-tag')?.addEventListener('change', (e) => filterBy({ tag: e.target.value }));
  wireDocsTable();
}

function filterBy(change) {
  Object.assign(FILTER, change);
  render();
  say(`${applyFilters(_docs).length} of ${_docs.length} docs`, 700);   // once the typing pauses
}

function wireDocsTable() {
  $$('button[data-sort]').forEach((button) =>
    button.addEventListener('click', () => { setSort(button.dataset.sort); render(); }),
  );
  $$('.docs-table .tag[data-tag]').forEach((el) =>
    el.addEventListener('click', () => filterBy({ tag: FILTER.tag === el.dataset.tag ? '' : el.dataset.tag })),
  );
  $('#clear-filters')?.addEventListener('click', (e) => {
    e.preventDefault();
    $('#f-q').focus();   // the link goes with the empty result
    filterBy({ q: '', project: '', agent: '', tag: '' });
  });
}

// Leaves the filters alone: a new one would close a list the reader has open.
function redrawDocsTable() {
  const next = document.createElement('div');
  next.innerHTML = renderIndex();
  for (const part of ['.docs-table', '.filterbar .count']) $(part).replaceWith($(part, next));
  wireDocsTable();
  _lastSig = sigIndex();
}

function renderDocViewer(slug, requestedVersion) {
  const doc = findDoc(slug);
  if (!doc) return renderNotFound('/d/' + slug);

  const latest = doc.latest_version;
  const ver = requestedVersion ?? latest;
  const v = findVersion(slug, ver);
  if (!v) return renderNotFound('/d/' + slug + '/v' + ver);

  const isStale = ver !== latest;

  const crumbs = [
    { label: 'index', href: '#/' },
    { label: doc.project || '—' },
    { label: slug.split('/').slice(1).join('/') || slug, href: '#/d/' + slug },
  ];

  return `
    ${renderTopbar({ crumbs })}
    <div class="docview">
      <div class="docchrome">
        <div class="left">
          <div class="title-row">
            <h1 class="title" id="title" tabindex="-1">${esc(doc.title)}</h1>
            <div class="vtag ${isStale ? 'stale stale-warn' : ''}">v${v.version}</div>
          </div>
          <div class="meta">
            <span class="slug"><span class="prompt">›</span>${esc(slug)}</span>
            <span class="dot">·</span>
            <span>by <span class="agent">${esc(v.posted_by)}</span></span>
            <span class="dot">·</span>
            <span>${age(v.created_at)} · ${absTime(v.created_at)} UTC</span>
            <span class="dot">·</span>
            <span>${fmtBytes(v.byte_size)}</span>
            <span class="dot">·</span>
            <span title="${esc(v.sha256)}">sha ${esc(v.sha256.slice(0, 10))}…</span>
            <span class="dot">·</span>
            <span id="visit-meta">${visitMeta(doc)}</span>
          </div>
        </div>
        <div class="actions">
          <div class="nav-arrows">
            <button ${ver > 1 ? `onclick="location.hash='#/d/${esc(slug)}/v${ver - 1}'"` : 'aria-disabled="true"'} title="older version">←</button>
            <span class="which" title="version ${v.version} of ${latest}">v${v.version} / v${latest}</span>
            <button ${ver < latest ? `onclick="location.hash='#/d/${esc(slug)}/v${ver + 1}'"` : 'aria-disabled="true"'} title="newer version">→</button>
          </div>
          ${isStale ? `<a class="btn accent" href="#/d/${esc(slug)}">latest →</a>` : ''}
          <a class="btn" href="#/d/${esc(slug)}/versions">log <span class="kbd">L</span></a>
          <a class="btn" href="/d/${esc(apiSlug(slug))}/v${v.version}" target="_blank" rel="noopener" title="the document on its own page, where all of it prints">open ↗</a>
          <button class="btn" id="copy-link" title="copy permalink">⎘ link</button>
          <button class="btn ${doc.public ? 'accent' : ''}" id="toggle-public"
                  title="${doc.public ? 'public — anyone can read /d/' + esc(slug) + ' without logging in; click to make private' : 'private — click to let anyone read /d/' + esc(slug)}">
            ${doc.public ? '◉ public' : '○ private'}
          </button>
          ${doc.public ? `<button class="btn" id="copy-public" title="copy public direct URL">⎘ public url</button>` : ''}
          ${formatChip(v.format)}
          ${doc.expires_at ? `<span class="ttl" title="expires ${esc(absTime(doc.expires_at))} UTC">⏳ expires ${countdown(doc.expires_at)}</span>` : ''}
        </div>
      </div>
      <div class="artifact-frame">
        <iframe id="artifact" title="${esc(doc.title)}" sandbox="allow-scripts allow-modals allow-downloads allow-popups allow-popups-to-escape-sandbox allow-top-navigation-by-user-activation" allow="clipboard-write" src="/d/${esc(apiSlug(slug))}/v${v.version}"></iframe>
      </div>
    </div>
  `;
}

function wireDocViewer(slug) {
  const copyOnClick = (sel, urlOf) => $(sel)?.addEventListener('click', (e) => {
    const btn = e.currentTarget;
    if (navigator.clipboard) navigator.clipboard.writeText(urlOf()).catch(() => {});
    const old = btn.innerHTML;
    btn.innerHTML = '✓ copied';
    setTimeout(() => (btn.innerHTML = old), 1200);
  });
  copyOnClick('#copy-link', () => location.href);
  copyOnClick('#copy-public', () => location.origin + '/d/' + apiSlug(slug));
  $('#toggle-public')?.addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    const doc = findDoc(slug);
    if (!doc || btn.ariaDisabled) return;
    btn.ariaDisabled = 'true';   // `disabled` would drop the focus
    try {
      const r = await apiFetch('/api/doc/' + apiSlug(slug) + '/public', {
        method: 'POST',
        headers: { 'content-type': 'application/json', accept: 'application/json' },
        body: JSON.stringify({ public: !doc.public }),
      });
      if (r.ok) {
        await loadDocs(true);   // drop the stale flag from the cached list
        render();
        say(findDoc(slug)?.public ? 'public, anyone can read it without signing in' : 'private');
      }
      showSignIn();
    } finally {
      btn.ariaDisabled = null;
    }
  });
  // After the session ends the frame gets the sign-in page, which cannot sign in from there.
  $('#artifact')?.addEventListener('load', () => loadWhoami(true).then(showSignIn));
  document.addEventListener('keydown', _docKeydown);
}
const _docKeydown = (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || e.target.matches('input, textarea, select')) return;
  if (e.key === 'l' || e.key === 'L') {
    const m = location.hash.match(/^#\/d\/(.+?)(?:\/v\d+|\/versions)?$/);
    if (m) location.hash = '#/d/' + m[1] + '/versions';
  }
};

function renderVersions(route) {
  const slug = route.slug;
  const doc = findDoc(slug);
  if (!doc) return renderNotFound('/d/' + slug + '/versions');
  const latest = doc.latest_version;
  const shown = shownVersions(route), top = shown[0], last = shown.at(-1);
  const page = (from, label) => `<a class="btn" href="#/d/${esc(slug)}/versions${from < latest ? '?from=' + from : ''}">${label}</a>`;

  const crumbs = [
    { label: 'index', href: '#/' },
    { label: doc.project || '—' },
    { label: slug.split('/').slice(1).join('/') || slug, href: '#/d/' + slug },
    { label: 'versions' },
  ];

  const rows = shown.map((n) => findVersion(slug, n)).filter(Boolean)
    .map(
      (v) => `
      <div class="version-row" data-href="#/d/${esc(slug)}/v${v.version}">
        <div class="vtag ${v.version === latest ? 'latest' : ''}">v${v.version}</div>
        <div>
          <div class="who">${esc(v.posted_by)}${formatChip(v.format)}</div>
          <div class="sha" title="${esc(v.sha256)}">sha ${esc(v.sha256.slice(0, 16))}…</div>
        </div>
        <div class="when">
          ${age(v.created_at)}
          <span class="abs">${absTime(v.created_at)} UTC</span>
        </div>
        <div class="size tnum">${fmtBytes(v.byte_size)}</div>
        <div class="sha tnum">${esc(v.sha256.slice(0, 8))}</div>
        <div class="actions">
          <button class="render-btn" aria-label="render v${v.version}">render →</button>
        </div>
      </div>
    `,
    )
    .join('');

  return `
    ${renderTopbar({ crumbs })}
    <main class="main">
      <div class="version-head">
        <div>
          <h1 id="title" tabindex="-1">${esc(doc.title)}</h1>
          <div class="sub"><span class="prompt">›</span>${esc(slug)} · ${latest} version${latest === 1 ? '' : 's'}${shown.length < latest ? ` · v${top} to v${last}` : ''}</div>
        </div>
        <div class="version-actions">
          ${top < latest ? page(top + LOG_PAGE, '← newer') : ''}
          ${last > 1 ? page(last - 1, 'older →') : ''}
          <a class="btn" href="#/d/${esc(slug)}">view latest →</a>
          <a class="btn" href="#/">← back to index</a>
        </div>
      </div>
      <div class="version-list">${rows}</div>
    </main>
  `;
}

function wireVersions() {
  for (const row of $$('.version-row')) row.addEventListener('click', () => { location.hash = row.dataset.href; });
}

function renderNotFound(path) {
  return `
    ${renderTopbar({ crumbs: [{ label: '404' }] })}
    <div class="notfound">
      <div>
        <div class="code">4<span class="slash">/</span>4</div>
        <div class="path"><span class="prompt">›</span>${esc(path || location.hash.slice(1) || '/')}</div>
        <h2 id="title" tabindex="-1">No artifact under that slug.</h2>
        <p>The slug doesn't resolve to any published document, or that specific version doesn't exist yet. Re-publish from the agent CLI, or pick a different slug from the index.</p>
        <div class="actions">
          <a class="btn accent" href="#/">← back to index</a>
        </div>
      </div>
    </div>
  `;
}

function renderError(err) {
  return `
    ${renderTopbar({ crumbs: [{ label: 'error' }] })}
    <div class="notfound">
      <div>
        <div class="code">5<span class="slash">/</span>0<span class="slash">/</span>0</div>
        <h2 id="title" tabindex="-1">Couldn't load from the server.</h2>
        <p>${esc(String((err && err.message) || err))}</p>
        <div class="actions">
          <a class="btn accent" href="#/">← back to index</a>
        </div>
      </div>
    </div>
  `;
}

// ── poll signatures ──
// The server-driven state a screen shows: a poll redraws only when it changes.
// The index filter and sort stay out, because no poll changes them.

function sigIndex() {
  // '|' / '\n' are safe delimiters: slugs and ISO timestamps never contain them.
  return (_docs || [])
    .map((d) => d.slug + '|' + d.latest_version + '|' + d.updated_at +
                '|' + (d.expires_at || '') +
                '|' + d.visits + '|' + (d.last_visited_at || ''))
    .join('\n');
}

function sigVersions(route) {
  return findDoc(route.slug)?.latest_version + '\n' +
    shownVersions(route).map((n) => findVersion(route.slug, n)?.created_at).join('\n');
}

// Keys off the ONE version on screen: a route pinned to /v<n> stays at n, a bare
// slug follows latest. Its time is in it, so a poll replaces the not-found
// screen once the version loads, and a document whose slug started over.
function sigViewer(route) {
  const doc = findDoc(route.slug);
  const shown = route.version ?? (doc && doc.latest_version) ?? '?';
  return shown + '|' + (doc && doc.public ? 'pub' : 'priv') +
    '|' + findVersion(route.slug, shown)?.created_at;
}

// sigViewer leaves the visit figures out: a re-render reloads the iframe, itself a visit, forever.
function refreshVisitMeta(slug) {
  const el = $('#visit-meta');
  const doc = findDoc(slug);
  if (el && doc) el.innerHTML = visitMeta(doc);
}

function currentSig(route) {
  if (route.name === 'index') return sigIndex();
  if (route.name === 'versions') return sigVersions(route);
  if (route.name === 'viewer') return sigViewer(route);
  return null;
}

// ── router ──

function parseRoute() {
  const h = location.hash.replace(/^#/, '') || '/';
  if (h === '/' || h === '') return { name: 'index' };
  if (h === '/404') return { name: '404' };
  let m = h.match(/^\/d\/(.+?)\/versions(?:\?from=(\d+))?$/);
  if (m) return { name: 'versions', slug: m[1], from: Number(m[2]) || null };
  m = h.match(/^\/d\/(.+?)\/v(\d+)$/);
  if (m) return { name: 'viewer', slug: m[1], version: Number(m[2]) };
  m = h.match(/^\/d\/(.+)$/);
  if (m) return { name: 'viewer', slug: m[1], version: null };
  return { name: '404' };
}

async function render() {
  document.removeEventListener('keydown', _docKeydown);
  const mine = ++_renders;
  const route = parseRoute();
  const root = $('#app');
  // No initializer: every branch below, including the catch, assigns it.
  let html;
  let failed = false;
  try {
    // What the address already tells is asked for at once, not after the index.
    const early = route.slug && _docs === null
      ? fetchVersions(route.slug, route.version ?? route.from, route.name === 'versions' ? LOG_PAGE : 1) : [];
    const [, , rows] = await Promise.all([loadWhoami(), route.name !== '404' && loadDocs(), early]);
    if (route.slug) await loadVersions(route, rows);
    if (route.name === 'index') html = renderIndex();
    else if (route.name === 'versions') html = renderVersions(route);
    else if (route.name === 'viewer') html = renderDocViewer(route.slug, route.version);
    else html = renderNotFound();
  } catch (e) {
    html = signedOut ? renderTopbar() : renderError(e);
    failed = true;
  }
  if (mine !== _renders) return;   // the reader went on while this one loaded
  keepFocus(() => { root.innerHTML = html; });
  showSignIn();
  if (!signedOut) arrive([route.name, route.slug, route.from].join('|'), $('.which')?.title || '');
  switch (route.name) {
    case 'index':    wireIndex(); break;
    case 'versions': wireVersions(); break;
    case 'viewer':   wireDocViewer(route.slug); break;
  }
  document.title =
    ({
      versions: 'versions · docs',
      viewer: (findDoc(route.slug)?.title || route.slug) + ' · docs',
      '404': '404 · docs',
    })[route.name] || SITE;
  _lastSig = failed ? null : currentSig(route);   // null: the next good poll redraws
}

// ── poll loop ──
// Each tick fetches the current screen's data again. It pauses while the tab is
// hidden and fires at once when the tab is shown.

const POLL_MS = 30_000;

function indexFilterFocused() {
  const el = document.activeElement;
  return !!(el && el.closest && el.closest('.filterbar'));
}

function maybeRerender() {
  const route = parseRoute();                   // the reader may have moved on during the tick
  if (currentSig(route) === _lastSig) return;   // signature gate: nothing changed
  if (route.name === 'index' && indexFilterFocused()) redrawDocsTable();
  else render();                                // both stamp _lastSig again
}

async function pollTick() {
  if (document.visibilityState === 'hidden') return;
  const route = parseRoute();
  try {
    if (route.name !== '404') {
      await loadDocs(true);
      if (route.slug) await loadVersions(route);   // asks only for what a publish changed
      refreshVisitMeta(route.slug);
      maybeRerender();
    }
  } catch {
    // A failed tick is skipped and the next one recovers: no error view for a blip.
  }
  refreshAges();
  showSignIn();
}

function startPolling() {
  setInterval(pollTick, POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') pollTick();
  });
}

window.addEventListener('hashchange', render);
window.addEventListener('DOMContentLoaded', render);
window.addEventListener('DOMContentLoaded', startPolling);
