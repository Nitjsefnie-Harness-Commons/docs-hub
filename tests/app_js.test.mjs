// Loads the real public/index.html and public/app.js in jsdom, with
// /api/whoami and /api/list stubbed, and checks the index route renders.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { JSDOM, requestInterceptor } from 'jsdom';

const INDEX = new URL('../public/index.html', import.meta.url);

const API = {
  '/api/whoami': { ok: true, principal: 'human', user_id: 'reader' },
  '/api/list': { ok: true, docs: [{
    slug: 'plans/q4', title: 'Q4 plan', tags: ['plan'], project: 'hub',
    updated_at: '2026-10-01T12:00:00+00:00', latest_version: 2,
    posted_by: 'agent-a', byte_size: 2048, format: 'html', public: false, expires_at: null,
    visits: 3, last_visited_at: '2026-10-02T08:30:00+00:00',
  }] },
  '/api/versions/plans/q4': { ok: true, versions: [{
    version: 2, posted_by: 'agent-a', created_at: '2026-10-01T12:00:00+00:00',
    byte_size: 2048, sha256: 'a'.repeat(64), format: 'html',
  }] },
};

function stubFetch(url, api = API) {
  const [path, query] = url.split('?');
  let body = api[path];
  if (body?.versions) {
    const ask = new URLSearchParams(query);
    const below = body.versions.filter((v) => v.version < (ask.get('before') ?? Infinity));
    body = { ...body, versions: below.slice(0, ask.get('limit')) };
  }
  return Promise.resolve(body
    ? new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
    : new Response('{}', { status: 404 }));
}

const pause = (ms = 10) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(ready) {
  const deadline = Date.now() + 5000;
  while (!ready() && Date.now() < deadline) await pause();
}

async function loadPage(t, hash, api = API, asked = []) {
  const dom = await JSDOM.fromFile(fileURLToPath(INDEX), {
    url: INDEX.href + hash,
    runScripts: 'dangerously',
    // jsdom reads file: URLs before any interceptor runs, so this answers only
    // network loads, such as the font stylesheet, with empty CSS.
    resources: {
      interceptors: [requestInterceptor(() => new Response('', { headers: { 'content-type': 'text/css' } }))],
    },
    beforeParse(window) {
      window.fetch = (url) => { asked.push(url); return stubFetch(url, api); };
    },
  });
  t.after(() => dom.window.close());
  const app = dom.window.document.getElementById('app');
  await until(() => app.firstElementChild);
  return dom.window;
}

test('filtering preserves the search caret and selection, and Forward to a document works from there', async (t) => {
  const { document, Event, location } = await loadPage(t, '#/');
  let field = document.getElementById('f-q');
  field.focus();
  for (const [value, range, matches] of [['xplan', [1, 1, 'none'], 0], ['plan', [1, 3, 'backward'], 1]]) {
    field.value = value;
    field.setSelectionRange(...range);
    field.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise((resolve) => setImmediate(resolve));
    field = document.getElementById('f-q');
    assert.equal(document.activeElement, field);
    assert.deepEqual([field.selectionStart, field.selectionEnd, field.selectionDirection], range);
    assert.equal(document.querySelectorAll('.docs-table a.t').length, matches);
  }
  location.hash = '#/d/plans/q4';
  await until(() => document.title === 'Q4 plan · docs');
  assert.deepEqual([document.title, document.activeElement.id], ['Q4 plan · docs', 'title']);
});

for (const [name, hash] of [['the empty hash', ''], ['the hash', '#/']]) {
  test(`${name} ${JSON.stringify(hash)} renders the document index`, async (t) => {
    const { document } = await loadPage(t, hash);
    assert.equal(document.title, 'docs-hub');
    assert.equal(document.querySelector('.topbar .host').textContent, 'docs-hub');
    const link = document.querySelector('#app a.t[href="#/d/plans/q4"]');
    assert.ok(link, 'the index lists the stubbed document');
    assert.equal(link.textContent, 'Q4 plan');
  });
}

