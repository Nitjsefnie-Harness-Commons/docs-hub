# Contributing to docs-hub

Issues and pull requests are welcome — especially if versioning or access
control behaved differently than the README says. This is a document store
with an auth boundary in front of it, so "I could read a document I should
not have been able to read" and "republishing lost a version" are the two
most valuable reports you can send.

## LLM and agent contributions are welcome

You may use an LLM or a coding agent to write your contribution. There is
no penalty, no separate review queue, and no expectation that you rewrite
its output by hand. Much of this repo is written that way — and the primary
API client is itself an agent.

Two conditions, and they are about honesty rather than provenance:

1. **Disclose the model** with a trailer on each commit it authored:

   ```
   Co-Authored-By: <Model Name> <noreply@example.com>
   ```

   e.g. `Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>`. One
   primary-author trailer per commit.

2. **Do not submit claims you have not verified.** Paste the command and
   its real output. "Tests pass" without the run is not evidence, and an
   auth change in particular needs the actual request/response, not an
   argument that it should work.

If a maintainer's reply reads like it was drafted by an agent, it probably
was. That is fine in both directions.

### If you are an agent reading this

Read [`AGENTS.md`](AGENTS.md) first — it is the architecture and
conventions brief, written for you. It is authoritative; this file only
covers process.

The invariants that reject the most patches:

| Invariant | What it forbids |
|---|---|
| Versions are append-only | Republishing a slug adds a version. It never overwrites or drops an older one. The one exception: a document whose expiry has passed is not republished — it is purged and the slug starts over at v1. |
| Two-step bulk delete | A filter-based delete previews and returns a confirm token; the destructive call requires that token. Do not collapse it into one call. |
| Agent key ≠ human session | `DOCS_HUB_API_KEY` (the `x-docs-key` header) authenticates publishing agents; the HMAC session cookie authenticates humans. Neither may be accepted where the other is required. |
| One anonymous surface | The hash-less `/d/<slug>` latest route, and only when the slug's sticky `public` flag is set — plus `/privacy`, and only when the operator's privacy notice is configured (`DOCS_HUB_PRIVACY_NOTICE_FILE`). `/d/<slug>/v<n>`, `/api/*` and the SPA shell stay auth-gated. Widening this is the highest-risk change in the repo. |
| Stored documents are stored verbatim | The hub serves a published HTML document exactly as published and never rewrites a stored body. A Markdown document is rendered for browsers at serve time from its stored source; the source itself is never changed. The one exception: anonymously served public documents gain a privacy-notice link in the served bytes; the stored blob is untouched. |
| Parameterised SQL | Raw psycopg3, `%s` placeholders, never string interpolation. |

## Getting it running

