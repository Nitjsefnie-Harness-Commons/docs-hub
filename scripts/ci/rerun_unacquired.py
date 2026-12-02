#!/usr/bin/env python3
"""Decide whether a failed ci gate run is re-run because no runner took a job.

    rerun_unacquired.py --conclusion C --attempt N --jobs FILE

FILE is `gh api --paginate` output for the attempt's jobs, every page as sent.
Exit 3: re-run; 0: do not; 2, or any other status: could not decide.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

RERUN, NO_RERUN, UNDECIDED = 3, 0, 2
LAST_ATTEMPT = 3
FOLD_STEP = "Fold the leg results into one verdict"


def listed_jobs(text: str) -> list[dict]:
    decoder, jobs, totals, end = json.JSONDecoder(), [], set(), 0
    while text[end:].strip():
        page, end = decoder.raw_decode(text, len(text) - len(text[end:].lstrip()))
        totals.add(page["total_count"])
        jobs.extend(page["jobs"])
    if totals != {len(jobs)}:
        raise ValueError(f"the pages hold {len(jobs)} jobs but count {sorted(totals)}")
    return jobs


def unacquired(job: dict) -> bool:
    return (job["conclusion"] == "cancelled" and job["runner_name"] in ("", None)
            and job["steps"] == [])


def folded_only(job: dict) -> bool:
    """`aggregate` failing only at its fold step, every earlier step green."""
    names = [step["name"] for step in job["steps"]]
    if job["name"] != "aggregate" or job["conclusion"] != "failure" or FOLD_STEP not in names:
        return False
    fold = names.index(FOLD_STEP)
    return (job["steps"][fold]["conclusion"] == "failure"
            and all(step["conclusion"] == "success" for step in job["steps"][:fold])
            and all(step["conclusion"] in ("success", "skipped")
                    for step in job["steps"][fold + 1:]))


def decide(conclusion: str, attempt: int, jobs: list[dict]) -> tuple[int, str]:
    if any(job["run_attempt"] != attempt for job in jobs):
        raise ValueError(f"a listed job is not from attempt {attempt}")
    if conclusion != "failure":
        return NO_RERUN, f"the run concluded {conclusion}"
    if attempt >= LAST_ATTEMPT:
        return NO_RERUN, f"attempt {attempt} is past the last automatic re-run"
    for job in jobs:
        if (job["conclusion"] not in ("success", "skipped")
                and not unacquired(job) and not folded_only(job)):
            return NO_RERUN, f"{job['name']} concluded {job['conclusion']}"
    starved = [job["name"] for job in jobs if unacquired(job)]
    if not starved:
        return NO_RERUN, "no job was cancelled before a runner took it"
    return RERUN, f"no runner took {', '.join(starved)}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--conclusion", required=True)
    parser.add_argument("--attempt", required=True, type=int)
    parser.add_argument("--jobs", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        jobs = listed_jobs(args.jobs.read_text(encoding="utf-8"))
        code, reason = decide(args.conclusion, args.attempt, jobs)
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f"rerun-unacquired: could not decide: {error!r}", file=sys.stderr)
        return UNDECIDED
    print(f"rerun-unacquired: {'rerun' if code == RERUN else 'no rerun'}: {reason}")
    return code


if __name__ == "__main__":
    sys.exit(main())
