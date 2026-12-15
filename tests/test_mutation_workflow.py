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

import os
import re
import stat
import subprocess
import sys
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


def _mutmut_run_index() -> int:
    """Return the index of the one step that runs ``mutmut run``."""
    return _step_index("mutmut run")


def _run_script(
    tmp_path: Path, index: int, uv_stub: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run step *index*'s script with *uv_stub* as ``uv`` and *env* added to its environment."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(uv_stub, encoding="utf-8")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    script = tmp_path / "step.sh"
    script.write_text(_steps()[index]["run"], encoding="utf-8")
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


@needs_bash
def test_a_mutmut_failure_fails_the_step(tmp_path: Path) -> None:
    """mutmut exits 1 when its stats run fails, and the step must fail with it."""
    result = _run_step(tmp_path, mutmut_status=1)

    assert result.returncode != 0
    assert "::error::" in result.stdout


@needs_bash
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


@needs_bash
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


@needs_bash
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

    uploaded = tmp_path / upload["with"]["path"]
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
    summary = _summary(_run_results_step(tmp_path, []))

    assert "%" not in summary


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
    """The download names the upload's artifact, and the script gets the file inside it."""
    (upload,) = [s for s in _steps() if "upload-artifact" in s.get("uses", "")]
    steps = _jobs()["report"]["steps"]
    (download,) = [s for s in steps if "download-artifact" in s.get("uses", "")]
    (run,) = [s for s in steps if "mutation_issue.py" in s.get("run", "")]

    assert download["with"]["name"] == upload["with"]["name"]
    assert f"{download['with']['path']}/mutmut-results.txt" in run["run"]
    assert upload["with"]["path"].endswith("mutmut-results.txt")
    assert {"GH_TOKEN", "GH_REPO", "RUN_URL", "OWNER"} <= set(run["env"])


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


@needs_bash
def test_the_stub_mutmut_runs_under_the_cap(tmp_path: Path) -> None:
    """The limit reaches the process that runs mutmut."""
    stub = '#!/bin/bash\necho "STUB_ULIMIT=$(ulimit -v)"\n'
    result = _run_script(tmp_path, _mutmut_run_index(), stub)

    assert result.returncode == 0, result.stdout + result.stderr
    match = re.search(r"STUB_ULIMIT=(\w+)", result.stdout)
    assert match, result.stdout
    assert match.group(1).isdigit()
    assert 2 * 1024 * 1024 <= int(match.group(1)) <= 5 * 1024 * 1024


@needs_bash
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


@needs_bash
def test_the_sampler_starts_before_mutmut(tmp_path: Path) -> None:
    result = _run_script(tmp_path, _mutmut_run_index(), "#!/bin/bash\necho 'stub start'\n")

    assert result.stdout.index("memory sampler pid") < result.stdout.index("stub start")


@needs_bash
@pytest.mark.parametrize("status", [0, 1])
def test_the_sampler_is_gone_when_the_step_ends(tmp_path: Path, status: int) -> None:
    """The step must neither hang on the sampler nor leave it running."""
    result = _run_step(tmp_path, mutmut_status=status)

    assert result.returncode == (1 if status else 0), result.stdout + result.stderr
    assert not _pid_alive(_sampler_pid(result))


def test_the_step_kills_no_process_by_name() -> None:
    """Another job's or the owner's process could share a name; kill by PID only."""
    script = "\n".join(_code_lines(_mutmut_script()))

    assert "pkill" not in script
    assert "killall" not in script
    assert "pgrep" not in script
