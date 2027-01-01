"""Tests for the mutation-testing workflow (#873, #878).

The workflow ran ``uv run mutmut run > ... || true``. mutmut 3 exits non-zero
only when it cannot test the mutants at all, never for surviving mutants, so
``|| true`` masked exactly the failure worth seeing: for months the weekly run
stopped while collecting stats, checked no mutant, and reported success.

The step's script is run for real here, with ``uv`` replaced by a stub that
exits with the status under test. The assertions are on what the step does,
not on how its script is spelled.

The results step is run the same way, against a stub that lists canned
``mutmut results`` output. The run used to show only the surviving mutants,
so it gave neither the killed count nor a mutation score (#878).
"""

from __future__ import annotations

import fnmatch
import os
import random
import re
import signal
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW_PATH = Path(__file__).parent.parent / ".github" / "workflows" / "mutation.yml"

# GitHub runs a Linux step's script as `bash -e {0}` unless the step names a
# shell. The Windows runner's `bash` resolves to wsl.exe with no distribution
# installed (see tests/test_statusline_gh_user.py), and this workflow runs on
# ubuntu-latest only.
needs_bash = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the step runs under bash on Linux; the Windows runner has no usable bash",
)

# The step that runs mutmut also reads `free`, a Linux command macOS lacks.
needs_linux = pytest.mark.skipif(
    sys.platform != "linux",
    reason="the mutmut step runs Linux's `free`, and the workflow runs on ubuntu-latest only",
)


def _job() -> dict[str, Any]:
    """Return the workflow's only job."""
    # yaml.safe_load returns Any; bind to an annotated local for warn_return_any.
    data: dict[str, Any] = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    job: dict[str, Any] = data["jobs"]["mutate"]
    return job


def _jobs() -> dict[str, Any]:
    """Return every job of the workflow, by name."""
    data: dict[str, Any] = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    jobs: dict[str, Any] = data["jobs"]
    return jobs


def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _job()["steps"]
    return steps


def _step_index(command: str) -> int:
    """Return the index of the one step whose script runs *command*."""
    indexes = [i for i, step in enumerate(_steps()) if command in step.get("run", "")]
    assert len(indexes) == 1, f"expected one step running `{command}`, found {len(indexes)}"
    return indexes[0]


def _upload_paths(step: dict[str, Any]) -> list[str]:
    """Return the files an upload step names, one per line of its ``path``."""
    return [line.strip() for line in step["with"]["path"].splitlines() if line.strip()]


def _mutmut_run_index() -> int:
    """Return the index of the one step that runs ``mutmut run``."""
    return _step_index("mutmut run")