test('the index shows the visit count and the last visit', async (t) => {
  const api = structuredClone(API);
  api['/api/list'].docs.push({
    ...api['/api/list'].docs[0],
    slug: 'plans/unread', title: 'Unread', visits: 0, last_visited_at: null,
  });
  const { document } = await loadPage(t, '#/', api);
  const cell = (slug) => document.querySelector(`a.t[href="#/d/${slug}"]`)
    .closest('tr').querySelector('td.visits');
  assert.equal(cell('plans/q4').querySelector('.count').textContent, '3');
  assert.equal(cell('plans/q4').querySelector('.last').title, '2026-10-02 08:30 UTC');
  assert.match(cell('plans/q4').querySelector('.last').textContent, /ago$/);
  assert.equal(cell('plans/unread').textContent.trim(), '0');

  const titles = () => [...document.querySelectorAll('a.t')].map((a) => a.textContent);
  document.querySelector('button[data-sort="visits"]').focus();
  document.activeElement.click();
  await pause();
  assert.deepEqual(titles(), ['Q4 plan', 'Unread']);
  assert.equal(document.activeElement.dataset.sort, 'visits', 'the redraw keeps the focus');
  document.querySelector('button[data-sort="visits"]').click();
  await pause();
  assert.deepEqual(titles(), ['Unread', 'Q4 plan']);
});

test('the index names its filters and gives each column a sort button', async (t) => {
  const { document } = await loadPage(t, '#/');
  for (const [id, name] of [['q', 'search'], ['project', 'project'], ['agent', 'agent'], ['tag', 'tag']]) {
    assert.equal(document.getElementById(`f-${id}`).labels[0].textContent, name);
  }
  const sorted = () => [...document.querySelectorAll('th[aria-sort]')].map((th) => [th.textContent, th.getAttribute('aria-sort')]);
  assert.deepEqual(sorted(), [['Updated▼', 'descending']]);
  const heads = () => [...document.querySelectorAll('th > button[type="button"][data-sort]')].map((button) => button.textContent);
  assert.deepEqual(heads(), ['Title / Slug▼', 'Project▼', 'Tags▼', 'Agent▼', 'Updated▼', 'Ver▼', 'Size▼', 'Visits▼']);
  document.querySelector('button[data-sort="title"]').click();
  await pause();
  assert.equal(heads()[0], 'Title / Slug▲');
  assert.deepEqual(sorted(), [['Title / Slug▲', 'ascending']]);
});

test('the search ignores a trailing space, case and accents', async (t) => {
  const api = structuredClone(API);
  api['/api/list'].docs.push({ ...API['/api/list'].docs[0], slug: 'notes/cafe', title: 'Café résumé' });
  const { document, Event } = await loadPage(t, '#/', api);
  for (const [text, found] of [['plan ', ['Q4 plan']], ['RESUME', ['Café résumé']], ['notes/CAFÉ', ['Café résumé']], [' ', ['Q4 plan', 'Café résumé']]]) {
    const field = document.getElementById('f-q');
    field.value = text;
    field.dispatchEvent(new Event('input'));
    await pause();
    assert.deepEqual([...document.querySelectorAll('a.t')].map((a) => a.textContent), found, text);
  }
});

test('a redraw of the index leaves the focus on the control that had it', async (t) => {
  const api = structuredClone(API);
  const { document, Event, pollTick } = await loadPage(t, '#/', api);
  const row = 'tr[data-slug="plans/q4"] ';
  const acts = {
    '#f-project': (el) => { el.value = 'hub'; el.dispatchEvent(new Event('change')); },
    [row + '.tag']: (el) => el.click(),
    [row + 'a.t']: pollTick, [row + 'a.v']: pollTick, [row + 'a.hist']: pollTick, 'a.brand': pollTick,
  };
  for (const [selector, act] of Object.entries(acts)) {
    const before = document.querySelector(selector);
    before.focus();
    api['/api/list'].docs[0].visits++;
    await act(before);
    await pause();
    assert.notEqual(document.querySelector(selector), before, selector);
    assert.equal(document.activeElement, document.querySelector(selector), selector);
  }
  assert.equal(document.querySelector('td.visits .count').textContent, '9', 'six polls or choices, each with a visit');
  assert.equal(document.querySelector(row + '.tag').getAttribute('aria-pressed'), 'true');
  assert.equal(document.getElementById('f-tag').value, 'plan');
});

test('a poll redraws the list under a filter in use and leaves the filter itself', async (t) => {
  const api = structuredClone(API);
  const { document, pollTick } = await loadPage(t, '#/', api);
  const filter = document.getElementById('f-project');
  filter.focus();
  api['/api/list'].docs.push({ ...API['/api/list'].docs[0], slug: 'plans/q5', title: 'Q5 plan' });
  await pollTick();
  assert.equal(document.activeElement, filter);
  assert.match(document.querySelector('.filterbar .count').textContent, /2 \/ 2/);
  document.querySelector('button[data-sort="title"]').click();
  await pause();
  assert.deepEqual([...document.querySelectorAll('a.t')].map((a) => a.textContent), ['Q4 plan', 'Q5 plan']);
});

