// Loads the real public/index.html and public/app.js in jsdom, with
// /api/whoami and /api/list stubbed, and checks the index route renders.
import assert from 'node:assert/strict';
import { test } from 'node:test';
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
  const body = api[url];
  return Promise.resolve(body
    ? new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
    : new Response('{}', { status: 404 }));
}

async function loadPage(hash, api = API) {
  const dom = await JSDOM.fromFile(fileURLToPath(INDEX), {
    url: INDEX.href + hash,
    runScripts: 'dangerously',
    // jsdom reads file: URLs before any interceptor runs, so this answers only
    // network loads, such as the font @import in styles.css, with empty CSS.
    resources: {
      interceptors: [requestInterceptor(() => new Response('', { headers: { 'content-type': 'text/css' } }))],
    },
    beforeParse(window) {
      window.fetch = (url) => stubFetch(url, api);
    },
  });
  const app = dom.window.document.getElementById('app');
  const deadline = Date.now() + 5000;
  while (!app.firstElementChild && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  return dom;
}

test('filtering preserves the search caret and selection', async (t) => {
  const dom = await loadPage('#/');
  t.after(() => dom.window.close());
  const { document, Event } = dom.window;
  let field = document.getElementById('f-q');
  field.focus();
  const edits = [['xplan', [1, 1, 'none'], 0], ['plan', [1, 3, 'backward'], 1]];
  for (const [value, range, matches] of edits) {
    field.value = value;
    field.setSelectionRange(...range);
    field.dispatchEvent(new Event('input', { bubbles: true }));
    await new Promise((resolve) => setImmediate(resolve));
    field = document.getElementById('f-q');
    assert.equal(document.activeElement, field);
    assert.deepEqual([field.selectionStart, field.selectionEnd, field.selectionDirection], range);
    assert.equal(document.querySelectorAll('.docs-table a.t').length, matches);
  }
});

for (const [name, hash] of [['the empty hash', ''], ['the hash', '#/']]) {
  test(`${name} ${JSON.stringify(hash)} renders the document index`, async (t) => {
    const dom = await loadPage(hash);
    t.after(() => dom.window.close());
    const { document } = dom.window;
    assert.equal(document.title, 'docs.nitjsefni.eu');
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
  const dom = await loadPage('#/', api);
  t.after(() => dom.window.close());
  const { document } = dom.window;
  const cell = (slug) => document.querySelector(`a.t[href="#/d/${slug}"]`)
    .closest('tr').querySelector('td.visits');
  assert.equal(cell('plans/q4').querySelector('.count').textContent, '3');
  assert.equal(cell('plans/q4').querySelector('.last').title, '2026-10-02 08:30 UTC');
  assert.match(cell('plans/q4').querySelector('.last').textContent, /ago$/);
  assert.equal(cell('plans/unread').textContent.trim(), '0');

  const titles = () => [...document.querySelectorAll('a.t')].map((a) => a.textContent);
  document.querySelector('button[data-sort="visits"]').focus();
  document.activeElement.click();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(titles(), ['Q4 plan', 'Unread']);
  assert.equal(document.activeElement.dataset.sort, 'visits', 'the redraw keeps the focus');
  document.querySelector('button[data-sort="visits"]').click();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(titles(), ['Unread', 'Q4 plan']);
});

test('a poll tick refreshes the index when only the visit figures changed', async (t) => {
  const api = structuredClone(API);
  const dom = await loadPage('#/', api);
  t.after(() => dom.window.close());
  const { document } = dom.window;
  api['/api/list'].docs[0].visits = 4;
  await dom.window.pollTick();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(document.querySelector('td.visits .count').textContent, '4');
});

test('a poll tick updates the viewer visit figures without reloading the iframe', async (t) => {
  const api = structuredClone(API);
  Object.assign(api['/api/list'].docs[0], { visits: 0, last_visited_at: null });
  const dom = await loadPage('#/d/plans/q4', api);
  t.after(() => dom.window.close());
  const { document } = dom.window;
  const figures = () => document.querySelector('.docchrome .meta #visit-meta');
  assert.equal(figures().textContent, '0 visits');
  const frame = document.getElementById('artifact');

  Object.assign(api['/api/list'].docs[0],
    { visits: 1, last_visited_at: '2026-10-02T08:30:00+00:00' });
  await dom.window.pollTick();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.match(figures().textContent, /^1 visit · last .+ ago$/);
  assert.equal(figures().querySelector('[title]').title, '2026-10-02 08:30 UTC');
  assert.equal(document.getElementById('artifact'), frame);
});

test('a document republished since its last view opens at its new version', async (t) => {
  const api = structuredClone(API);
  const dom = await loadPage('#/d/plans/q4', api);
  t.after(() => dom.window.close());
  const { document, location } = dom.window;
  location.hash = '#/';
  await new Promise((resolve) => setTimeout(resolve, 10));
  api['/api/list'].docs[0].latest_version = 3;
  api['/api/versions/plans/q4'].versions.unshift({ ...API['/api/versions/plans/q4'].versions[0], version: 3 });
  await dom.window.pollTick();
  await new Promise((resolve) => setTimeout(resolve, 10));
  document.querySelector('a.t').click();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(document.getElementById('artifact')?.getAttribute('src'), '/d/plans/q4/v3');
});

test('a poll tick replaces the not-found screen once the version list loads', async (t) => {
  const { '/api/versions/plans/q4': versions, ...api } = structuredClone(API);
  const dom = await loadPage('#/d/plans/q4', api);
  t.after(() => dom.window.close());
  const { document } = dom.window;
  assert.ok(document.querySelector('.notfound'));
  api['/api/versions/plans/q4'] = versions;
  await dom.window.pollTick();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(document.getElementById('artifact')?.getAttribute('src'), '/d/plans/q4/v2');
});
