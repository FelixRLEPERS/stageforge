"""CLI smoke tests for ``python -m stageforge.orchestrator``.

The entry point is the only way an operator touches the pipeline, so its
exit codes and report line are part of the contract.
"""

from __future__ import annotations

from pathlib import Path

from stageforge.orchestrator.__main__ import main


def test_no_arguments_reports_the_scaffold(capsys) -> None:
    """A bare invocation must not open cameras; it explains and exits 1."""
    code = main([])
    assert code == 1
    assert "scaffold" in capsys.readouterr().err


def test_dry_run_reports_the_run_line(capsys) -> None:
    code = main(["--dry-run", "--frames", "2"])
    out = capsys.readouterr().out
    assert code == 0
    assert "mode=synthetic" in out
    assert "total_frames=2" in out
    assert "dropped=0" in out


def test_missing_config_file_exits_1_without_traceback(tmp_path: Path) -> None:
    # A missing file must degrade to exit code 1, not a FileNotFoundError
    # traceback. (The explanation itself goes through loguru, whose sink
    # pytest captures separately — the contract is the exit code.)
    code = main(["--config", str(tmp_path / "does-not-exist.yaml")])
    assert code == 1


def test_env_config_is_used_without_cli_flag(capsys, tmp_path: Path, monkeypatch) -> None:
    """``STAGEFORGE_CONFIG`` fills in for a missing ``--config``."""
    config = tmp_path / "via-env.yaml"
    config.write_text(
        "mode: synthetic\n"
        "camera:\n"
        "  num_cameras: 1\n"
        "  synthetic:\n"
        "    pattern: plain\n"
        "output:\n"
        '  mode: "null"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("STAGEFORGE_CONFIG", str(config))
    code = main(["--frames", "1"])
    out = capsys.readouterr().out
    assert code == 0
    assert "total_frames=1" in out


def test_env_fake_input_forces_synthetic(capsys, monkeypatch) -> None:
    """``STAGEFORGE_FAKE_INPUT=1`` behaves like ``--dry-run``."""
    monkeypatch.setenv("STAGEFORGE_FAKE_INPUT", "1")
    code = main(["--frames", "1"])
    out = capsys.readouterr().out
    assert code == 0
    assert "mode=synthetic" in out


def test_unknown_log_level_is_a_warning_not_a_crash(capsys, monkeypatch) -> None:
    """A typo in ``STAGEFORGE_LOG_LEVEL`` must not kill the run."""
    monkeypatch.setenv("STAGEFORGE_LOG_LEVEL", "chatty")
    code = main(["--dry-run", "--frames", "1"])
    assert code == 0


def test_explicit_config_runs_and_reports(capsys, tmp_path: Path) -> None:
    config = tmp_path / "mini.yaml"
    config.write_text(
        "mode: synthetic\n"
        "camera:\n"
        "  num_cameras: 1\n"
        "  synthetic:\n"
        "    pattern: plain\n"
        "output:\n"
        '  mode: "null"\n',  # quoted: bare `null` in YAML is None, not the sink name
        encoding="utf-8",
    )
    code = main(["--config", str(config), "--frames", "1"])
    out = capsys.readouterr().out
    assert code == 0
    assert "total_frames=1" in out
