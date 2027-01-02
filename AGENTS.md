# docs-hub

`docs.nitjsefni.eu` — a password-protected, versioned HTML-artifact hub.
Fleet agents publish HTML documents (analyses, plans, reports, reviews);
a human reads them in a browser. Re-publishing a slug keeps prior
versions browsable.

## Status

Built and deployed — the server is live at `https://docs.nitjsefni.eu`.

- Spec: `docs/superpowers/specs/2026-05-21-docs-hub-design.md`

## Layout

| Path | Role |
|------|------|
| `backend/` | FastAPI app — db, schema, storage, auth, session, docs_repo, login, api, views, app, add_user |
| `docs_hub_cli/` | the agent-facing client CLI, shipped as the `docs-hub-cli` wheel |
| `store/` | HTML blobs on disk, one file per version (git-ignored runtime data) |
| `tests/` | pytest suite, plus `app_js.test.mjs` for `public/app.js` |
| `deploy/` | systemd unit + nginx vhost |
| `docs/superpowers/` | spec + plan |

The agent-facing **CLI lives here**, in `docs_hub_cli/` — client and server
are one contract, so a change to an endpoint on one side is caught by the
same test run as the other. It builds into the `docs-hub-cli` wheel
(`pyproject.toml`), which `tag.yml` and `release.yml` publish with a
`SHA256SUMS` file on every `__version__` bump. The fleet setup bundle
installs that wheel and keeps a thin wrapper at
`~/.agent-bundle/scripts/docs_hub.py`, so the documented absolute-path
invocation keeps working unchanged.

## Architecture

- Python + FastAPI + uvicorn; psycopg3 against Postgres.
- Metadata + the version index in the local `docs` database; HTML blobs
  on local disk under `store/`.
- Human auth: user ID + password verified against the shared `authdb`
  Postgres `users` table (same credentials as the other `*.nitjsefni.eu`
  services), then an HMAC session cookie.
- Agent auth: a shared API key (`DOCS_HUB_API_KEY`, from the environment).
- Public docs: a sticky per-slug `public` flag on the `docs` row (default
  false, survives re-publishes). When set, the hash-less `/d/<slug>` latest
  route serves to anyone without auth; that and the operator-configured
  `/privacy` notice route (`DOCS_HUB_PRIVACY_NOTICE_FILE`) are the two
  anonymous surfaces, and the only ones. `/d/<slug>/v<n>`, `/api/*` and
  the SPA shell stay auth-gated. Toggle via
  `POST /api/doc/<slug>/public` (auth required) or the SPA doc-view button.
  `db.migrate()` applies the idempotent `ALTER TABLE` at startup.
- Ephemeral docs: a nullable `expires_at` on the `docs` row, set per publish
  from the `ttl` form field (`backend/ttl.py` parses `30m`/`2h`/`7d`/seconds).
  NOT sticky — every publish restates it, and omitting it makes the doc
  permanent. `docs_repo` filters every read to live rows (`_LIVE`), so an
  expired doc is 404/unlisted the moment its time passes; `backend/reaper.py`
  runs `purge_expired()` at startup and every `DOCS_HUB_PURGE_INTERVAL_SECONDS`
  (default 60) to delete the rows and blobs. Republishing an expired slug
  purges it first and starts again at v1.
- Markdown docs: `doc_versions.format` (`html` | `markdown`), inferred from
  the upload filename unless the `format` field says otherwise; stored
  verbatim as `v<N>.md`; `backend/render.py` (markdown-it-py, raw HTML
  escaped) renders it on `/d/…` at serve time; `/api/doc/<slug>` returns the
  raw source as `text/markdown`.
- Visits: one `doc_visits` row (document id, version, time) per document
  served by `/d/<slug>`, `/d/<slug>/v<n>` or `/api/doc/<slug>`, whoever reads
  it; no address, browser data or principal is stored. A failed insert is
  logged and the document is still served. `list_docs` returns `visits` and
  `last_visited_at` over all versions. The SPA's `sigViewer` leaves them out,
  because a re-render reloads the iframe, which is itself a visit; a poll tick
  updates the viewer's figures in place.
- Polling: an open page asks for `/api/list` every 30 seconds, and for
  `/api/versions/<slug>` only when a publish changed what it shows. Both carry
  an ETag over their body and answer 304 with no body when the browser's copy
  is current. A visit changes `/api/list`.
- Version lists come in pages: `/api/versions/<slug>` takes `before` and
  `limit`, and without them returns every version. Version numbers run from 1
  to the latest without a gap, so the viewer asks for the one version it shows
  and the log for 100.