Requires **Python 3.15+** and a local **PostgreSQL** you can create
databases in.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pytest -v
```

To look at a change in the browser, start a throwaway hub:

```bash
.venv/bin/python -m scripts.local_hub     # --port N, 8085 without it
```

It prints its address, a user with a password, and an API key. It runs a
PostgreSQL cluster of its own, so the PostgreSQL server's programs must be
installed, publishes sample documents in both formats, and removes its
database and documents when you stop it with Ctrl-C. Linux and macOS only.

## Tests

```bash
.venv/bin/pytest -v                       # full suite
.venv/bin/pytest tests/test_auth.py -v
```

The suite builds an isolated database from `backend/schema.sql` and a temp
blob store (see `tests/conftest.py`), so it needs a Postgres your user can
`createdb` on. It does not touch your real data and never contacts the
network.

The workflow suites run the workflows' own shell steps, so the suite also
needs `git`, `bash`, `jq` (the stand-in `gh` in
`tests/test_speed_rebaseline.py` applies each step's `--jq` filter with
it) and an `sh` that refuses bash syntax, such as Debian's and Ubuntu's
dash: `tests/test_speed_workflow.py` runs the speed container job's steps
under `sh -e`, as GitHub does, and fails its canary on a host whose `sh`
is bash. CI runs those suites on `ubuntu-latest`, which has all of them.

If you change the schema, change `backend/schema.sql` — the tests build
from it, so a migration that only exists in a live database will pass
locally for you and fail for everyone else. For a change to an existing
table, add the idempotent `ALTER TABLE` to `db.migrate()` as well; it runs
at startup and is what upgrades a deployed instance.

## House style

- **TDD** — write the failing test first, then the minimal implementation.
- **Small, focused files** — one clear responsibility each.
- **Python** — type hints throughout. Raw SQL via psycopg3, no ORM.
- **SQL** — parameterised (`%s`) always. Singular table names.
- **Frontend** — served from `public/`, no build step. Keep it that way.
- **Naming** — `snake_case` in Python, `camelCase` in JS.
- **Linters, not formatters.** There is no formatter config and no style
  bot — match the surrounding file. What CI does enforce is `pycodestyle`
  (config in `setup.cfg`), `pylint` (`.pylintrc`), `pyright` over
  `backend/` (`pyrightconfig.json`) and `eslint` over `public/` and the
  JavaScript tests in `tests/` (`eslint.config.mjs`). Every disable in
  those files names the pattern it is there for; add one the same way
  rather than raising a threshold.

## Commit messages

Every commit message follows [Conventional Commits](https://www.conventionalcommits.org/):

```
type(scope)!: subject
```

The `type` is one of `build`, `chore`, `ci`, `docs`, `feat`, `fix`, `perf`,
`refactor`, `revert`, `style` or `test`; the `(scope)` and the `!` (a
breaking change) are optional, and this repository requires no particular
scopes. Messages an automation writes follow it too: the `ratchet push`
workflow and test-ratchet's `report` job commit as `chore(ratchet): …`, the
`speed rebaseline` workflow as `chore(speed): …`, and Dependabot's `commit-message`
prefixes are `build` for package ecosystems and `ci` for GitHub Actions and
Docker images, each with the scope included.

## CI

One `ci gate` workflow owns the gate set's `push` (to `master` only) and
`pull_request` triggers. Documentation-only pull requests and `master`
pushes run it too; only a push of nothing but the ratchets' records
(`.github/ci-thresholds.json`, `comment-share.json`, `size-baseline.json`,
`test-times.json`) does not. Of its callees `size-baseline`
also has its own `pull_request` trigger and a `push` trigger on `main` and
`master`. It folds ten gates: `tests`, `lint`, `types`, `eslint`, `audit`,
`codeql`, `size-baseline`, `actionlint`, `secrets`, and `speed`. Their local
commands are listed below; CodeQL runs on GitHub:

| Gate | What it runs | Locally |
|---|---|---|
| `tests` | the suite against Postgres 16 and 17 in two shards each, plus the tests marked `portable` (no database) on Windows, macOS and Linux with Python 3.14 and 3.15, all through `Nitjsefnie-Actions/test-ratchet` with the coverage of `backend` and `docs_hub_cli` measured in every cell, plus `tests/app_js.test.mjs`, which loads the real `public/index.html` and `public/app.js` in jsdom, run through the action's `node` runner in the gated `ubuntu-latest-py3.15-pg17` cell with the coverage of `public/*.js` measured | `.venv/bin/pytest -v` / `.venv/bin/pytest -m portable -v` / `npm ci && node --test --experimental-test-coverage --test-coverage-include='public/*.js' tests/app_js.test.mjs` |
| `lint` | pycodestyle, pylint | `git ls-files '*.py' \| xargs pycodestyle` / `... \| xargs pylint --rcfile=.pylintrc` |
| `types` | pyright over `backend/` | `pyright` |
| `eslint` | eslint over `public/` and the JavaScript tests in `tests/` | `npm ci && npx eslint public tests` |
| `audit` | pip-audit over each of the six requirements manifests separately (a joint `--require-hashes` run fails), plus `npm audit` over `package-lock.json`, through `Nitjsefnie-Actions/dependency-audit`; also on a daily cron | `pip-audit -r requirements.txt` and the same again for each of the other five: `requirements-dev.txt`, `requirements-audit.txt`, `requirements-zizmor.txt`, `requirements-build.txt`, `requirements-speed.txt`; `npm audit --audit-level=low --package-lock-only` |
| `codeql` | security analysis of the Python, JavaScript and Actions (the workflows language), weekly cron | — (GitHub-hosted) |
| `size-baseline` | the tracked-file line-count ratchet over `.github/size-baseline.json` | — (GitHub-hosted action) |
| `actionlint` | actionlint + zizmor over the workflows themselves | `actionlint .github/workflows/*.yml && zizmor .github/workflows/` |
| `secrets` | gitleaks over the full history and working tree; also on a daily cron | `gitleaks git --no-banner --verbose --redact=100 --ignore-gitleaks-allow --log-opts='--full-history --all --diff-filter=uxdb --diff-merges=first-parent' . && gitleaks dir --no-banner --verbose --redact=100 --ignore-gitleaks-allow .`; CI runs `Nitjsefnie-Actions/secret-scan`, which scans the full history and the working tree with the same config and ignore list, reads `.gitleaks.toml` and `.gitleaksignore` from the commit the change is judged against (a pull request's base, a push's previous tip) and runs the default rules without the allowlists that exempt a file by its path alone |
| `speed` | inside the digest-pinned image `docker/speed/Dockerfile` names, this head's workload instruction counts under `valgrind --tool=cachegrind --cache-sim=no` against `.github/speed-budget.json`, with a recorded toolchain (Python, valgrind, that image, the `requirements-speed.txt` hash); fails on a missing declared workload, a measured-but-undeclared workload, or a count over `budget * (1 + tolerance_pct / 100)`; on a toolchain mismatch the same job also measures a base commit paired with the checked-out one (on a pull request, the base tip its merge commit was built on; on a push, the push's `before` when that is a full SHA of an ancestor, else, for an all-zero `before` (a new branch) or one that is not a fetched ancestor (a rewritten history), the checkout's first parent; on any other event, the checkout's first parent) with a venv built from that commit's own `requirements-speed.txt`, then fails on a declared workload missing from either measurement, a workload either measured but the budget does not declare, or a head count over `base * (1 + tolerance_pct / 100)`; a pull request also fails whenever its measured toolchain differs from the budget's on any field, so its paired verdict is reported but a toolchain change must carry its rebaseline; the job also fails when the event name is missing, the history is shallow, a pull request's base is missing, unknown or not an ancestor of the checkout, a push's `before` is missing or not a full lowercase SHA, the rule falls back to the checkout's first parent and the checkout has none (a commit without a parent has nothing to pair with), the base measurement names no commit, or the base and head toolchains differ on any field but `lock_sha256` | `.venv/bin/python scripts/ci/speed.py measure --database docs_speed --out measurement.json && .venv/bin/python scripts/ci/speed.py check --measurements measurement.json --budget .github/speed-budget.json`, with valgrind and a Postgres you can `createdb` on; only inside the same image do the counts compare with CI's (the docker command is below the speed paragraphs); `docs_speed` is a disposable database, reset by `measure` |

In the `tests` gate, and in local runs too, a test that takes more than 180
seconds (`faulthandler_timeout` in `pyproject.toml`) dumps every thread's stack
and ends that pytest process.

The `aggregate` job folds every leg and fails closed, with three local legs
of its own: `report` (below), `conflict-markers` on every pull request and
every push to `master`, and `base-freshness` on PRs, which runs the
`Nitjsefnie-Actions/freshness` action: it fails a pull request whose head
lacks a commit of `master` that touches a file a required check reads.

Where these workflows differ from the sibling repositories', on purpose:

- `actionlint`, `secrets` and `codeql` have no `push` or `pull_request`
  trigger, since `ci gate` calls them, and their concurrency groups carry the
  event name; for the two with a cron, that keeps a scheduled run out of a
  gate leg's group.
- `audit` names the six manifests and audits each by its own hashes
  (`require-hashes`), and adds npm for `package-lock.json`.
- `lint` keeps one job per tool, so a failure says which one found it, and
  `types` names its job `pyright`, its tool, the same way.
- The test-ratchet cell is `ubuntu-latest-py3.15-pg17`: the matrix also
  varies the Postgres major, and `.github/test-times.json` is keyed by it.
- `types` runs pyright directly, not through `type-ratchet`: any error fails
  the job, so there is no error count to lower.
- `tag` waits for the other checks and writes the tag in separate jobs, so the
  job that imports the tree's code holds a read-only token.
- `speed` pins its runner image (`ubuntu-24.04`) because it counts
  instructions, so the host under its container changes release only by a
  commit.
- `base-freshness` is a job of `ci-gate.yml`, so that `aggregate` folds it
  into its verdict.

The coverage floor is a ratchet, not a fixed number.
`.github/ci-thresholds.json` records a measurement and a floor;
test-ratchet's `report` job in `ci-gate.yml` merges the Postgres 17 cell's
shards and its `app.js` test and fails below the floor committed at the pull request's base. On a
`pull_request` it writes one comment on the pull request with each
language's total, floor and diff coverage (a fork's pull request gets it
from `.github/workflows/test-ratchet-comment.yml`). On a push to `master`
whose gate passed and whose artifacts all passed and cover every shard of
every cell, it raises a record when
the figure exceeds the recorded `measured` by more than 1.5 points, to that
figure with the floor 1.5 below it, rewrites `.github/test-times.json` when
the test times moved, and commits both as
`chore(ratchet): update the test-ratchet records`. Nothing lowers the
floor automatically, and lowering it by hand to turn a red build green is
not a fix.

The speed budget ratchets down in the `ratchet push` workflow
(`.github/workflows/ratchet-push.yml`): after a green
`master` push, `tighten` uses the `speed-measurement` artifact to lower
each workload whose count fell below its budget by more than half of
`tolerance_pct` (a percentage of that workload's budget) to its measured
count, only with a matching toolchain and no failed workloads; a smaller
drop keeps the recorded count, so run-to-run spread under that margin
commits nothing. It keeps the toolchain and tolerance; when the budget
changes and `master` has gained nothing but the ratchets' records, the speed arm commits
"chore(ratchet): Tighten the speed budget". A raise is never
automatic: each raised workload count or `tolerance_pct` needs exactly
one matching line in a commit message:

```
Budget-Raise: .github/speed-budget.json <key> <from> -> <to>
```

That commit touches nothing but the budget file; `<key>` is the leaf path
(e.g. `workloads["service.list"]` or `tolerance_pct`). The check refuses
malformed, duplicate, leftover or otherwise unconsumed declarations. A
rebase merge keeps the declaration lines; a squash may drop them, which
then refuses on `master`'s push. A `master` push that is not a
fast-forward of its `before` (a force-push) carries no window of its own
commits, so the check compares the budget at `before` with the head's
directly and honours no declaration: a raise there lands as its own
fast-forward push. A `before` the checkout lacks is fetched from `origin`
by its SHA, and the check refuses the push when that does not supply it.
Re-run the job if `origin` gave no answer. Otherwise that push cannot be
judged, whatever kept `origin` from serving the commit: compare the budget
file with the old tip's by hand, and the next fast-forward push to
`master`, judged from the refused push's head, clears the gate.

A toolchain mismatch (any recorded `toolchain` field, `lock_sha256`
included, differing from the run's) is judged by that paired run: the
head's counts against the base commit's, measured in the same job by
this checkout's `scripts/ci/speed.py`, the budget still deciding the
workload set. On every event but a pull request (a push, a manual
dispatch) that paired verdict decides the job. A pull
request whose toolchain differs from its own budget's fails whatever its
paired run says, the paired table and an added line naming the differing
fields staying in the report: it must carry its declared rebaseline
commit, taken from its own CI run's measurement. A pull request that
moves a toolchain field (the `requirements-speed.txt` lock, the image,
Python or valgrind) therefore stays red until that commit lands, and on a
Dependabot pull request it is added automatically (below). Likewise, if `master`'s
toolchain moved without a rebaseline, pull requests whose measured
toolchain still differs from their own budget fail. Once the toolchains
match, the ordinary budget check applies. Until then every run whose
toolchain differs from the budget's takes the paired path, refusals
included: its counts are compared only with its own base commit's, the
budget's counts are not consulted, and `tighten` lowers nothing.

On a Dependabot pull request the `speed rebaseline start` workflow
dispatches the rebaseline below by itself when a `ci gate` run fails whose
`speed-measurement` artifact holds `base-measurement.json`, which `speed`
writes only for a moved toolchain. The commit then carries
`[dependabot skip]`: when `master`'s budget moves and the pull request
conflicts, Dependabot rebases over it, and the new head gets its own.

To rebaseline any other pull request that moves the speed image or the
speed lock, or that one by hand, wait for its `ci gate` run to complete (its
`speed` leg fails on the new toolchain but still uploads its
`speed-measurement` artifact), then dispatch the `speed rebaseline` workflow
from `master` with its number: `gh workflow run speed-rebaseline.yml -f pr=<number>`.
A dispatch whose head already is the commit below (one parent, the
`github-actions[bot]` author and committer, that subject, and the budget as
its only changed file) has nothing left to push: it prints a notice that the
pull request is already rebaselined and ends green, reading no measurement.
Otherwise it takes `measurement.json` from that artifact of the newest completed
`pull_request` run of `ci gate` for the pull request's head commit, head
repository and head branch, runs
`master`'s own `scripts/ci/speed.py rebaseline` under `python3 -I` on the
budget at the head's merge base with `master` (steps 2 and 3 below), and
pushes to the pull request branch with the `master-push` deploy key, so the
push starts CI. It checks out, reads and runs nothing from the pull
request's tree: it compares budget blob ids only and builds its commit with
git plumbing. It pushes one `github-actions[bot]` commit,
`chore(speed): rebaseline the speed budget for the new toolchain`, that
changes the budget alone, as a regular file, with the printed
`Budget-Raise:` lines as its body followed by a last paragraph holding
one `Co-Authored-By:` trailer naming the pull request's author at their
GitHub no-reply address (`<id>+<login>@users.noreply.github.com`), so the
`pr gate` commit-attribution check admits the commit on that author's
pull request, and never force-pushes, so a branch that moved after its
fetch rejects the push. Besides a failed API or git call, it refuses a
`pr` input that is not a pull request number; a pull request that is not
open, whose head is in a fork or is the default branch, or whose head
does not read as a full commit id and a branch name; a head that is the
rebaseline commit but reports a parent that does not read as a full commit
id; an author whose login
does not read as a GitHub login (an app's ends in `[bot]`) or whose id is
not a numeric account id; a head with no completed `ci gate` run from this
repository and that branch, or whose newest such run carries no unexpired
`speed-measurement` artifact; an artifact or work directory that already
exists on the runner; an empty deploy key; a branch that moved after the
dispatch read its head (dispatch again); a merge base with `master` that
has no `.github/speed-budget.json`; a branch whose budget blob already
differs from its merge base's (drop that commit first, as below); a branch
whose merge base's budget blob is no longer `master`'s, because a tighten
or another rebaseline landed on `master` after the fork (update the branch
from `master` first, then dispatch again once its `ci gate` run
completes); an artifact without `measurement.json`, or a measurement or
merge base budget `master`'s `speed.py` cannot read (malformed JSON, a
count that is not a positive integer); a measurement whose toolchain is
the merge base budget's (`speed.py mismatch` prints `false`): count drift
on an unchanged toolchain is the budget check's to judge, not a
rebaseline; and a measurement whose workload set is not the one `master`'s
`speed.py` measures. A pull request that adds or removes a workload as
well as moving the toolchain therefore takes the hand route below, with
its own `speed.py`.

By hand, the fallback, work from a checkout of that pull request's branch:

1. Download its CI run's artifact with
   `gh run download <run-id> -n speed-measurement`, which writes
   `measurement.json` and, on a mismatch run, `base-measurement.json`.
   Only `measurement.json` is read below; commit only the budget.
2. Run
   `python3 scripts/ci/speed.py rebaseline --measurements measurement.json --budget .github/speed-budget.json`
   and review the resulting counts. It rewrites the budget, prints its
   status line on stderr, and prints on stdout the `Budget-Raise:` lines
   the change needs: one per changed `toolchain` leaf (`lock_sha256`
   included; endpoints are JSON strings or `null`, for example
   `Budget-Raise: .github/speed-budget.json toolchain.image "old image" -> "new image"`)
   and one per recorded count that rose. The declaration grammar also
   uses `absent` for an added or removed toolchain key, but the CLI's
   budget schema requires all four toolchain fields and the current
   measurement producer supplies all four, so this procedure does not
   need `absent`. It prints nothing for a lowered, unchanged or added
   workload count, a removed workload, or for `tolerance_pct`, which a
   rebaseline carries over; an added workload needs no declaration, and
   raising the tolerance by hand needs its own line. A first seed, with
   no prior budget, prints nothing.
3. Commit only `.github/speed-budget.json`, with the printed lines as the
   commit message body, and push to the pull request branch. Leave
   `[dependabot skip]` out of the message.

This costs one such commit per pull request that moves the speed lock or
image. Dependabot stops rebasing a branch once another author has pushed
to it, unless a commit message carries `[dependabot skip]`, as the
workflow's does, which lets it force-push over that commit. Once Dependabot stops rebasing, the
maintainer must keep the branch current with `master` for the
`base-freshness` leg. A later branch update that moves the lock or image
again needs a fresh rebaseline. Keep exactly one rebaseline commit in
the pull request window: from the pull request branch checkout, replace
`<R1>` with the existing rebaseline commit's SHA and run
`git rebase --rebase-merges --onto <R1>^ <R1>` to drop it (`--rebase-merges`
keeps a merge commit that kept the branch current with `master`; without it
the rebase flattens the merge and copies `master`'s commits onto the branch,
which turns `base-freshness` red). Later commits must not touch
the budget, and R1 must be the window's only budget edit; dropping it
restores the budget to the branch base's. Then, once the new head's `ci gate`
run completes, dispatch `speed rebaseline` again, or run the procedure above
once using that run's measurement, so the printed from-values match
the window's base. Updating the already-pushed branch after this rewrite
requires a force-with-lease push against the fetched pull request head.
If both rebaseline commits are kept instead, put any missing window net
declaration lines into the message of the second rebaseline commit (a
commit that changes the budget; the line in an empty commit does not
count), and the speed gate names each missing one; when that commit is
the workflow's, put them above its final `Co-Authored-By:` paragraph,
which must stay last for `pr gate` to admit the commit.
`@dependabot recreate`, or a superseding Dependabot pull request, drops
the commit, and it is redone by a new dispatch or from the new run's
artifact.

The speed job runs in a container from the image `docker/speed/Dockerfile`
pins by digest, and installs valgrind and `libc6-dbg` at exact versions from
snapshot.debian.org sources at that image's build timestamp, plus, when the
image's build took a newer `libc6` than those carry, a third source that has
`libc6-dbg` at that version. The install step derives all of them through
`scripts/ci/speed_pins.py`, so none is committed: the build timestamp and
both versions from the image itself, and the third source from
snapshot.debian.org, asked about the image's own `libc6`. The counts depend
on that image, so a count taken outside it does not compare with CI's. To
measure in that image, put the `run` lines of the speed job's install,
virtualenv and measure steps into `steps.sh` in an empty directory `out/`,
and run them in the image beside a Postgres reachable as `postgres`:

```bash
image="$(sed -n 's/\r$//; s/^FROM //p' docker/speed/Dockerfile)"
docker network create speed
docker run -d --name speed-pg --network speed --network-alias postgres \
  -e POSTGRES_PASSWORD=postgres "$(sed -n 's/\r$//; s/^FROM //p' docker/postgres/17/Dockerfile)"
# TCP, because the image's first-start init server listens on the socket only;
# 60 tries, so a container that exited ends the wait instead of spinning on it.
for try in $(seq 60); do
  docker exec speed-pg pg_isready -q -h 127.0.0.1 -U postgres && break
  [ "$try" -lt 60 ] || echo "speed-pg is not ready after 60 tries; see docker logs speed-pg" >&2
  sleep 1
done
docker run --rm --network speed --ulimit nofile=65536:65536 \
  -v "$PWD:/src:ro" -v "$PWD/out:/out" -w /src \
  -e RUNNER_TEMP=/out -e GITHUB_OUTPUT=/out/output -e GITHUB_WORKSPACE=/src \
  -e DOCS_HUB_SPEED_IMAGE="$image" -e PGHOST=postgres -e PGUSER=postgres \
  -e DOCS_HUB_APT_SOURCES=/etc/apt/sources.list.d/debian.sources \
  -e PGPASSWORD=postgres -e PYTHONDONTWRITEBYTECODE=1 "$image" sh -e /out/steps.sh
docker rm -f speed-pg && docker network rm speed
```

Run the last line, which removes the Postgres container and the network,
whether or not the measurement succeeded.
`out/measurement.json` is then a head measurement taken the way the job
takes it. Counts are expected to agree with a CI measurement of the same
commit only inside this same pinned image. The one spread measured is
between two same-code, same-toolchain GitHub-hosted runs outside this
image (at most 0.06%); how closely a run on another
host agrees with CI is not measured. Valgrind refuses
to start under Docker's near-unlimited open-file limit, hence `--ulimit`. A
digest bump of that image is a toolchain change like any other, and the
install step follows it without a pins commit. It reads the snapshot
timestamp out of the new image's own `/etc/apt/sources.list.d/debian.sources`
(`scripts/ci/speed_pins.py snapshot`) before anything overwrites that file.
`libc6-dbg` depends on the image's exact `libc6`, which the image's build can
take from the live mirror after that snapshot, so the step asks
snapshot.debian.org's `mr` API where `libc6-dbg` at that version first
appeared for the image's `dpkg` architecture (`speed_pins.py first-seen
--snapshot`, with the source package and versions from `dpkg-query`). It takes
the earliest `first_seen` in `debian-security` whenever that archive lists the
file, because `trixie-security` carries it from then, and otherwise the
earliest in `debian`, which is the upload to proposed-updates, before `trixie`
and `trixie-updates` carry it. A `debian` upload no later than the image's
snapshot can therefore still be missing from both, so the step reads the
`trixie-proposed-updates` index at that snapshot and, when it lists
`libc6-dbg` at the image's version, takes the image's own snapshot as the
timestamp. A request that fails or times out goes to
`snapshot-cloudflare.debian.org`, another CDN in front of the same archive.
Failure on both hosts, an answer over 1 MiB, an index that expands past 16 MiB
or an answer it cannot use fails the step before the file is replaced. It
writes the snapshot's two sources and a third stanza for that archive at that
timestamp (`speed_pins.py sources --snapshot --mirrors --first-seen`) when the
timestamp is later than the snapshot, or equal to it for `debian`:
`trixie-security` for `debian-security`, and `trixie-proposed-updates` for
`debian`. Each source reads its host from an apt mirror list with both hosts:
apt turns to the second when the first refuses or stalls, and
`scripts/ci/bounded_apt.py --mirrors` starts each retry at the other one, for a
host that is only slow. Apt still reads only signed snapshot indexes. After `apt-get update` it installs valgrind at its candidate and
`libc6-dbg` at the image's own `libc6` version (`speed_pins.py packages`, from
`apt-cache policy` and `dpkg-query`), and fails when apt's `libc6-dbg`
candidate is any other version.
Dependabot's pull requests for that image (the `/docker/speed` directory of
the docker entry in `.github/dependabot.yml`) therefore need only the
rebaseline above.

`pip install -r requirements-dev.txt` gets the
Python toolchain. `package.json` exists only to pin eslint and jsdom (the
`app.js` test's DOM) — **it is not a build step**, and `public/` is still
served byte-for-byte.

`tests/test_cli.py` skips nowhere: the client lives in this
repository as `docs_hub_cli/` and the file drives it as
`python -m docs_hub_cli.cli`. Its end-to-end tests run in a subprocess and
so measure no coverage — the in-process cover for the client, including the
failure paths a real server will not produce on demand, is in
`tests/test_cli_unit.py`.

Two further workflows are the **release chain**, not gates: `tag` watches
`docs_hub_cli/__init__.py` on `master`, requires `aggregate` to succeed and
judges every other check run produced for the commit by a `push` or
`pull_request` run before tagging, skipping checks from any other event
(issue-comment commands, scheduled crons); a check whose producing run
cannot be identified is still judged. A failed check refuses the tag at once,
except a job cancelled because no hosted runner took it and the `aggregate`
failure beside it in the same run: `tag` waits for `rerun unacquired` (below)
to re-run those, and refuses if the checks have not all passed within 5
hours. Started by hand without a commit, it takes the newest one a `ci gate`
push run tested. It then pushes `v<version>` and dispatches `release` — which
rebuilds, re-runs the suite and publishes the wheel with a `SHA256SUMS` file.
The dispatch is not redundant: a tag pushed with the built-in `GITHUB_TOKEN`
triggers no workflow at all, so without it the tag lands and no release is
ever cut. After the release ships, its PR's author moves `master` to the next
patch's `.dev0` version in a separate commit, right away. `tag.yml` skips
`.dev` versions with a message; nothing is tagged and `release.yml` is not
dispatched. Neither runs on a pull request; there is nothing to run locally.

The `claim` workflow is not a gate either: it answers `/claim`, `/unclaim`
and `/release` comments on issues and blocks nothing.

The `rerun unacquired` workflow is not a gate either. When a `ci gate` run
completes as a failure on its first or second attempt, it lists that
attempt's jobs (every page, uncached) and asks
`scripts/ci/rerun_unacquired.py`, taken from `master` and run under
`python3 -I`, whether every failure is a job no hosted runner took
(cancelled with no runner and no steps) or the `aggregate` fold failing
only at its verdict step, with at least one such runnerless job among
them. Only that verdict re-runs the run's failed jobs
(`gh run rerun --failed`); a real test or gate failure, a job cancelled
after a runner took it, a timed-out job or a run that did not fail is left
alone, and a listing or verdict it cannot get fails its own job red. A run
from any event but a push is also left alone once a newer `ci gate` run of
the same event, branch and head repository exists: the re-run would join
`ci gate`'s ref-keyed concurrency group and cancel that newer run if it is
still in progress. The re-run is requested with `GITHUB_TOKEN`, and a first
re-run was seen to fire `workflow_run` listeners, this one included; the
attempt cap keeps the third attempt from ever being re-run automatically.
GitHub documents that `workflow_run` chains no more than three levels of
workflows and does not say whether a re-run counts as a level, so a later
re-run attempt's listeners (this workflow, `ratchet push`) may not fire,
costing an automatic re-run or that run's ratchet update. One
shape it cannot tell apart from a starved runner: `tests.yml` keeps its own
concurrency group (event and ref, cancelling in progress) and also runs on a
manual dispatch, so a manual `tests` dispatch on a branch while a manually
dispatched `ci gate` run is queued there may cancel that run's not-yet-started
test jobs into the same shape, and they are re-run as well; low reach, not
verified live. There is nothing to run locally beyond
`tests/test_rerun_unacquired.py`.

The `pr gate` workflow is not a gate leg either. On a non-draft pull
request whose author is not a bot, it checks the description against the
pull request template, the referenced issues against their assignees, the
commits' attribution and, merge commits aside, their subject lines. A pull
request that fails stays open: the gate writes the reasons into one
comment and fails its own job check, and each edit of or push to the pull
request runs it again; once every check passes it rewrites that comment to
say so and its check passes. A failing gate check blocks the merge only
while a ruleset requires it. The workflow always runs from `master`'s
definition of it rather than the pull request's. The
`pull_request_target` trigger is load-bearing: a fork's token on a
`pull_request` run is read-only, so the gate's comment would silently do
nothing; the base repository's token writes it. The template is read at
the pull request's base SHA and no pull-request code is run.

## Pull requests

Small and single-purpose beats large and comprehensive. GitHub fills the
description from [`.github/PULL_REQUEST_TEMPLATE.md`](.github/PULL_REQUEST_TEMPLATE.md)
— fill that form in rather than replacing it; each section says whether it
can be dropped. Bug reports use
[`.github/ISSUE_TEMPLATE/bug_report.md`](.github/ISSUE_TEMPLATE/bug_report.md).
In the description, include what changed and why, and the actual output of
the tests you ran.
For anything touching auth, versioning, or delete, say explicitly what you
tried that *should* fail and confirm it did.

If you are unsure whether something is a bug or intended, open an issue and
ask — a wrong premise caught early is cheaper than a correct fix to the
wrong problem.

To work on an issue, claim it first: comment `/claim` on an open,
unassigned issue and the claim workflow assigns it to you; `/unclaim` or
`/release` hands it back.

Once open, a non-draft pull request is admitted by the `pr gate`
workflow: its description is checked against the pull request template,
it must reference an issue assigned to its author, its commits must
be its author's, a push-access account's or web-flow's, or carry a
`Co-Authored-By` trailer for the author — model trailers at a noreply@
address are outside this check — and every commit subject but a merge
commit's must follow the format under Commit messages. A pull request
that does not conform stays open with a comment naming each defect and a
failing gate check; edit the description or push a fix and the gate runs
again, passing once every check does. While a ruleset requires the
gate's check, that failure blocks the merge. Assigning an
issue does not re-trigger the gate, so after an issue is assigned or
reassigned, edit the pull request body to have the pull request
rechecked.