test('a filter says how many documents it leaves once the typing pauses', async (t) => {
  const { document, Event } = await loadPage(t, '#/');
  const status = document.getElementById('status');
  const field = document.getElementById('f-q');
  field.value = 'zzz';
  field.dispatchEvent(new Event('input'));
  await pause(50);
  assert.equal(status.textContent, '', 'not while the reader types');
  await until(() => status.textContent);
  assert.equal(status.textContent, '0 of 1 docs');
  document.getElementById('clear-filters').click();
  await until(() => status.textContent !== '0 of 1 docs');
  assert.deepEqual([status.textContent, document.activeElement.id], ['1 of 1 docs', 'f-q']);
});

test('the focus and the spoken status follow the reader through a document', async (t) => {
  const api = structuredClone(API);
  api['/api/doc/plans/q4/public'] = { ok: true };
  const { versions } = api['/api/versions/plans/q4'];
  versions.push({ ...versions[0], version: 1 });
  const { document } = await loadPage(t, '#/', api);
  const status = document.getElementById('status');
  for (const [selector, words, focus] of [
    ['a.t', 'version 2 of 2', 'h1.title'],
    ['[title="older version"]', 'version 1 of 2', '[title="older version"][aria-disabled]'],
    ['.actions .accent', 'version 2 of 2', '[title="older version"]'],   // "latest" is gone
    ['#toggle-public', 'public, anyone can read it without signing in', '#toggle-public.accent'],
    ['.actions a[href$="/versions"]', '', '.version-head h1'],
  ]) {
    api['/api/list'].docs[0].public = selector === '#toggle-public';
    document.querySelector(selector).focus();
    document.activeElement.click();
    await until(() => status.textContent === words && document.activeElement.matches(focus));
    assert.deepEqual([status.textContent, document.activeElement], [words, document.querySelector(focus)], selector);
  }
  const names = [...document.querySelectorAll('.render-btn')].map((el) => el.ariaLabel);
  assert.deepEqual(names, ['render v2', 'render v1']);
});

const unauthorized = () => Promise.resolve(new Response('{"ok":false}', { status: 401 }));

