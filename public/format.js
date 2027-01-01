/* exported fmtBytes, age, countdown, refreshAges, absTime, esc, formatChip, visitMeta */

function fmtBytes(n) {
  if (n < 1024) return n + ' b';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' kb';
  return (n / (1024 * 1024)).toFixed(2) + ' mb';
}

function relTime(iso) {
  const t = new Date(iso).getTime();
  const now = Date.now();
  const d = Math.max(0, now - t);
  const mins = d / 60_000;
  if (mins < 1) return 'just now';
  if (mins < 60) return Math.round(mins) + 'm ago';
  const hours = mins / 60;
  if (hours < 24) return Math.round(hours) + 'h ago';
  const days = hours / 24;
  if (days < 14) return Math.round(days) + 'd ago';
  if (days < 60) return Math.round(days / 7) + 'w ago';
  return Math.round(days / 30) + 'mo ago';
}

function relUntil(iso) {
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '';
  const d = t - Date.now();
  if (d <= 0) return 'expired';
  const mins = d / 60_000;
  if (mins < 1) return 'in <1m';
  if (mins < 60) return 'in ' + Math.round(mins) + 'm';
  const hours = mins / 60;
  if (hours < 24) return 'in ' + Math.round(hours) + 'h';
  const days = hours / 24;
  if (days < 14) return 'in ' + Math.round(days) + 'd';
  return 'in ' + Math.round(days / 7) + 'w';
}

const age = (iso) => `<span data-age="${esc(iso)}">${relTime(iso)}</span>`;
const countdown = (iso) => `<span data-until="${esc(iso)}">${relUntil(iso)}</span>`;

// A poll that redraws nothing still moves the relative times on.
function refreshAges() {
  for (const el of document.querySelectorAll('[data-age]')) el.textContent = relTime(el.dataset.age);
  for (const el of document.querySelectorAll('[data-until]')) el.textContent = relUntil(el.dataset.until);
}

function absTime(iso) {
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return (
    d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) +
    ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes())
  );
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[c]);
}

// The chip marking a Markdown version. It takes a FORMAT rather than a doc
// because a slug's history may mix formats: every caller passes the format of
// the version actually on screen, which for the index row is the latest one.
function formatChip(format) {
  return format === 'markdown'
    ? '<span class="fmt" title="Markdown source, rendered by the hub">md</span>'
    : '';
}

function visitMeta(doc) {
  const count = doc.visits + (doc.visits === 1 ? ' visit' : ' visits');
  if (!doc.last_visited_at) return count;
  return `${count} · <span title="${esc(absTime(doc.last_visited_at))} UTC">last ${age(doc.last_visited_at)}</span>`;
}
