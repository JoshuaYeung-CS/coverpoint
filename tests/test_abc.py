"""An ABC run that did not finish is an error, never a survivor, and parallel checks only read
the files they share."""
import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from harness import aig, equiv, formal, run
from harness.common import BUILD, ROOT, TOP

HAS_ABC = pytest.mark.skipif(not aig.ABC.exists(), reason="ABC is not built (make tools)")


@pytest.mark.parametrize("out", ["", "Segmentation fault: 11\n", "ABC command line: \"read_aiger m1.aig\".\n"])
def test_output_with_no_result_line_is_an_error(out):
    assert aig.parse(out) == {"status": "ERROR"}


def test_the_known_result_lines_still_parse():
    assert aig.parse("Output 3 of miter \"m\" was asserted in frame 7.") == {"status": "FAIL", "output": 3, "frame": 7}
    assert aig.parse("Property proved.  Time = 0.1 sec") == {"status": "PROVED"}
    assert aig.parse("No output asserted in 25 frames.") == {"status": "UNDECIDED", "frames": 25}
    assert aig.parse("Reached timeout (900 seconds) in frame 12.") == {"status": "UNDECIDED", "frames": 12}


@pytest.mark.parametrize("code, out", [(0, ""), (-11, "No output asserted in 25 frames."), (1, "")])
def test_a_failed_run_raises(tmp_path, monkeypatch, code, out):
    monkeypatch.setattr(aig.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, code, out, ""))
    with pytest.raises(RuntimeError, match="no result"):
        aig.run_abc(tmp_path / "m1.aig", "bmc3 -F 25 -T 900")


@HAS_ABC
def test_a_corrupt_file_raises(tmp_path):
    (tmp_path / "m1.aig").write_bytes(b"aig 5 1 1 1 3\ngarbage")
    with pytest.raises(RuntimeError, match="no result"):
        aig.run_abc(tmp_path / "m1.aig", "scorr; dc2; bmc3 -F 25 -T 60")


@HAS_ABC
def test_a_network_left_with_no_latches_stops_the_bounded_search(tmp_path):
    # One latch that never leaves 0, so scorr removes it and nothing sequential is left. ABC's bmc3
    # refuses such a network and still exits 0: an error here, not a survivor. pdr can decide it.
    (tmp_path / "m1.aig").write_bytes(b"aig 2 1 1 1 0\n0\n4\n")
    with pytest.raises(RuntimeError, match="Does not work for combinational networks"):
        aig.run_abc(tmp_path / "m1.aig", "scorr; dc2; bmc3 -F 25 -T 60")
    text, _ = aig.run_abc(tmp_path / "m1.aig", "scorr; dc2; bmc3 -F 25 -T 60; pdr -F 50 -T 60")
    assert aig.parse(text) == {"status": "PROVED"}


@HAS_ABC
def test_a_normal_undecided_run_does_not_raise(tmp_path):
    # Eight latches in a row fed by the one input, and a ninth that keeps its value only while
    # the eighth is 1. It starts at 0, so it is never asserted, and five frames are too few to
    # reach every state. Binary AIGER: header, next state of each latch, output, one AND gate.
    nexts = [2, 4, 6, 8, 10, 12, 14, 16, 22]
    (tmp_path / "m1.aig").write_bytes(b"aig 11 1 9 1 1\n" + b"".join(b"%d\n" % x for x in [*nexts, 20]) + b"\x02\x02")
    text, _ = aig.run_abc(tmp_path / "m1.aig", "bmc3 -F 5 -T 60")
    assert aig.parse(text) == {"status": "UNDECIDED", "frames": 5}


def shared(sample, arm):
    names = {"formal": [*formal.PROPERTY_FILES, f"{TOP}_mut.v"], "equiv": ["miter.sv", "env.svh", f"{TOP}_mut.v"]}
    return [BUILD / sample / arm / n for n in names[arm]]


@pytest.mark.parametrize("arm", ["formal", "equiv"])
def test_32_checks_at_once_never_write_a_shared_file(tmp_path, monkeypatch, arm):
    """Tools stubbed out: what is tested is who writes the files the checks share, and when."""
    module = {"formal": formal, "equiv": equiv}[arm]
    monkeypatch.setattr(module, "BUILD", tmp_path)
    monkeypatch.setitem(globals(), "BUILD", tmp_path)
    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / f"{TOP}_mut.v").write_text("module m; endmodule\n")
    module.stage("dev")
    before = {f: (f.stat().st_mtime_ns, f.stat().st_ino) for f in shared("dev", arm)}
    seen = []

    def build(work, name, reads, top):
        seen.append([hashlib.sha256(f.read_bytes()).hexdigest() for f in shared("dev", arm)])
        return work / f"{name}.aig"

    monkeypatch.setattr(module, "build_aig", build)
    monkeypatch.setattr(module, "run_abc", lambda aig, commands: ("No output asserted in 25 frames.", 0.0))
    call = {"formal": lambda _: formal.check("dev", 0, 25, 1), "equiv": lambda _: equiv.classify("dev", 0, 25)}[arm]
    with ThreadPoolExecutor(32) as ex:
        recs = list(ex.map(call, range(32)))
    assert all(r == recs[0] for r in recs) and len(seen) == 32 and all(s == seen[0] for s in seen)
    assert {f: (f.stat().st_mtime_ns, f.stat().st_ino) for f in shared("dev", arm)} == before


def test_the_runner_stages_before_it_starts_a_pool():
    text = (ROOT / "harness" / "run.py").read_text()
    assert text.index("formal.stage(sample)") < text.index("formal.check(sample")
    assert text.index("equiv.stage(sample)") < text.index("equiv.classify(sample")
    assert run.formal is formal and run.equiv is equiv
