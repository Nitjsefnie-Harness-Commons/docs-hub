/* exported keepFocus */

// A redraw replaces every element: the focus goes to the new one in the same place.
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
  const next = document.querySelector(same);
  next?.focus({ preventScroll: true });
  if (caret) next?.setSelectionRange(...caret);
}
