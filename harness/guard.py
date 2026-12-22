"""The pre-registration guard.

The development sample may be regenerated and looked at freely. The confirmatory sample
may only be drawn when docs/prereg.json says the plan is frozen, the seed and count asked
for are the registered ones, and everything the score depends on (design, bench, formal
properties, harness, the plan itself) is committed with no local changes. The first time
that happens, results/confirmatory/OPENED.json records the commit and a hash of every
frozen file; tests/test_guards.py fails if those files drift afterwards.

A copy with no git history (a GitHub ZIP, `git archive`) cannot be asked what is committed.
There the frozen files must match the hashes in OPENED.json, or an amended hash listed in
docs/amendments.json.
"""
from __future__ import annotations

import datetime
import hashlib
import subprocess

from .common import RESULTS, ROOT, dump, load

PREREG_JSON = ROOT / "docs" / "prereg.json"
OPENED = RESULTS / "confirmatory" / "OPENED.json"
AMENDMENTS = ROOT / "docs" / "amendments.json"
# Everything that can change an outcome. harness/report.py only renders results and is
# deliberately not in the list.
FROZEN_DIRS = ("rtl", "bench", "formal")
FROZEN_FILES = ("docs/PREREG.md", "docs/prereg.json", "docs/SPEC.md", "requirements.txt", "Makefile",
                "harness/common.py", "harness/mutants.py", "harness/simrun.py", "harness/formal.py",
                "harness/equiv.py", "harness/aig.py", "harness/score.py", "harness/run.py",
                "harness/prove.py", "harness/guard.py")


# The plan itself. An amendment can never cover these two, with or without git history.
PLAN = ("docs/PREREG.md", "docs/prereg.json")


class PreregError(RuntimeError):
    pass


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def has_git() -> bool:
    """Whether this folder is itself a git work tree (not merely inside some other one)."""
    return (ROOT / ".git").exists()


def check_against_opening_record() -> None:
    """The no-history check: every recorded file is what it was, or a listed amendment of it
    (never for the plan itself), and nothing has been added to the frozen folders."""
    if not OPENED.exists():
        raise PreregError("no git history and no OPENED.json: nothing shows the plan was frozen first")
    recorded = load(OPENED)["frozen_sha256"]
    amended = load(AMENDMENTS) if AMENDMENTS.exists() else {}
    bad = []
    for path, digest in recorded.items():
        f = ROOT / path
        now = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else "missing"
        if now != digest and (path in PLAN or now != amended.get(path, {}).get("sha256")):
            bad.append(path)
    for d in FROZEN_DIRS:
        bad += [p for p in (f.relative_to(ROOT).as_posix() for f in (ROOT / d).rglob("[!.]*") if f.is_file())
                if p not in recorded and "posthoc" not in p and "__pycache__" not in p]
    if bad:
        raise PreregError("frozen files differ from results/confirmatory/OPENED.json:\n" + "\n".join(sorted(bad)))


def frozen_paths() -> list[str]:
    tracked = git("ls-files", "--", *FROZEN_DIRS, *FROZEN_FILES).split()
    return sorted(p for p in tracked if "posthoc" not in p)


def frozen_hashes() -> dict[str, str]:
    return {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in frozen_paths()}


def check_sample_allowed(sample: str, seed: int, count: int) -> None:
    if sample != "confirmatory":
        return
    if not PREREG_JSON.exists():
        raise PreregError("docs/prereg.json does not exist: the confirmatory sample stays sealed")
    plan = load(PREREG_JSON)
    if plan.get("status") != "frozen":
        raise PreregError("docs/prereg.json is not marked frozen")
    reg = plan["confirmatory"]
    if (seed, count) != (reg["seed"], reg["count"]):
        raise PreregError(f"registered seed/count are {reg['seed']}/{reg['count']}, got {seed}/{count}")
    if not has_git():
        check_against_opening_record()
        return
    dirty = git("status", "--porcelain", "--", *FROZEN_DIRS, *FROZEN_FILES).strip()
    if dirty:
        raise PreregError("uncommitted changes in frozen paths:\n" + dirty)
    if not OPENED.exists():
        dump(OPENED, {
            "commit": git("rev-parse", "HEAD").strip(),
            "opened_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "frozen_sha256": frozen_hashes(),
        })