def _run_script(
    tmp_path: Path,
    index: int,
    uv_stub: str,
    env: dict[str, str] | None = None,
    steps: list[dict[str, Any]] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run step *index*'s script with *uv_stub* as ``uv`` and *env* added to its environment.

    The step comes from the ``mutate`` job unless *steps* names another job's.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(uv_stub, encoding="utf-8")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    script = tmp_path / "step.sh"
    script.write_text((steps or _steps())[index]["run"], encoding="utf-8")
    return subprocess.run(
        ["bash", "-e", str(script)],
        cwd=tmp_path,
        env={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", **(env or {})},
        capture_output=True,
        text=True,
        timeout=10,
    )


def _run_step(tmp_path: Path, *, mutmut_status: int) -> subprocess.CompletedProcess[str]:
    """Run the mutmut step's script with a ``uv`` stub that exits *mutmut_status*."""
    stub = f"#!/bin/bash\necho 'stub mutmut output'\nexit {mutmut_status}\n"
    return _run_script(tmp_path, _mutmut_run_index(), stub)


# `uv run mutmut results [--all BOOLEAN]`, answered as mutmut 3.8 does: killed
# mutants are left out unless --all is true.
_RESULTS_STUB = """\
#!/bin/bash
[ "$1 $2 $3" = "run mutmut results" ] || { echo "unexpected: uv $*" >&2; exit 2; }
shift 3
case " $* " in
  *" --all true "* | *" --all=true "*) cat "$STUB_RESULTS" ;;
  *) grep -v ': killed$' "$STUB_RESULTS" ;;
esac
"""

# 74 of 80 killed, as in #878's local run. Two of the rest have "no tests", a
# status with a space in it.
_MUTANTS = {"killed": 74, "survived": 4, "no tests": 2}


def _results_lines(counts: dict[str, int]) -> list[str]:
    """Return ``mutmut results --all true`` lines for *counts* mutants of each status."""
    statuses = [status for status, count in counts.items() for _ in range(count)]
    return [
        f"    package_name.core.x_greet__mutmut_{n}: {status}"
        for n, status in enumerate(statuses, start=1)
    ]


def _run_results_step(tmp_path: Path, lines: list[str]) -> subprocess.CompletedProcess[str]:
    """Run the results step's script with a ``uv`` stub whose mutmut lists *lines*."""
    listing = tmp_path / "listing.txt"
    listing.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    env = {
        "STUB_RESULTS": str(listing),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "step-summary.md"),
    }
    return _run_script(tmp_path, _step_index("mutmut results"), _RESULTS_STUB, env)


def _summary(result: subprocess.CompletedProcess[str]) -> str:
    """Return the log from the step's summary heading on."""
    assert result.returncode == 0, result.stdout + result.stderr
    _, found, summary = result.stdout.partition("=== Summary ===")
    assert found, f"no summary in the log:\n{result.stdout}"
    return summary


@needs_linux
def test_a_mutmut_failure_fails_the_step(tmp_path: Path) -> None:
    """mutmut exits 1 when its stats run fails, and the step must fail with it."""
    result = _run_step(tmp_path, mutmut_status=1)

    assert result.returncode != 0
    assert "::error::" in result.stdout


@needs_linux
def test_a_completed_run_passes_the_step(tmp_path: Path) -> None:
    """Surviving mutants leave mutmut's exit status at 0; the run stays informational."""
    result = _run_step(tmp_path, mutmut_status=0)

    assert result.returncode == 0, result.stdout + result.stderr
    log = tmp_path / "tmp" / "mutmut-run-raw.log"
    assert "stub mutmut output" in log.read_text(encoding="utf-8")


def _mutmut_script() -> str:
    return str(_steps()[_mutmut_run_index()]["run"])


def test_mutmut_parallelism_is_bounded() -> None:
    """mutmut starts one child per CPU; the 2026-12-13 runner was lost 52 minutes in (#1088)."""
    match = re.search(r"mutmut run\b[^\n|]*--max-children[ =](\d+)", _mutmut_script())

    assert match, "mutmut run has no --max-children"
    assert 1 <= int(match.group(1)) < 4


def test_mutmut_failure_is_not_masked_by_the_pipe() -> None:
    """The progress pipe must not swallow the exit status (#873)."""
    lines = [ln for ln in _mutmut_script().splitlines() if "mutmut run" in ln and "|" in ln]

    assert lines, "the mutmut line no longer streams its output"
    code = [ln for ln in _mutmut_script().splitlines() if not ln.lstrip().startswith("#")]
    assert not any("|| true" in ln for ln in code)
    assert "PIPESTATUS[0]" in _mutmut_script() or "pipefail" in _mutmut_script()


@needs_linux
def test_progress_is_streamed_to_the_log_and_kept_raw(tmp_path: Path) -> None:
    """A lost runner must leave mutmut's progress in the job log (#1088)."""
    stub = (
        "#!/bin/bash\n"
        "printf 'starting\\n'\n"
        "printf '\\r1/100 killed\\r2/100 killed\\n'\n"
        "printf 'Running mutation testing\\n'\n"
        "echo 'done'\n"
    )
    result = _run_script(tmp_path, _mutmut_run_index(), stub)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "starting" in result.stdout
    assert "1/100 killed" in result.stdout
    assert "Running mutation testing" not in result.stdout
    raw = (tmp_path / "tmp" / "mutmut-run-raw.log").read_text(encoding="utf-8")
    assert "Running mutation testing" in raw
    assert "2/100 killed" in raw


@needs_linux
def test_resources_are_logged_before_and_after_the_run(tmp_path: Path) -> None:
    """Memory and disk use around the run are the evidence a lost runner needs (#1088)."""
    result = _run_step(tmp_path, mutmut_status=1)

    assert "Resources before mutmut" in result.stdout
    assert "Resources after mutmut" in result.stdout
    assert result.stdout.index("Resources after") < result.stdout.index("::error::")


def test_nothing_turns_a_failed_step_green() -> None:
    """``continue-on-error`` would undo the step's failure at the job level."""
    assert not _steps()[_mutmut_run_index()].get("continue-on-error")
    assert not _job().get("continue-on-error")


def test_results_are_shown_and_uploaded_after_a_failure() -> None:
    """The steps after the run print its log and upload its results even when it fails."""
    later = _steps()[_mutmut_run_index() + 1 :]

    assert later, "no step prints or uploads the mutation results"
    assert all("always()" in str(step.get("if", "")) for step in later)


def test_the_mutmut_step_has_time_for_the_full_mutant_set() -> None:
    """The step's limit fits the hours-long run and stays inside the 360-minute job limit."""
    step = _steps()[_mutmut_run_index()]
    assert step["timeout-minutes"] == 330
    assert step["timeout-minutes"] <= 360


def test_property_tests_run_without_a_deadline() -> None:
    """The ``ci`` profile in tests/conftest.py has no deadline, as ci.yml relies on."""
    assert _job().get("env", {}).get("HYPOTHESIS_PROFILE") == "ci"


@needs_bash
def test_the_summary_counts_the_killed_mutants_and_gives_the_score(tmp_path: Path) -> None:
    """Run 36314365254 summarized its results as `6 survived`, with no killed count (#878)."""
    summary = _summary(_run_results_step(tmp_path, _results_lines(_MUTANTS)))

    assert re.search(r"^\s*74 killed$", summary, re.MULTILINE), summary
    assert re.search(r"^\s*4 survived$", summary, re.MULTILINE), summary
    assert re.search(r"^\s*2 no tests$", summary, re.MULTILINE), summary
    assert re.search(r"Mutation score: 92\.5%", summary), summary


@needs_bash
def test_the_uploaded_results_list_every_mutant(tmp_path: Path) -> None:
    """The artifact used to hold only the mutants the tests did not kill."""
    lines = _results_lines(_MUTANTS)
    _summary(_run_results_step(tmp_path, lines))
    (upload,) = [step for step in _steps() if "upload-artifact" in step.get("uses", "")]

    uploaded = tmp_path / next(p for p in _upload_paths(upload) if p.endswith("mutmut-results.txt"))
    assert uploaded.read_text(encoding="utf-8").splitlines() == lines


@needs_bash
def test_the_log_lists_only_the_mutants_not_killed(tmp_path: Path) -> None:
    """Triage works from the survivors (#830), and 74 killed lines would bury them."""
    lines = _results_lines(_MUTANTS)
    result = _run_results_step(tmp_path, lines)

    assert result.returncode == 0, result.stdout + result.stderr
    printed = set(result.stdout.splitlines())
    assert {line for line in lines if not line.endswith(": killed")} <= printed
    assert not {line for line in lines if line.endswith(": killed")} & printed


@needs_bash
def test_the_run_page_shows_the_score_and_the_counts(tmp_path: Path) -> None:
    """The step summary carries them, so a reader need not open the log."""
    _summary(_run_results_step(tmp_path, _results_lines(_MUTANTS)))
    page = (tmp_path / "step-summary.md").read_text(encoding="utf-8")

    rows = dict(re.findall(r"^\|\s*([a-z ]+?)\s*\|\s*(\d+)\s*\|$", page, re.MULTILINE))
    assert rows == {"killed": "74", "survived": "4", "no tests": "2"}
    assert re.search(r"Mutation score: 92\.5%", page), page


@needs_bash
def test_no_mutants_gives_no_score(tmp_path: Path) -> None:
    """A run that lists no mutants must neither divide by zero nor report a percentage."""
    result = _run_results_step(tmp_path, [])

    assert result.returncode != 0
    assert "::error::No mutant was checked" in result.stdout
    assert "%" not in result.stdout.partition("=== Summary ===")[2]


def test_report_runs_only_after_a_successful_mutate_job() -> None:
    """A failed mutmut run must leave the tracking issue alone (#1352)."""
    report = _jobs()["report"]

    assert report["needs"] == "mutate"
    assert "needs.mutate.result == 'success'" in report["if"]
    assert "always()" not in report["if"]


def test_only_report_can_write_issues() -> None:
    """``mutate`` runs project code, so it keeps read-only permissions."""
    data: dict[str, Any] = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert data["permissions"] == {"contents": "read"}
    writers = [n for n, j in _jobs().items() if "issues" in j.get("permissions", {})]
    assert writers == ["report"]
    assert _jobs()["report"]["permissions"]["issues"] == "write"
    assert "permissions" not in _jobs()["mutate"]


def test_report_reads_the_uploaded_artifact() -> None:
    """The download matches every shard's artifact, and the script gets the file inside it."""
    (upload,) = [s for s in _steps() if "upload-artifact" in s.get("uses", "")]
    steps = _jobs()["report"]["steps"]
    (download,) = [s for s in steps if "download-artifact" in s.get("uses", "")]
    (run,) = [s for s in steps if "mutation_issue.py" in s.get("run", "")]

    # #1088: each shard uploads its own artifact, named after the shard, so the
    # report downloads them all by the name's fixed prefix.
    assert download["with"]["pattern"] == upload["with"]["name"].split("${{")[0] + "*"
    assert f"{download['with']['path']}/mutmut-results.txt" in run["run"]
    assert any(p.endswith("mutmut-results.txt") for p in _upload_paths(upload))
    assert {"GH_TOKEN", "GH_REPO", "RUN_URL", "OWNER"} <= set(run["env"])


# `uv run mutmut show NAME`, as mutmut prints it: a `# name: status` line, then the diff.
# A mutant named in STUB_FAIL makes the stub fail.
_SHOW_STUB = """\
#!/bin/bash
[ "$1 $2 $3" = "run mutmut show" ] || { echo "unexpected: uv $*" >&2; exit 2; }
[ "$4" = "$STUB_FAIL" ] && exit 1
echo "# $4: survived"
echo "--- src/x.py"
echo "+++ src/x.py"
echo "-    a"
echo "+    b"
"""


def _run_gather(
    tmp_path: Path, lines: list[str] | None, fail: str = "none"
) -> subprocess.CompletedProcess[str]:
    """Run the gather step; *lines* None leaves the results file missing."""
    if lines is not None:
        (tmp_path / "tmp").mkdir()
        (tmp_path / "tmp" / "mutmut-results.txt").write_text(
            "".join(f"{line}\n" for line in lines), encoding="utf-8"
        )
    return _run_script(tmp_path, _step_index("mutmut show"), _SHOW_STUB, {"STUB_FAIL": fail})


@needs_bash
def test_the_gather_step_shows_only_the_mutants_not_killed(tmp_path: Path) -> None:
    result = _run_gather(tmp_path, _results_lines(_MUTANTS))

    assert result.returncode == 0, result.stdout + result.stderr
    diffs = (tmp_path / "tmp" / "mutmut-diffs.txt").read_text(encoding="utf-8")
    headers = [line for line in diffs.splitlines() if line.startswith("# ")]
    assert len(headers) == 6
    assert not any(h.startswith("# package_name.core.x_greet__mutmut_1:") for h in headers)
    assert "# package_name.core.x_greet__mutmut_75: survived" in headers


@needs_bash
def test_the_gather_step_writes_an_empty_file_without_results(tmp_path: Path) -> None:
    (tmp_path / "tmp").mkdir()
    result = _run_gather(tmp_path, None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "tmp" / "mutmut-diffs.txt").read_text(encoding="utf-8") == ""


@needs_bash
def test_the_gather_step_warns_and_goes_on_when_show_fails(tmp_path: Path) -> None:
    lines = _results_lines({"survived": 3})
    result = _run_gather(tmp_path, lines, fail="package_name.core.x_greet__mutmut_2")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::" in result.stdout
    diffs = (tmp_path / "tmp" / "mutmut-diffs.txt").read_text(encoding="utf-8")
    assert diffs.count("# package_name.core.") == 2


def test_the_gather_step_runs_after_the_results_and_always() -> None:
    index = _step_index("mutmut show")

    assert index > _step_index("mutmut results")
    assert "always()" in str(_steps()[index].get("if", ""))


def test_both_files_are_uploaded() -> None:
    (upload,) = [s for s in _steps() if "upload-artifact" in s.get("uses", "")]

    assert _upload_paths(upload) == ["tmp/mutmut-results.txt", "tmp/mutmut-diffs.txt"]


def test_report_installs_nothing_and_pins_setup_uv_like_mutate() -> None:
    mutate_uv = next(s for s in _steps() if "setup-uv" in s.get("uses", ""))
    steps = _jobs()["report"]["steps"]
    (uv,) = [s for s in steps if "setup-uv" in s.get("uses", "")]
    (run,) = [s for s in steps if "mutation_issue.py" in s.get("run", "")]

    assert uv["uses"] == mutate_uv["uses"]
    assert uv["with"]["enable-cache"] is True
    assert run["run"].startswith("uv run --no-project python tools/mutation_issue.py")
    assert "--diffs tmp/mutmut-diffs.txt" in run["run"]
    assert "--accepted .config/mutation-accepted.toml" in run["run"]
    assert not any("uv sync" in s.get("run", "") for s in steps)


def _code_lines(script: str) -> list[str]:
    return [ln for ln in script.splitlines() if not ln.lstrip().startswith("#")]


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _sampler_pid(result: subprocess.CompletedProcess[str]) -> int:
    match = re.search(r"memory sampler pid (\d+)", result.stdout)
    assert match, f"the step does not log the sampler's pid:\n{result.stdout}"
    return int(match.group(1))


def test_mutmut_children_get_a_memory_cap_before_mutmut_runs() -> None:
    """A runaway mutant must hit a limit, not the runner (#1088)."""
    code = _code_lines(_mutmut_script())
    caps = [i for i, ln in enumerate(code) if re.match(r"\s*ulimit -v \d+\s*$", ln)]
    runs = [i for i, ln in enumerate(code) if "mutmut run" in ln]

    assert caps, "no `ulimit -v` in the step"
    assert caps[0] < runs[0]
    kb = int(code[caps[0]].split()[-1])
    # Above what the test suite needs (it passes under 2 GiB), and three children
    # at the cap fit the 16 GB runner.
    assert 2 * 1024 * 1024 <= kb <= 5 * 1024 * 1024


@needs_linux
def test_the_stub_mutmut_runs_under_the_cap(tmp_path: Path) -> None:
    """The limit reaches the process that runs mutmut."""
    stub = '#!/bin/bash\necho "STUB_ULIMIT=$(ulimit -v)"\n'
    result = _run_script(tmp_path, _mutmut_run_index(), stub)

    assert result.returncode == 0, result.stdout + result.stderr
    match = re.search(r"STUB_ULIMIT=(\w+)", result.stdout)
    assert match, result.stdout
    assert match.group(1).isdigit()
    assert 2 * 1024 * 1024 <= int(match.group(1)) <= 5 * 1024 * 1024


@needs_linux
def test_memory_is_sampled_while_mutmut_runs(tmp_path: Path) -> None:
    """The log shows free memory and the biggest processes during the run (#1088)."""
    stub = "#!/bin/bash\necho 'stub start'\nsleep 1.5\necho 'stub end'\n"
    result = _run_script(tmp_path, _mutmut_run_index(), stub, {"MEM_SAMPLE_INTERVAL": "0.3"})

    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    # The progress filter buffers the stub's own lines, so place the samples
    # between the resource readings that bracket the run instead.
    start, end = out.index("Resources before"), out.index("Resources after")
    samples = [m.start() for m in re.finditer(r"=== Memory sample ", out)]
    assert len([s for s in samples if start < s < end]) >= 3, out
    assert re.search(r"^\s*PID\s+RSS\s+ELAPSED\s+COMMAND", out, re.MULTILINE), out
    assert out.count("Mem:") >= 5  # free -m: before, after and in samples


@needs_linux
def test_the_sampler_starts_before_mutmut(tmp_path: Path) -> None:
    result = _run_script(tmp_path, _mutmut_run_index(), "#!/bin/bash\necho 'stub start'\n")

    assert result.stdout.index("memory sampler pid") < result.stdout.index("stub start")


@needs_linux
@pytest.mark.parametrize("status", [0, 1])
def test_the_sampler_is_gone_when_the_step_ends(tmp_path: Path, status: int) -> None:
    """The step must neither hang on the sampler nor leave it running."""
    result = _run_step(tmp_path, mutmut_status=status)

    assert result.returncode == (1 if status else 0), result.stdout + result.stderr
    assert not _pid_alive(_sampler_pid(result))


@needs_linux
def test_a_stop_right_after_the_sleep_starts_leaves_no_sleep(tmp_path: Path) -> None:
    """A sleep left behind holds the step's output open for a whole interval (#1194).

    The step's script gets a pause right behind the line that starts the sleep, and the stub
    ends mutmut once the sampler is in that pause, so the stop arrives there.
    """
    start = 'sleep "$SAMPLE_INTERVAL" &\n'
    steps = _steps()
    step = steps[_mutmut_run_index()]
    assert step["run"].count(start) == 1
    step["run"] = step["run"].replace(start, f"{start}touch in-pause; command sleep 1\n")
    stub = "#!/bin/bash\nuntil [ -e in-pause ]; do sleep 0.05; done\n"

    # a leftover sleep of 60 seconds would run into _run_script's timeout
    result = _run_script(tmp_path, _mutmut_run_index(), stub, steps=steps)

    assert result.returncode == 0, result.stdout + result.stderr


def _sampler_function() -> str:
    match = re.search(r"^sample_memory\(\) \{.*?^\}$", _mutmut_script(), re.MULTILINE | re.DOTALL)
    assert match, "the step has no sample_memory function"
    return match.group(0)


def test_a_sample_runs_no_pipeline() -> None:
    """A stop must never meet a half-started pipeline (#1218).

    A TERM that arrives while bash starts `ps | head | cut` runs the trap before `head`
    exists, and `ps` blocks on the full pipe for ever.
    """
    body = "\n".join(_code_lines(_sampler_function()))

    assert not re.search(r"\|(?!\|)", body), body


@needs_linux
def test_a_stop_at_any_point_of_a_sample_ends_the_sampler(tmp_path: Path) -> None:
    """Whenever the TERM arrives, the sampler ends and leaves no child behind (#1218).

    The interval is 0, so the sampler spends its time inside a sample and the stops land at
    every point of it. Before the fix, about one stop in 250 hung the sampler.
    """
    (tmp_path / "tmp").mkdir()
    script = tmp_path / "sampler.sh"
    script.write_text(
        f"SAMPLE_INTERVAL=0\n{_sampler_function()}\nsample_memory\n", encoding="utf-8"
    )
    stuck: list[int] = []

    def stop_once(seed: int) -> None:
        proc = subprocess.Popen(
            ["bash", str(script)],
            cwd=tmp_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(random.Random(seed).uniform(0.0, 0.06))
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            stuck.append(proc.pid)
            # stop what this test started, by PID: its child first, so the bash can end
            for pid in _children_of(proc.pid):
                os.kill(pid, signal.SIGKILL)
            proc.kill()
            proc.wait()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(stop_once, range(400)))

    assert not stuck, f"{len(stuck)} of 400 samplers did not end after a TERM"


def _children_of(pid: int) -> list[int]:
    out = subprocess.run(["ps", "-o", "pid=", "--ppid", str(pid)], capture_output=True, text=True)
    return [int(p) for p in out.stdout.split()]


def test_the_step_kills_no_process_by_name() -> None:
    """Another job's or the owner's process could share a name; kill by PID only."""
    script = "\n".join(_code_lines(_mutmut_script()))

    assert "pkill" not in script
    assert "killall" not in script
    assert "pgrep" not in script


# --- #1088: the run is split into shards by source path ---------------------

SRC = Path(__file__).parent.parent / "src"


def _shards() -> list[dict[str, str]]:
    include: list[dict[str, str]] = _job()["strategy"]["matrix"]["include"]
    return include


def _globs(shard: dict[str, str]) -> list[str]:
    return shard["globs"].split()


def _module_keys() -> dict[str, str]:
    """Return a mutant name of each source module that defines something, by module name.

    mutmut names a mutant ``<dotted module>.x_<function>__mutmut_<n>``, with a
    class's methods as ``x\u01c1<Class>\u01c1<method>``, and drops a package's
    ``__init__`` from the dotted name.
    """
    keys: dict[str, str] = {}
    for path in sorted(SRC.rglob("*.py")):
        if "def " not in path.read_text(encoding="utf-8"):
            continue
        parts = list(path.relative_to(SRC).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        module = ".".join(parts)
        keys[module] = f"{module}.x_f__mutmut_1"
    return keys


def _matching(key: str) -> list[str]:
    return [
        shard["shard"]
        for shard in _shards()
        if any(fnmatch.fnmatchcase(key, glob) for glob in _globs(shard))
    ]


def test_mutate_runs_a_matrix_of_shards() -> None:
    """One job could not finish the ~39,845 mutants within its limit (#1088)."""
    shards = _shards()

    assert len(shards) > 1
    assert all(shard["shard"] and shard["globs"].strip() for shard in shards)
    names = [shard["shard"] for shard in shards]
    assert len(names) == len(set(names))
    matrix = _job()["strategy"]
    # One failing shard must not stop the others, or their results are lost.
    assert matrix["fail-fast"] is False
    assert _job()["env"]["MUTANT_GLOBS"] == "${{ matrix.globs }}"
    assert _job()["env"]["SHARD"] == "${{ matrix.shard }}"


def test_every_source_module_is_in_exactly_one_shard() -> None:
    """A module in no shard is never tested; one in two is tested twice."""
    keys = _module_keys()
    assert keys, "no source module found"

    wrong = {module: _matching(key) for module, key in keys.items() if len(_matching(key)) != 1}

    assert not wrong, f"each module needs exactly one shard in mutation.yml: {wrong}"


def test_every_shard_has_something_to_run() -> None:
    """mutmut asserts when its globs match no mutant, which fails the job."""
    keys = _module_keys().values()

    empty = [
        s["shard"]
        for s in _shards()
        if not any(fnmatch.fnmatchcase(k, g) for k in keys for g in _globs(s))
    ]

    assert not empty


def test_a_package_prefix_does_not_catch_a_longer_sibling() -> None:
    """`libs.plugins.*` must not take `libs.plugininstall`, which `libs.plugins*` would."""
    assert _matching("bastproxy.libs.plugininstall.x_f__mutmut_1") == ["libs-plugins"]
    assert _matching("bastproxy.libs.plugins.x_f__mutmut_1") == ["libs-plugins"]
    assert all(glob.endswith((".*", ".x*")) for shard in _shards() for glob in _globs(shard))


def test_libs_net_is_kept_apart_from_the_rest() -> None:
    """Its mutants are the slow tail, so a shard of it holds nothing else."""
    for shard in _shards():
        net = [glob.startswith("bastproxy.libs.net.") for glob in _globs(shard)]
        assert all(net) or not any(net), shard["shard"]
    assert sum(1 for s in _shards() if _globs(s)[0].startswith("bastproxy.libs.net.")) > 1


def test_the_slowest_net_module_runs_in_a_shard_of_its_own() -> None:
    """Run 49640903382: net-telnet took 4 h 39 min, nearly all of it negotiation mutants.

    From 21:51 to 01:12 the memory samples show only `negotiation` mutants running, so
    the module is its own shard and the other telnet modules share another.
    """
    by_shard = {shard["shard"]: _globs(shard) for shard in _shards()}
    assert by_shard["net-negotiation"] == ["bastproxy.libs.net.negotiation.*"]
    assert "bastproxy.libs.net.negotiation.*" not in by_shard["net-telnet"]
    assert {"bastproxy.libs.net.telopt.*", "bastproxy.libs.net.oob.*"} <= set(
        by_shard["net-telnet"]
    )


def _stub_recording_args(tmp_path: Path) -> str:
    return f'#!/bin/bash\nprintf \'%s\\n\' "$@" > "{tmp_path / "args.txt"}"\n'


@needs_linux
def test_a_shard_passes_its_globs_to_mutmut_unexpanded(tmp_path: Path) -> None:
    """The shell must not expand the globs against files that happen to match."""
    (tmp_path / "bastproxy.a.x").write_text("", encoding="utf-8")
    env = {"MUTANT_GLOBS": "bastproxy.a.* bastproxy.b.x*"}
    result = _run_script(tmp_path, _mutmut_run_index(), _stub_recording_args(tmp_path), env)

    assert result.returncode == 0, result.stdout + result.stderr
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").split()
    assert args[-2:] == ["bastproxy.a.*", "bastproxy.b.x*"]
    assert args[args.index("--max-children") + 1] == "3"


@needs_linux
def test_without_globs_mutmut_runs_every_mutant(tmp_path: Path) -> None:
    result = _run_script(tmp_path, _mutmut_run_index(), _stub_recording_args(tmp_path))

    assert result.returncode == 0, result.stdout + result.stderr
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").split()
    assert args[-2:] == ["--max-children", "3"]


@needs_linux
def test_the_per_mutant_listing_stays_out_of_the_streamed_log(tmp_path: Path) -> None:
    """With names given, mutmut ends by printing a line for each mutant; the log needs no 6,000."""
    stub = "#!/bin/bash\necho 'starting'\necho '\U0001f389 pkg.a.x_f__mutmut_1'\n"
    result = _run_script(tmp_path, _mutmut_run_index(), stub)

    assert "starting" in result.stdout
    assert "__mutmut_" not in result.stdout
    raw = (tmp_path / "tmp" / "mutmut-run-raw.log").read_text(encoding="utf-8")
    assert "pkg.a.x_f__mutmut_1" in raw


@needs_bash
def test_a_shard_keeps_only_its_own_results(tmp_path: Path) -> None:
    """`mutmut results` lists every mutant; those of other shards show as not checked."""
    lines = [
        "    pkg.a.x_f__mutmut_1: killed",
        "    pkg.a.x_f__mutmut_2: survived",
        "    pkg.b.x_g__mutmut_1: not checked",
        "    pkg.bb.x_g__mutmut_1: not checked",
    ]
    listing = tmp_path / "listing.txt"
    listing.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    env = {
        "STUB_RESULTS": str(listing),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "step-summary.md"),
        "MUTANT_GLOBS": "pkg.a.* pkg.c.*",
        "SHARD": "demo",
    }
    result = _run_script(tmp_path, _step_index("mutmut results"), _RESULTS_STUB, env)

    assert result.returncode == 0, result.stdout + result.stderr
    uploaded = (tmp_path / "tmp" / "mutmut-results.txt").read_text(encoding="utf-8")
    assert uploaded.splitlines() == lines[:2]
    page = (tmp_path / "step-summary.md").read_text(encoding="utf-8")
    assert "not checked" not in page
    assert "Mutation score: 50.0%" in page
    assert "shard demo" in page


def test_each_shard_uploads_its_own_artifact() -> None:
    """Artifact names are unique within a run, so a matrix needs one per shard."""
    (upload,) = [s for s in _steps() if "upload-artifact" in s.get("uses", "")]

    assert "${{ matrix.shard }}" in upload["with"]["name"]
    assert any(p.endswith("mutmut-results.txt") for p in _upload_paths(upload))
    assert "always()" in str(upload["if"])


def _report_steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _jobs()["report"]["steps"]
    return steps


def _combine_index() -> int:
    indexes = [
        i for i, s in enumerate(_report_steps()) if "mutation-results-*/" in s.get("run", "")
    ]
    assert len(indexes) == 1
    return indexes[0]


def test_report_combines_the_shards_before_it_reads_them() -> None:
    steps = _report_steps()
    (download,) = [s for s in steps if "download-artifact" in s.get("uses", "")]
    (issue,) = [i for i, s in enumerate(steps) if "mutation_issue.py" in s.get("run", "")]

    assert "merge-multiple" not in download["with"], "shards would overwrite one another's file"
    assert steps.index(download) < _combine_index() < issue
    assert f"{download['with']['path']}/mutmut-results.txt" in steps[_combine_index()]["run"]


@needs_bash
def test_report_combines_the_shards_and_gives_the_overall_score(tmp_path: Path) -> None:
    """Two shards' files make one file and one score, over all their mutants."""
    lines = _results_lines(_MUTANTS)
    for shard, part in (("a", lines[:50]), ("b", lines[50:])):
        folder = tmp_path / "tmp" / f"mutation-results-{shard}"
        folder.mkdir(parents=True)
        (folder / "mutmut-results.txt").write_text(
            "".join(f"{ln}\n" for ln in part), encoding="utf-8"
        )
    env = {"GITHUB_STEP_SUMMARY": str(tmp_path / "step-summary.md")}
    result = _run_script(
        tmp_path, _combine_index(), "#!/bin/bash\nexit 2\n", env, steps=_report_steps()
    )

    assert result.returncode == 0, result.stdout + result.stderr
    combined = (tmp_path / "tmp" / "mutmut-results.txt").read_text(encoding="utf-8")
    assert combined.splitlines() == lines
    page = (tmp_path / "step-summary.md").read_text(encoding="utf-8")
    rows = dict(re.findall(r"^\|\s*([a-z ]+?)\s*\|\s*(\d+)\s*\|$", page, re.MULTILINE))
    assert rows == {"killed": "74", "survived": "4", "no tests": "2"}
    assert "Mutation score: 92.5%" in page
    assert "Shards: 2" in result.stdout


@needs_bash
def test_report_with_no_shard_results_gives_no_score(tmp_path: Path) -> None:
    env = {"GITHUB_STEP_SUMMARY": str(tmp_path / "step-summary.md")}
    (tmp_path / "tmp").mkdir()
    result = _run_script(
        tmp_path, _combine_index(), "#!/bin/bash\nexit 2\n", env, steps=_report_steps()
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "%" not in result.stdout
    assert (tmp_path / "tmp" / "mutmut-results.txt").read_text(encoding="utf-8") == ""


# `uv run mutmut results --all true` that lists $STUB_RESULTS, writes
# $STUB_STDERR to stderr and exits with $STUB_STATUS (#1518).
_FAILING_RESULTS_STUB = """\
#!/bin/bash
cat "$STUB_RESULTS"
cat "$STUB_STDERR" >&2
exit "$STUB_STATUS"
"""


def _run_results_with(
    tmp_path: Path,
    lines: list[str],
    *,
    status: int = 0,
    stderr: str = "",
    mutmut_outcome: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the results step with a mutmut that lists *lines*, then exits *status* after *stderr*."""
    (tmp_path / "listing.txt").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    (tmp_path / "stderr.txt").write_text(stderr, encoding="utf-8")
    env = {
        "STUB_RESULTS": str(tmp_path / "listing.txt"),
        "STUB_STDERR": str(tmp_path / "stderr.txt"),
        "STUB_STATUS": str(status),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "step-summary.md"),
    }
    if mutmut_outcome is not None:
        env["MUTMUT_OUTCOME"] = mutmut_outcome
    return _run_script(tmp_path, _step_index("mutmut results"), _FAILING_RESULTS_STUB, env)


@needs_bash
@pytest.mark.parametrize(
    "counts",
    [
        pytest.param({}, id="nothing-listed"),
        pytest.param({"not checked": 10}, id="all-not-checked"),
        pytest.param({"no tests": 3, "skipped": 2}, id="no-test-ran"),
        pytest.param({"suspicious": 2, "segfault": 1, "not checked": 4}, id="no-verdict"),
    ],
)
def test_a_run_that_checked_no_mutant_fails_the_step(
    tmp_path: Path, counts: dict[str, int]
) -> None:
    """The step fails after it wrote the log and the summary, and says why (#1518)."""
    result = _run_results_with(tmp_path, _results_lines(counts))

    assert result.returncode != 0
    assert "::error::No mutant was checked" in result.stdout
    assert "Mutation score:" in result.stdout
    assert "Mutation score:" in (tmp_path / "step-summary.md").read_text(encoding="utf-8")


@needs_bash
@pytest.mark.parametrize(
    "counts",
    [
        pytest.param({"killed": 10}, id="every-mutant-killed"),
        pytest.param({"killed": 1, "not checked": 9}, id="cut-short"),
        pytest.param({"survived": 1, "not checked": 9}, id="one-survived"),
        pytest.param({"timeout": 1, "not checked": 9}, id="one-timed-out"),
    ],
)
def test_a_run_that_checked_some_mutant_passes_the_step(
    tmp_path: Path, counts: dict[str, int]
) -> None:
    result = _run_results_with(tmp_path, _results_lines(counts))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::error::" not in result.stdout


@needs_bash
def test_a_crash_of_mutmut_results_fails_the_step_and_shows_its_error(tmp_path: Path) -> None:
    """Its exit status and error are kept, not thrown away with `|| true`."""
    result = _run_results_with(
        tmp_path, [], status=1, stderr="Traceback: cannot read mutants/mutmut-stats.json\n"
    )

    assert result.returncode != 0
    assert "::error::mutmut results failed with exit status 1" in result.stdout
    assert "cannot read mutants/mutmut-stats.json" in result.stdout
    assert "No mutant was checked" not in result.stdout


@needs_bash
def test_a_crash_after_a_partial_listing_still_fails_the_step(tmp_path: Path) -> None:
    result = _run_results_with(tmp_path, _results_lines({"killed": 5}), status=1, stderr="boom\n")

    assert result.returncode != 0
    assert "mutmut results failed" in result.stdout


@needs_bash
@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped"])
def test_the_step_adds_no_error_when_the_run_step_did_not_succeed(
    tmp_path: Path, outcome: str
) -> None:
    """The run step has failed the job already; this step still prints the log and summary."""
    result = _run_results_with(tmp_path, [], mutmut_outcome=outcome)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::error::" not in result.stdout
    assert "=== Summary ===" in result.stdout


def test_the_results_step_is_told_the_outcome_of_the_run_step() -> None:
    run = _steps()[_mutmut_run_index()]
    results = _steps()[_step_index("mutmut results")]

    assert run["id"] == "mutmut"
    assert results["env"]["MUTMUT_OUTCOME"] == "${{ steps.mutmut.outcome }}"
    assert results["if"] == "always()"
