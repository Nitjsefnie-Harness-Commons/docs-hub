/* exported keepFocus, say, arrive */

// A redraw replaces every element; "latest" has no new one on the latest version.
function keepFocus(redraw) {
  const el = document.activeElement;
  const attr = ['id', 'data-sort', 'data-tag', 'href', 'title'].find((name) => el?.hasAttribute(name));
  if (!attr) return redraw();
  const having = (name, value) => `[${name}=${JSON.stringify(value)}]`;
  const row = el.closest('tr[data-slug]');
  const same = (row ? having('data-slug', row.dataset.slug) + ' ' : '') + el.localName +
    (el.classList.length ? '.' + el.classList[0] : '') + having(attr, el.getAttribute(attr));
  const caret = el.id === 'f-q' ? [el.selectionStart, el.selectionEnd, el.selectionDirection] : null;
  redraw();
  const next = document.querySelector(same) || document.querySelector('.nav-arrows button');
  next?.focus({ preventScroll: true });
  if (next?.id === 'f-q') next.setSelectionRange(...caret);
}

let _saying;
let _screen;
let _spoken = '';

// For a screen reader. Newer words replace the ones that wait.
function say(words, wait = 0) {
  clearTimeout(_saying);
  _saying = setTimeout(() => { document.getElementById('status').textContent = words; }, wait);
}

function arrive(screen, words) {
  const moved = screen !== _screen;
  if (moved || words !== _spoken) say(words);
  _screen = screen;
  _spoken = words;
  if (moved) document.getElementById('title')?.focus();
}