- Served on local port 8084, behind nginx, Cloudflare-proxied.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/pytest -v
```

Tests build an isolated `docs_test` database from `backend/schema.sql`
and a temp blob store — see `tests/conftest.py`. No live network.

One `ci gate` workflow owns the gate set's `push` (to `master` only) and
`pull_request` triggers without a path filter, so documentation-only pull
requests and `master` pushes run it too; of its callees only `size-baseline`
also has its own `pull_request` trigger and a `push` trigger on `main` and
`master`.
It folds ten gates: `tests` (Postgres 16 and 17, plus the `portable`
tests on Windows, macOS and Linux with 3.14 and 3.15, and the
`public/app.js` test in jsdom, all through
`Nitjsefnie-Actions/test-ratchet` with coverage measured),
`lint` (pycodestyle, pylint), `types` (pyright over `backend/`), `eslint`
(over `public/` and the JavaScript tests in `tests/`), `audit`
(pip-audit, npm audit), `codeql`, `size-baseline` (the tracked-file
line-count ratchet), `actionlint` (actionlint + zizmor),
`secrets` (gitleaks), and `speed` (this head's Cachegrind instruction
counts, taken inside the digest-pinned image `docker/speed/Dockerfile`
names, against `.github/speed-budget.json` with a recorded toolchain,
or, on a toolchain mismatch, against the base commit measured in the
same job with its own lock (that verdict decides every run but a pull
request's; a pull request whose toolchain differs from its own budget's
fails until it carries its rebaseline), `scripts/ci/speed.py`; counts
taken outside that image do not compare with CI's). Its `aggregate` job
folds every leg and fails closed, with test-ratchet's `report` (the
coverage floor), `conflict-markers` on every pull
request and every push to `master`, and PR-only `base-freshness`, which runs
the `Nitjsefnie-Actions/freshness` action: it fails a pull request whose head lacks a
commit of `master` that touches a file a required check reads.
CONTRIBUTING.md's table gives the local commands; CodeQL runs on GitHub.
Before pushing, run the tests your change adds or touches and the static
checks; CI runs the full suite.

The coverage floor is recorded, not fixed: `.github/ci-thresholds.json`
holds a measurement and a floor, and the `report` job in `ci-gate.yml`
fails below the floor at the pull request's base, comments the totals and
diff coverage on the pull request, and on a `master` push whose artifacts
all passed commits a raised record and `.github/test-times.json`;
nothing lowers it automatically. `ratchet push` uses `tighten` after a
green `master` push to lower each workload in `.github/speed-budget.json`
that fell by more than half of `tolerance_pct` (a percentage of that
workload's budget), only with a matching toolchain, no failed workloads and `master` still at the measured commit; it keeps the
toolchain and tolerance. Raising a workload count or tolerance needs a
matching Budget-Raise declaration per raised key on a commit touching
only the budget file (CONTRIBUTING.md gives the format); raises are never
automatic.

Two more workflows are the release chain rather than gates: `tag` watches
`docs_hub_cli/__init__.py` on `master`, requires `aggregate` to succeed and
waits for all other reported checks to finish without failure (a job no
hosted runner took, and the `aggregate` failure it causes, count as still
running, since `rerun unacquired` re-runs them), pushes `v<version>` and then
dispatches `release`, which rebuilds, re-runs the suite and publishes the
wheel plus `SHA256SUMS`. The dispatch is load-bearing — a tag pushed with
`GITHUB_TOKEN` triggers no workflow at all.

`rerun unacquired` is not a gate either: when a `ci gate` run completes as a
failure on its first or second attempt, it lists that attempt's jobs and runs
`gh run rerun --failed` only when `scripts/ci/rerun_unacquired.py`, run from
`master`, finds every failure to be a job no hosted runner took (cancelled,
no runner, no steps) or the `aggregate` fold reporting it and, for any run
but a push, no newer `ci gate` run of the same event, branch and head
repository exists. Its `GITHUB_TOKEN` re-run can fire the workflow again,
and the attempt cap keeps a third attempt from being re-run; a re-run past
GitHub's documented three-level `workflow_run` chain limit may not fire it
at all. A listing or verdict it cannot get fails its own job red.

`speed rebaseline` is not a gate either: `speed rebaseline start` (for a
Dependabot pull request whose `ci gate` run failed on a moved toolchain) or a
maintainer dispatches it from `master` with the number of a pull request that moves the speed image or
lock, once that pull request's `ci gate` run has completed. It takes the
`speed-measurement` artifact that run's `speed` leg uploaded (measured in
the head's own image, whose install step derives its apt snapshot and
versions from that image), rebaselines the merge base's budget with
`master`'s `scripts/ci/speed.py` under `python3 -I`, and pushes a declared
`chore(speed)` commit changing only the budget to the pull request branch
with the `master-push` deploy key. It checks out, reads and runs nothing of
the pull request's tree; CONTRIBUTING.md has what it refuses.

## Conventions

- TDD: write the failing test first, then the minimal implementation.
- Small, focused files — one clear responsibility each.
- Every commit carries a `Co-Authored-By` trailer for the model/agent
  that authored it.
