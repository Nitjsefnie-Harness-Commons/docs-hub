/* exported FILTER, setSort, applyFilters */

const FILTER = {
  q: '', project: '', agent: '', tag: '',
  sort: 'updated', sortDir: 'desc',
};

const SORT_DEFAULT_DIR = {
  title: 'asc', slug: 'asc', project: 'asc', tags: 'desc',
  agent: 'asc', updated: 'desc', version: 'desc', size: 'desc', visits: 'desc',
};

function setSort(key) {
  if (FILTER.sort === key) {
    FILTER.sortDir = FILTER.sortDir === 'asc' ? 'desc' : 'asc';
  } else {
    FILTER.sort = key;
    FILTER.sortDir = SORT_DEFAULT_DIR[key] || 'desc';
  }
}

// Without accents, case, or the space a phone keyboard adds after a word.
const plain = (s) => s.trim().normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();

function applyFilters(docs) {
  const q = plain(FILTER.q);
  let out = docs.filter((d) => plain(d.title).includes(q) || d.slug.includes(q));
  if (FILTER.project) out = out.filter((d) => d.project === FILTER.project);
  if (FILTER.agent)   out = out.filter((d) => d.posted_by === FILTER.agent);
  if (FILTER.tag)     out = out.filter((d) => d.tags.includes(FILTER.tag));

  const dir = FILTER.sortDir === 'asc' ? 1 : -1;
  const sizeOf = (d) => d.byte_size ?? 0;
  const cmp = {
    title:   (a, b) => a.title.localeCompare(b.title),
    slug:    (a, b) => a.slug.localeCompare(b.slug),
    project: (a, b) => (a.project || '').localeCompare(b.project || ''),
    tags:    (a, b) => a.tags.length - b.tags.length,
    agent:   (a, b) => a.posted_by.localeCompare(b.posted_by),
    updated: (a, b) => new Date(a.updated_at) - new Date(b.updated_at),
    version: (a, b) => a.latest_version - b.latest_version,
    size:    (a, b) => sizeOf(a) - sizeOf(b),
    visits:  (a, b) => a.visits - b.visits,
  }[FILTER.sort] || (() => 0);
  out.sort((a, b) => dir * cmp(a, b));
  return out;
}
