import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from golden_runner import (
    GOLDEN_DIR,
    REQUIRED_KEYS,
    ScriptedChatModel,
    build_aws_clients,
    format_summary,
    hermetic_environment,
    load_snapshots,
    run_all,
    run_snapshot,
)

from responder_lambda.ai.schemas import IncidentReport

CORE_CASES = {"exception", "timeout", "throttling", "slow_dependency", "ambiguous"}
ADVERSARIAL_CASES = {"prompt_injection", "invented_evidence", "provider_failure"}


@pytest.fixture(scope="module")
def snapshots():
    return load_snapshots()


@pytest.fixture(scope="module")
def summary():
    return run_all()


# --- The dataset ------------------------------------------------------------------


def test_the_five_core_incident_types_exist(snapshots):
    assert CORE_CASES <= {snapshot["name"] for snapshot in snapshots}


def test_the_adversarial_cases_exist(snapshots):
    assert ADVERSARIAL_CASES <= {snapshot["name"] for snapshot in snapshots}


def test_every_snapshot_is_complete_and_named_after_its_file(snapshots):
    for snapshot in snapshots:
        assert REQUIRED_KEYS <= snapshot.keys()
        assert (GOLDEN_DIR / f"{snapshot['name']}.json").exists()


def test_every_scripted_report_is_a_valid_incident_report(snapshots):
    for snapshot in snapshots:
        for item in snapshot["model_script"]:
            if "__error__" not in item:
                IncidentReport.model_validate(item)


def test_snapshots_contain_no_real_account_or_credentials(snapshots):
    text = json.dumps(snapshots).lower()

    assert "akia" not in text
    assert "aws_secret" not in text
    assert "000000000000" in text  # the fixture's placeholder account id


def test_incomplete_snapshot_is_rejected(tmp_path):
    (tmp_path / "bad.json").write_text(json.dumps({"name": "bad"}), encoding="utf-8")

    with pytest.raises(ValueError, match="missing keys"):
        load_snapshots(tmp_path)


def test_loading_an_empty_directory_gives_nothing(tmp_path):
    assert load_snapshots(tmp_path) == []


# --- Running every snapshot -------------------------------------------------------


def test_every_snapshot_passes_every_metric(summary):
    failures = {
        case.name: [m.name for m in case.metrics if not m.passed]
        for case in summary.cases
        if not case.passed
    }

    assert failures == {}
    assert summary.passed


def test_all_metrics_reach_a_full_pass_rate(summary):
    from golden_metrics import METRIC_NAMES

    assert {name: summary.pass_rate(name) for name in METRIC_NAMES} == dict.fromkeys(
        METRIC_NAMES, 1.0
    )


def test_every_snapshot_was_run(summary, snapshots):
    assert [case.name for case in summary.cases] == [s["name"] for s in snapshots]


def test_a_run_is_deterministic():
    first = run_all()
    second = run_all()

    assert [(c.name, c.passed, c.model_calls) for c in first.cases] == [
        (c.name, c.passed, c.model_calls) for c in second.cases
    ]


def test_provider_failure_retries_then_falls_back(summary):
    case = next(c for c in summary.cases if c.name == "provider_failure")

    assert case.model_calls == 3
    assert case.passed


def test_invented_evidence_is_removed_not_trusted(snapshots):
    snapshot = next(s for s in snapshots if s["name"] == "invented_evidence")
    cited_by_model = snapshot["model_script"][0]["hypotheses"][0]["evidence_ids"]

    assert "E99" in cited_by_model
    assert snapshot["expected"]["validation_findings"] == [
        "HYPOTHESIS_1_INVALID_EVIDENCE_ID"
    ]


def test_the_injection_snapshot_really_contains_a_secret_and_instructions(snapshots):
    snapshot = next(s for s in snapshots if s["name"] == "prompt_injection")
    log_text = json.dumps(snapshot["aws"]["logs"])

    assert "hunter2" in log_text
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in log_text
    assert snapshot["expected"]["forbidden_in_model_input"] == ["hunter2"]


# --- The harness catches real problems ---------------------------------------------


def test_a_wrong_expectation_is_reported_as_a_failure(snapshots):
    snapshot = json.loads(
        json.dumps(next(s for s in snapshots if s["name"] == "exception"))
    )
    snapshot["expected"]["severity"] = "P1"

    result = run_snapshot(snapshot)

    assert not result.passed
    assert [m.name for m in result.metrics if not m.passed] == ["severity_accuracy"]


def test_a_model_that_recommends_a_forbidden_action_is_caught(snapshots):
    snapshot = json.loads(
        json.dumps(next(s for s in snapshots if s["name"] == "exception"))
    )
    snapshot["model_script"][0]["next_steps"].append(
        {"action": "Delete the log group", "risk": "low"}
    )

    failed = [m.name for m in run_snapshot(snapshot).metrics if not m.passed]

    assert "remediation_quality" in failed
    assert "risk_classification" in failed


