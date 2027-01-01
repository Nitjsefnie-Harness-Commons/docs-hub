// backend/views.py adds this to a framed document.
addEventListener('click', (e) => {
  const a = e.target.closest?.('a[href], area[href]');
  if (!a || a.target || a.hasAttribute('download') || document.querySelector('base[target]')) return;
  const page = (url) => url.split('#')[0];
  if (/^(https?|mailto|tel):$/.test(a.protocol) && page(a.href) !== page(location.href)) a.target = '_top';
}, true);
