/* exported apiSlug, fetchJSON, apiFetch, showSignIn, signedOut */

// A slug comes from the URL hash: encoded, none can add a query or a fragment.
const apiSlug = (slug) => String(slug).split('/').map(encodeURIComponent).join('/');

let signedOut = false;

async function apiFetch(url, options) {
  const r = await fetch(url, options);
  signedOut = r.status === 401;
  return r;
}

async function fetchJSON(url, retries = 2) {
  // A 4xx is final.
  for (let i = 0; ; i++) {
    let r = null;
    let failure = null;
    try {
      r = await apiFetch(url, { headers: { accept: 'application/json' } });
      if (r.ok) return await r.json();
    } catch (e) {
      failure = e;
    }
    if (i >= retries || (failure === null && r.status < 500)) {
      throw failure || new Error(url + ' → ' + r.status);
    }
    await new Promise((res) => setTimeout(res, 250 * (i + 1)));
  }
}

function showSignIn() {
  const shown = document.getElementById('signed-out');
  if (!signedOut) shown?.remove();
  else if (!shown) {
    document.getElementById('app').insertAdjacentHTML('afterbegin', `
      <div class="signed-out" id="signed-out" role="alert">
        Your session has ended.
        <a href="/login?next=${encodeURIComponent('/' + location.hash)}">Sign in again</a>
      </div>`);
  }
}