test('an expired session asks for a new sign-in instead of denying the document exists', async (t) => {
  const window = await loadPage(t, '#/');
  const { document, location, fetch } = window;
  window.fetch = unauthorized;
  location.hash = '#/d/plans/q4';
  await pause(50);
  const app = document.getElementById('app');
  assert.doesNotMatch(app.textContent, /No artifact under that slug|Couldn't load/);
  assert.equal(app.querySelector('a[href^="/login"]').getAttribute('href'), '/login?next=%2F%23%2Fd%2Fplans%2Fq4');
  window.fetch = fetch;
  await window.pollTick();
  await pause(50);
  assert.ok(document.getElementById('artifact'), 'the document opens once the session is back');
  assert.equal(document.getElementById('signed-out'), null);
});

for (const [name, act] of [
  ['a poll', (window) => window.pollTick()],
  ['the public button', (window) => window.document.getElementById('toggle-public').click()],
  ['a frame', (window) => window.document.getElementById('artifact').dispatchEvent(new window.Event('load'))],
]) {
  test(`${name} that finds the session expired says so above the document`, async (t) => {
    const window = await loadPage(t, '#/d/plans/q4');
    const { document } = window;
    const frame = document.getElementById('artifact');
    window.fetch = unauthorized;
    await act(window);
    await pause(20);
    assert.equal(document.querySelectorAll('#signed-out a[href^="/login"]').length, 1);
    assert.equal(document.getElementById('artifact'), frame, 'the document stays');
  });
}

test('the viewer names the document in the tab and links to it on its own, where all of it prints', async (t) => {
  const { document } = await loadPage(t, '#/d/plans/q4');
  assert.equal(document.title, 'Q4 plan · docs');
  assert.equal(document.getElementById('artifact').title, 'Q4 plan');
  assert.ok(document.querySelector('.docchrome a[href="/d/plans/q4/v2"]'));
});

test('a link in a framed document leaves the frame unless it stays in the document', async (t) => {
  const script = await readFile(new URL('../public/frame-links.js', import.meta.url), 'utf8');
  const targetAfterClick = (link, head = '') => {
    const { window } = new JSDOM(`${head}<p>${link}</p><script>${script}</script>`,
      { url: 'https://hub.test/d/a/v1', runScripts: 'dangerously' });
    t.after(() => window.close());
    window.document.addEventListener('click', (e) => e.preventDefault());
    window.document.querySelector('p > *').click();
    return window.document.querySelector('p > *').getAttribute('target');
  };
  for (const href of ['https://example.com/', '/d/b', 'mailto:a@example.com']) {
    assert.equal(targetAfterClick(`<a href="${href}">x</a>`), '_top', href);
  }
  for (const link of ['<a href="#part">x</a>', '<a href="/f" download>x</a>', '<a href="javascript:0">x</a>', '<b>x</b>']) {
    assert.equal(targetAfterClick(link), null, link);
  }
  assert.equal(targetAfterClick('<a href="/d/b" target="_blank">x</a>'), '_blank');
  assert.equal(targetAfterClick('<a href="/d/b">x</a>', '<base target="_blank">'), null);
});

test('a poll tick updates the viewer visit figures without reloading the iframe', async (t) => {
  const api = structuredClone(API);
  Object.assign(api['/api/list'].docs[0], { visits: 0, last_visited_at: null });
  const { document, pollTick } = await loadPage(t, '#/d/plans/q4', api);
  const figures = () => document.querySelector('.docchrome .meta #visit-meta');
  assert.equal(figures().textContent, '0 visits');
  const frame = document.getElementById('artifact');

  Object.assign(api['/api/list'].docs[0],
    { visits: 1, last_visited_at: '2026-10-02T08:30:00+00:00' });
  await pollTick();
  await pause();
  assert.match(figures().textContent, /^1 visit · last .+ ago$/);
  assert.equal(figures().querySelector('[title]').title, '2026-10-02 08:30 UTC');
  assert.equal(document.getElementById('artifact'), frame);
});

test('a document republished since its last view opens at its new version', async (t) => {
  const api = structuredClone(API);
  const { document, location, pollTick } = await loadPage(t, '#/d/plans/q4', api);
  location.hash = '#/';
  await until(() => document.querySelector('a.t'));
  api['/api/list'].docs[0].latest_version = 3;
  api['/api/versions/plans/q4'].versions.unshift({ ...API['/api/versions/plans/q4'].versions[0], version: 3 });
  await pollTick();
  await pause();
  document.querySelector('a.t').click();
  await until(() => document.getElementById('artifact'));
  assert.equal(document.getElementById('artifact')?.getAttribute('src'), '/d/plans/q4/v3');
});

test('a poll tick replaces the not-found screen once the version list loads', async (t) => {
  const { '/api/versions/plans/q4': versions, ...api } = structuredClone(API);
  const { document, pollTick } = await loadPage(t, '#/d/plans/q4', api);
  assert.ok(document.querySelector('.notfound'));
  api['/api/versions/plans/q4'] = versions;
  await pollTick();
  await pause();
  assert.equal(document.getElementById('artifact')?.getAttribute('src'), '/d/plans/q4/v2');
});

test('the ages and the time left move on while a document is open', async (t) => {
  const api = structuredClone(API);
  const now = Date.now();
  const at = (hours) => new Date(now + hours * 3_600_000).toISOString();
  Object.assign(api['/api/list'].docs[0], { updated_at: at(0), expires_at: at(9) });
  api['/api/versions/plans/q4'].versions[0].created_at = at(0);
  const { document, pollTick, Date: pageDate } = await loadPage(t, '#/d/plans/q4', api);
  const chrome = () => document.querySelector('.docchrome').textContent;
  assert.match(chrome(), /just now[^]*expires in 9h/);
  const frame = document.getElementById('artifact');
  pageDate.now = () => now + 5 * 3_600_000;
  await pollTick();
  await pause();
  assert.match(chrome(), /5h ago[^]*expires in 4h/);
  assert.equal(document.getElementById('artifact'), frame, 'the document itself is not reloaded');
});

test('a page asks at once for the versions it shows, and a poll for none that it has', async (t) => {
  const api = structuredClone(API);
  const [row] = api['/api/versions/plans/q4'].versions;
  api['/api/list'].docs[0].latest_version = 250;
  api['/api/versions/plans/q4'].versions = Array.from({ length: 250 }, (_, i) => ({ ...row, version: 250 - i }));
  const asked = [];
  const { document, location, pollTick } = await loadPage(t, '#/d/plans/q4/v120', api, asked);
  const first = ['/api/whoami', '/api/list', '/api/versions/plans/q4?limit=1&before=121'];
  assert.deepEqual(asked.slice(0, 3).sort(), first.sort());
  assert.match(document.querySelector('.which').title, /^version 120 of 250$/);
  for (const [button, next] of [['older', 119], ['newer', 120]]) {
    document.querySelector(`[title="${button} version"]`).click();
    await until(() => location.hash.endsWith(next) && document.querySelector('.which')?.title === `version ${next} of 250`);
    assert.equal(document.getElementById('artifact').getAttribute('src'), `/d/plans/q4/v${next}`);
  }
  location.hash = '#/d/plans/q4/versions';
  const rows = () => [...document.querySelectorAll('.version-row .vtag')].map((el) => el.textContent);
  for (const [top, last, links] of [[250, 151, ['older →']], [150, 51, ['← newer', 'older →']], [50, 1, ['← newer']]]) {
    await until(() => rows()[0] === `v${top}`);
    assert.deepEqual([rows()[0], rows().at(-1), rows().length], [`v${top}`, `v${last}`, top - last + 1]);
    const pages = [...document.querySelectorAll('.version-actions a[href*="/versions"]')];
    assert.deepEqual(pages.map((a) => a.textContent), links);
    pages.at(-1).click();
  }
  await until(() => rows()[0] === 'v150');
  asked.length = 0;
  await pollTick();
  assert.deepEqual(asked, ['/api/list']);
});

test('only a bare L opens the version log', async (t) => {
  const { document, location, KeyboardEvent } = await loadPage(t, '#/d/plans/q4');
  for (const [held, hash] of [['ctrlKey', ''], ['metaKey', ''], ['altKey', ''], ['shiftKey', '/versions']]) {
    document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'l', [held]: true }));
    assert.equal(location.hash, '#/d/plans/q4' + hash, held);
  }
});