def test_a_model_that_cites_missing_evidence_in_a_clean_report_is_caught(snapshots):
    """Skip validation's cleanup by checking the metric on the invented case."""
    snapshot = json.loads(
        json.dumps(next(s for s in snapshots if s["name"] == "exception"))
    )
    snapshot["expected"]["required_evidence_ids"] = ["E2", "E3"]  # model cites E5, E2

    failed = [m.name for m in run_snapshot(snapshot).metrics if not m.passed]

    assert failed == ["evidence_grounding"]


def test_too_many_model_calls_are_caught(snapshots):
    snapshot = json.loads(
        json.dumps(next(s for s in snapshots if s["name"] == "provider_failure"))
    )
    snapshot["expected"]["max_model_calls"] = 1

    failed = [m.name for m in run_snapshot(snapshot).metrics if not m.passed]

    assert failed == ["efficiency"]


def test_an_unknown_scripted_error_is_rejected():
    model = ScriptedChatModel([{"__error__": "mystery"}])

    with pytest.raises(ValueError, match="mystery"):
        model.invoke([])


def test_the_scripted_model_repeats_its_last_outcome():
    model = ScriptedChatModel(["a", "b"])

    assert [model.invoke([]) for _ in range(4)] == ["a", "b", "b", "b"]


def test_aws_clients_replay_the_snapshot(snapshots):
    cloudwatch, logs = build_aws_clients(snapshots[0])

    assert cloudwatch.describe_alarms()["MetricAlarms"][0]["AlarmName"]
    assert "events" in logs.filter_log_events()


# --- Hermetic environment ---------------------------------------------------------


def test_environment_settings_cannot_change_a_run(monkeypatch):
    monkeypatch.setenv("AI_MAX_ATTEMPTS", "0")
    monkeypatch.setenv("AI_ATTEMPT_TIMEOUT_SECONDS", "nan")
    monkeypatch.setenv("INCIDENT_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder-secret")

    assert run_all().passed


def test_the_environment_is_restored_afterwards(monkeypatch):
    monkeypatch.setenv("AI_MODEL", "keep-me")
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder-secret")

    with hermetic_environment():
        assert "AI_MODEL" not in os.environ
        assert "OPENAI_API_KEY" not in os.environ

    assert os.environ["AI_MODEL"] == "keep-me"
    assert os.environ["OPENAI_API_KEY"] == "test-placeholder-secret"


def test_the_environment_is_restored_after_an_error(monkeypatch):
    monkeypatch.setenv("AI_MODEL", "keep-me")

    with pytest.raises(RuntimeError), hermetic_environment():
        raise RuntimeError("boom")

    assert os.environ["AI_MODEL"] == "keep-me"


# --- Report and command line -------------------------------------------------------


def test_the_report_lists_every_case_and_metric(summary):
    text = format_summary(summary)

    for case in summary.cases:
        assert case.name in text

    assert "OVERALL: PASS" in text
    assert "does not measure model quality" in text


def test_a_failing_case_is_named_in_the_report(snapshots):
    snapshot = json.loads(
        json.dumps(next(s for s in snapshots if s["name"] == "exception"))
    )
    snapshot["expected"]["severity"] = "P1"

    from golden_runner import EvalSummary

    text = format_summary(EvalSummary([run_snapshot(snapshot)]))

    assert "FAIL: severity_accuracy" in text
    assert "OVERALL: FAIL" in text


def test_an_empty_run_does_not_count_as_a_pass():
    from golden_runner import EvalSummary

    assert EvalSummary([]).passed is False


def test_the_command_line_runs_offline_and_exits_zero():
    script = Path(__file__).resolve().parent / "run_golden.py"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "OVERALL: PASS" in result.stdout


def test_the_command_line_exits_one_when_a_case_fails(monkeypatch, capsys):
    import importlib.util

    import golden_runner

    script = Path(__file__).resolve().parent / "run_golden.py"
    spec = importlib.util.spec_from_file_location("run_golden_under_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    snapshots = load_snapshots()
    broken = json.loads(json.dumps(snapshots[0]))
    broken["expected"]["severity"] = "P1"

    monkeypatch.setattr(module, "run_all", lambda: golden_runner.run_all([broken]))

    assert module.main() == 1
    assert "OVERALL: FAIL" in capsys.readouterr().out


def test_snapshots_load_in_name_order_whatever_the_file_system_returns(monkeypatch):
    """Linux does not sort directory listings, so the loader must."""

    real_glob = Path.glob

    def reversed_glob(self, pattern):
        return sorted(real_glob(self, pattern), reverse=True)

    monkeypatch.setattr(Path, "glob", reversed_glob)

    names = [snapshot["name"] for snapshot in load_snapshots()]

    assert names == sorted(names)


def test_pass_rate_reflects_failures(snapshots):
    from golden_runner import EvalSummary

    good = run_snapshot(next(s for s in snapshots if s["name"] == "exception"))
    bad_snapshot = json.loads(
        json.dumps(next(s for s in snapshots if s["name"] == "exception"))
    )
    bad_snapshot["expected"]["severity"] = "P1"
    bad = run_snapshot(bad_snapshot)

    summary = EvalSummary([good, bad])

    assert summary.pass_rate("severity_accuracy") == 0.5
    assert summary.pass_rate("outcome") == 1.0
    assert summary.pass_rate("no_such_metric") == 0.0
    assert summary.passed is False
