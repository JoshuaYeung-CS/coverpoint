"""Guards on the experiment's honesty, not on the device.

They fail if the confirmatory sample was scored without a frozen plan behind it, or if a
frozen file changed after the sample was opened. The tests that read the git history are
skipped in a copy that has none (a ZIP, `git archive`, a shallow clone).
"""
import hashlib
import json
import shutil
import subprocess

import pytest

from harness import guard
from harness.common import RESULTS, ROOT, load


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def needs_history():
    if not guard.has_git():
        pytest.skip("this copy has no git history")
    if git("rev-parse", "--is-shallow-repository") == "true":
        pytest.skip("shallow clone: the history these checks read is not here")


def test_confirmatory_needs_a_frozen_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "PREREG_JSON", tmp_path / "missing.json")
    with pytest.raises(guard.PreregError):
        guard.check_sample_allowed("confirmatory", 1, 1)


def test_confirmatory_refuses_an_unregistered_seed():
    if not guard.PREREG_JSON.exists():
        pytest.skip("plan not written yet")
    plan = load(guard.PREREG_JSON)
    with pytest.raises(guard.PreregError):
        guard.check_sample_allowed("confirmatory", plan["confirmatory"]["seed"] + 1, plan["confirmatory"]["count"])


def test_development_sample_is_always_allowed():
    guard.check_sample_allowed("dev", 123, 5)


def test_confirmatory_results_imply_an_opening_record():
    conf = RESULTS / "confirmatory"
    if not conf.exists():
        pytest.skip("confirmatory sample not opened yet")
    needs_history()
    assert guard.OPENED.exists(), "confirmatory results exist without OPENED.json"
    opened = load(guard.OPENED)
    # the plan was committed at or before the opening commit, and has not changed since
    assert git("cat-file", "-t", opened["commit"]) == "commit"
    for path in ("docs/PREREG.md", "docs/prereg.json"):
        assert git("diff", "--stat", opened["commit"], "HEAD", "--", path) == "", f"{path} changed after opening"
    assert load(guard.PREREG_JSON)["status"] == "frozen"


def test_frozen_files_have_not_drifted():
    """A frozen file must still be what it was when the sample was opened. The only way
    round that is an entry in docs/amendments.json, which names the file, its new hash and
    the item in docs/DEVIATIONS.md that explains the change. OPENED.json is never edited."""
    if not guard.OPENED.exists():
        pytest.skip("confirmatory sample not opened yet")
    frozen = load(guard.OPENED)["frozen_sha256"]
    amendments = load(ROOT / "docs" / "amendments.json") if (ROOT / "docs" / "amendments.json").exists() else {}
    deviations = (ROOT / "docs" / "DEVIATIONS.md").read_text()
    for path, digest in frozen.items():
        now = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
        if now == digest:
            continue
        assert path in amendments and amendments[path]["sha256"] == now, \
            f"{path} changed after the confirmatory sample was opened"
        assert path in deviations, f"{path} is amended but docs/DEVIATIONS.md does not mention it"


def test_results_files_are_as_produced():
    """The committed confirmatory outcomes must be the ones written at the opening commit's
    successor: no amendment is allowed to touch results/."""
    if not guard.OPENED.exists():
        pytest.skip("confirmatory sample not opened yet")
    needs_history()
    changed = git("log", "--format=%h", "--", "results/confirmatory/outcomes.json",
                  "results/confirmatory/score.json", "results/confirmatory/mutants.json").split()
    assert len(changed) == 1, f"confirmatory results were committed more than once: {changed}"


@pytest.fixture
def copy_without_git(tmp_path, monkeypatch):
    """The frozen files and the two records, in a folder with no history, with the guard pointed at it."""
    if not guard.OPENED.exists():
        pytest.skip("confirmatory sample not opened yet")
    records = ["results/confirmatory/OPENED.json", "docs/amendments.json"]
    for path in [*load(guard.OPENED)["frozen_sha256"], *records]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, tmp_path / path)
    for name, path in (("ROOT", "."), ("PREREG_JSON", "docs/prereg.json"), ("OPENED", records[0]),
                       ("AMENDMENTS", records[1])):
        monkeypatch.setattr(guard, name, tmp_path / path)
    return tmp_path


def registered():
    reg = load(guard.PREREG_JSON)["confirmatory"]
    return "confirmatory", reg["seed"], reg["count"]


def test_a_copy_without_history_may_redraw_the_opened_sample(copy_without_git):
    guard.check_sample_allowed(*registered())


@pytest.mark.parametrize("path", ["rtl/cp_uart.sv", "docs/PREREG.md", "harness/guard.py", "harness/score.py"])
def test_a_copy_without_history_refuses_a_changed_file(copy_without_git, path):
    raw = bytearray((copy_without_git / path).read_bytes())
    raw[len(raw) // 2] ^= 1
    (copy_without_git / path).write_bytes(raw)
    with pytest.raises(guard.PreregError, match=path):
        guard.check_sample_allowed(*registered())


@pytest.mark.parametrize("path, accepted", [("harness/score.py", True), ("docs/PREREG.md", False),
                                            ("docs/prereg.json", False)])
def test_an_amendment_never_covers_the_plan(copy_without_git, path, accepted):
    f = copy_without_git / path
    f.write_bytes(f.read_bytes() + b"\n")
    amended = load(guard.AMENDMENTS)
    amended[path] = {"sha256": hashlib.sha256(f.read_bytes()).hexdigest()}
    guard.AMENDMENTS.write_text(json.dumps(amended))
    if accepted:
        guard.check_sample_allowed(*registered())
    else:
        with pytest.raises(guard.PreregError, match=path):
            guard.check_sample_allowed(*registered())


def test_a_copy_without_history_refuses_missing_and_added_files(copy_without_git):
    (copy_without_git / "rtl" / "extra.sv").write_text("module extra; endmodule\n")
    (copy_without_git / "formal" / "env.svh").unlink()
    with pytest.raises(guard.PreregError) as e:
        guard.check_sample_allowed(*registered())
    assert "rtl/extra.sv" in str(e.value) and "formal/env.svh" in str(e.value)


def test_a_copy_without_history_needs_the_opening_record(copy_without_git):
    guard.OPENED.unlink()
    with pytest.raises(guard.PreregError, match="no OPENED.json"):
        guard.check_sample_allowed(*registered())
