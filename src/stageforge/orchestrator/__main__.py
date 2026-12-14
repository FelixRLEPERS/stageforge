"""``python -m stageforge.orchestrator`` entry point.

With ``--config`` (or ``--dry-run``) the real MVP chain runs; without any
arguments the original scaffold is reported, which keeps bare invocations
of the module informative instead of silently opening cameras.

Environment (documented in ``docs/09-configuration.md``):

- ``STAGEFORGE_CONFIG`` — config path used when ``--config`` is absent.
- ``STAGEFORGE_LOG_LEVEL`` — ``trace|debug|info|warn|error``; an unknown
  value is ignored with a warning, never fatal.
- ``STAGEFORGE_FAKE_INPUT=1`` — same effect as ``--dry-run`` (forces
  ``mode=synthetic``), so CI/compose files need no CLI changes.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import yaml

from stageforge.core.log import logger
from stageforge.orchestrator.pipeline import PipelineError, RunStats, StageForgePipeline

_MESSAGE = "StageForge scaffold — replace in MVP phase"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
# loguru level names (WARN is an alias of WARNING); anything else is a typo.
_LOG_LEVELS = frozenset(
    {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "WARN", "ERROR", "CRITICAL"}
)


def _env_flag(name: str) -> bool:
    """Truthy check for a ``STAGEFORGE_*`` switch (1/true/yes/on)."""
    return os.environ.get(name, "").strip().lower() in _TRUE_VALUES


def _apply_log_level() -> None:
    """Apply ``STAGEFORGE_LOG_LEVEL`` to whichever logger backend is present.

    The level is validated before any sink is touched — the loguru logger
    is process-global, and a ``remove()`` followed by a failed ``add()``
    would leave every later call sink-less.
    """
    level = os.environ.get("STAGEFORGE_LOG_LEVEL", "").strip().upper()
    if not level:
        return
    if level not in _LOG_LEVELS:
        logger.warning(
            f"unknown STAGEFORGE_LOG_LEVEL={level!r}; expected one of "
            f"{sorted(_LOG_LEVELS)} — keeping the current level"
        )
        return
    if hasattr(logger, "remove"):  # loguru: swap the default sink's level
        logger.remove()
        logger.add(sys.stderr, level=level)
    else:  # stdlib fallback from core/log.py
        logger.setLevel(level)


def _load_config(path: str | None) -> dict[str, Any]:
    """Read a YAML config file, or return an empty mapping."""
    if not path:
        return {}
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"config root must be a mapping: {path}")
    return data


def _configure_streams() -> None:
    """Make stdout/stderr tolerant of non-ASCII messages on any console."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _report(stats: RunStats) -> None:
    """Print the human-readable end-of-run summary."""
    overwrites = f" slot_overwrites={stats.slot_overwrites}" if stats.slot_overwrites else ""
    cpu_fallback = " onnx_cpu_fallback=1" if stats.onnx_cpu_fallback else ""
    # M3's mandatory yield field: processed / offered. The denominator is
    # the accounting identity offered = processed + dropped + overwrites
    # (the ≤1 per-camera pending frame at close is not in RunStats and is
    # negligible at gate scale). yield < 100 % means frames never reached
    # air — budget expiry or capture-side loss, told apart by the two
    # counters next to it.
    offered = stats.total_frames + stats.dropped + stats.slot_overwrites
    yield_field = f" yield_pct={100.0 * stats.total_frames / offered:.1f}" if offered else ""
    print(
        f"mode={stats.mode} total_frames={stats.total_frames} "
        f"avg_latency_ms={stats.avg_latency_ms:.1f} fps={stats.fps:.1f} "
        f"desyncs={stats.desyncs} dropped={stats.dropped}{overwrites}"
        f"{yield_field}{cpu_fallback}"
    )


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and start the pipeline. Returns a process exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m stageforge.orchestrator",
        description="Run the StageForge capture → depth → key → composite → output chain.",
    )
    parser.add_argument("--config", help="path to a YAML config (e.g. configs/dev.yaml)")
    parser.add_argument("--frames", type=int, default=None, help="stop after N frames")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="force mode=synthetic: no camera, no torch, safe everywhere",
    )
    parser.add_argument(
        "--record-raw",
        action="store_true",
        help="save every Nth raw camera frame to debug.raw_dir (offline debugging)",
    )
    args = parser.parse_args(argv)

    _configure_streams()
    _apply_log_level()
    config_path = args.config or os.environ.get("STAGEFORGE_CONFIG") or None
    dry_run = args.dry_run or _env_flag("STAGEFORGE_FAKE_INPUT")
    try:
        config = _load_config(config_path)
    except OSError as exc:
        logger.error(f"cannot read config {config_path}: {exc}")
        return 1
    if dry_run and not config:
        config = {"mode": "synthetic", "output": {"mode": "null"}}
    if dry_run:
        config["mode"] = "synthetic"

    if not config:
        print(_MESSAGE, file=sys.stderr)
        return 1

    if args.record_raw:
        debug = config.get("debug")
        debug = dict(debug) if isinstance(debug, dict) else {}
        config["debug"] = {**debug, "record_raw": True}

    pipeline = StageForgePipeline(config, dry_run=dry_run)
    try:
        stats = pipeline.run(max_frames=args.frames)
    except (PipelineError, RuntimeError, ValueError, NotImplementedError) as exc:
        logger.error(f"{exc}")
        return 1

    _report(stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