// Holds back the answer for one path until the returned function is called.
function hold(window, path) {
  const { fetch } = window;
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  window.fetch = (url) => (url.split('?')[0] === path ? held.then(() => fetch(url)) : fetch(url));
  return release;
}

test('a document that arrives after the reader left is dropped', async (t) => {
  const window = await loadPage(t, '#/');
  const { document, location } = window;
  const release = hold(window, '/api/versions/plans/q4');
  location.hash = '#/d/plans/q4';
  await pause();
  location.hash = '#/';
  await pause();
  release();
  await pause(50);
  assert.equal(document.getElementById('artifact'), null);
  assert.ok(document.querySelector('.docs-table'));
});

test('a poll begun on the index does not reload the document opened meanwhile', async (t) => {
  const window = await loadPage(t, '#/');
  const { document, location } = window;
  const release = hold(window, '/api/list');
  const poll = window.pollTick();
  location.hash = '#/d/plans/q4';
  const frame = () => document.getElementById('artifact');
  await until(frame);
  const opened = frame();
  release();
  await poll;
  await pause(50);
  assert.ok(opened);
  assert.equal(frame(), opened);
});

for (const open of ['#/d/plans/q4', '#/']) {
  test(`a slug that starts over replaces the old document of the same number, seen from ${open}`, async (t) => {
    const api = structuredClone(API);
    const { document, location, pollTick } = await loadPage(t, '#/d/plans/q4', api);
    const frame = document.getElementById('artifact');
    location.hash = open;
    await pause();
    const time = '2026-10-03T12:00:00+00:00';
    api['/api/list'].docs[0].updated_at = time;
    Object.assign(api['/api/versions/plans/q4'].versions[0], { created_at: time, sha256: 'b'.repeat(64) });
    await pollTick();
    location.hash = '#/d/plans/q4';
    await pause();
    assert.notEqual(document.getElementById('artifact'), frame);
    assert.match(document.querySelector('.docchrome .meta').textContent, /2026-10-03 12:00 UTC.*sha bbbbbbbbbb/s);
  });
}

for (const [asked, next] of [
  ['?next=/d/plans/q4#sec-2', '/d/plans/q4#sec-2'], ['?next=/d/plans/q4', '/d/plans/q4'],
  ['#/d/plans/q4', '/#/d/plans/q4'],
]) {
  test(`the sign-in page opened as /login${asked} leads to ${next}`, async (t) => {
    const source = await readFile(new URL('../backend/login.py', import.meta.url), 'utf8');
    const page = source.match(/_LOGIN_HTML = """(.*?)"""/s)[1].replaceAll('{{', '{').replaceAll('}}', '}');
    const url = new URL(`http://hub.example/login${asked}`);
    const { window } = new JSDOM(page.replace('{next}', url.searchParams.get('next') ?? '/'),
      { url: url.href, runScripts: 'dangerously' });
    t.after(() => window.close());
    assert.equal(window.document.forms[0].elements.next.value, next);
  });
}
