"""The StageForge pipeline: five layers, one clock, one output.

The pipeline is the only component allowed to know about every layer.
Its job is to start them in order (capture → reconstruction/tracking →
segmentation → compositing → output), to pair ``Frame`` with
``CameraPose``, ``DepthMap`` and ``AlphaMask`` on a common timestamp, to
enforce the latency budget by dropping late work, and to stop them in
reverse order on shutdown. Errors that would leave the output carrying
stale data are surfaced as ``PipelineError`` so the show caller can
switch to the spare chain.

The budget is ``pipeline.latency_budget_frames`` frames of
``camera.fps`` (default 4 frames at 30 fps ≈ 133 ms): a frame whose age
at processing time exceeds it is skipped and counted in
``RunStats.dropped`` instead of being composited onto air. Set the key
to ``0`` (or negative) to disable the check.

Two orchestrators live here: :class:`Pipeline` is the original scaffold
contract (still exercised by ``tests/test_pipeline.py``), and
:class:`StageForgePipeline` is the MVP that actually runs the chain built
by :mod:`stageforge.orchestrator.builder`.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic, perf_counter
from typing import Any

from stageforge.compositing.base import RendererUnavailableError
from stageforge.core.log import logger
from stageforge.core.types import ARAsset, CameraPose, Frame
from stageforge.orchestrator.builder import MODES, Chain, build_chain
from stageforge.orchestrator.cameras import mapping
from stageforge.output.base import SinkWriteError

_LOG_EVERY = 30
DEFAULT_LATENCY_BUDGET_FRAMES = 4

__all__ = ["Pipeline", "PipelineError", "RunStats", "StageForgePipeline"]


class PipelineError(RuntimeError):
    """Raised when a layer fails in a way that cannot be recovered."""


class Pipeline:
    """Owns the lifecycle of the five StageForge layers.

    Usage::

        pipeline = Pipeline(config)
        pipeline.run()   # blocks until stopped; scaffold raises
    """

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        """Store the validated configuration for the layers to read."""
        self.config = config or {}

    @property
    def layers(self) -> tuple[str, ...]:
        """Layer names in the order they must be started."""
        return (
            "capture",
            "reconstruction",
            "tracking",
            "segmentation",
            "compositing",
            "output",
        )

    def run(self) -> None:
        """Start every layer; scaffold raises until the MVP wires them."""
        raise NotImplementedError("StageForge scaffold — replace in MVP phase")

    def stop(self) -> None:
        """Stop every layer in reverse order; scaffold raises."""
        raise NotImplementedError("StageForge scaffold — replace in MVP phase")


@dataclass(frozen=True, slots=True)
class RunStats:
    """Summary of one :meth:`StageForgePipeline.run` call."""

    mode: str
    total_frames: int
    avg_latency_ms: float
    fps: float
    desyncs: int
    dropped: int = 0
    slot_overwrites: int = 0
    onnx_cpu_fallback: bool = False


class StageForgePipeline:
    """Runs the wired chain: capture → depth → key → composite → output.

    Usage::

        stats = StageForgePipeline(config).run(max_frames=300)
    """

    def __init__(self, config: dict[str, Any] | None = None, dry_run: bool = False) -> None:
        """Keep the config; the chain itself is built inside :meth:`run`."""
        self._config: dict[str, Any] = config or {}
        self._dry_run = dry_run
        self._chain: Chain | None = None
        self._running = False
        # Story-Link assets are resolved once per topic per run: the rule
        # table changes at cue boundaries, never frame by frame.
        self._assets: dict[str, tuple[ARAsset, ...]] = {}

    @property
    def layers(self) -> tuple[str, ...]:
        """Layer names in start order (no separate tracker in the MVP)."""
        return ("capture", "reconstruction", "segmentation", "compositing", "output")

    @property
    def running(self) -> bool:
        """True while the frame loop is active."""
        return self._running

    @property
    def mode(self) -> str:
        """Effective mode after applying ``--dry-run``."""
        return "synthetic" if self._dry_run else str(self._config.get("mode", "monocular"))

    def run(self, max_frames: int | None = None) -> RunStats:
        """Build, start and stop the chain; returns a run summary.

        ``max_frames=None`` blocks until :meth:`stop` is called from
        another thread or a layer raises.
        """
        if self.mode not in MODES:
            raise PipelineError(f"unknown mode {self.mode!r}, expected one of {MODES}")

        chain = build_chain(self._config, dry_run=self._dry_run)
        self._chain = chain
        logger.info(f"mode={chain.mode} topic={chain.topic!r} max_frames={max_frames}")

        chain.prepare()
        chain.open()
        self._running = True
        self._assets.clear()
        budget_s = self._latency_budget_s()

        processed = 0
        dropped = 0
        latencies: list[float] = []
        started = perf_counter()
        try:
            while self._running and (max_frames is None or processed < max_frames):
                before = perf_counter()
                frames = chain.pull()
                if max_frames is not None:
                    # Never process more than requested, even when a round
                    # carries one frame per camera.
                    frames = frames[: max_frames - processed]
                for frame in frames:
                    if budget_s is not None and self._is_late(frame, budget_s):
                        # Stale work must never reach air: skip it and count
                        # it so the run report tells the director what happened.
                        dropped += 1
                        continue
                    self._process(chain, chain.calibrate(frame))
                    processed += 1
                latencies.append((perf_counter() - before) * 1000.0 / max(1, len(frames)))
                if processed % _LOG_EVERY == 0:
                    logger.info(_progress(latencies, processed, started, chain.desyncs, dropped))
        finally:
            self._running = False
            chain.close()

        elapsed = max(1e-9, perf_counter() - started)
        stats = RunStats(
            mode=chain.mode,
            total_frames=processed,
            avg_latency_ms=_mean(latencies),
            fps=processed / elapsed,
            desyncs=chain.desyncs,
            dropped=dropped,
            # Capture-side loss (latest-wins slots), a different cause from
            # the latency-budget drops above — the M3 gate judges both.
            slot_overwrites=int(getattr(chain.capture, "slot_overwrites", 0)),
            # Machine-detectable Tier C of the ONNX smoke gate: the depth
            # layer landed on the CPU execution provider (~26x slower).
            onnx_cpu_fallback=bool(getattr(chain.depth, "cpu_fallback", False)),
        )
        logger.info(
            f"run complete: mode={stats.mode} total_frames={stats.total_frames} "
            f"avg_latency_ms={stats.avg_latency_ms:.1f} fps={stats.fps:.1f} "
            f"desyncs={stats.desyncs} dropped={stats.dropped}"
        )
        return stats

    def stop(self) -> None:
        """Ask the frame loop to exit after the current batch."""
        self._running = False

    def _latency_budget_s(self) -> float | None:
        """Budget in seconds; None = off.

        ``pipeline.latency_budget_ms`` (milliseconds) is the primary key —
        fps-independent, so changing ``camera.fps`` never silently changes
        the budget. ``pipeline.latency_budget_frames`` (the older key) is
        converted through ``camera.fps`` and only consulted when the ms key
        is absent. ``0`` (or negative) disables the check; neither key
        present means the documented default of
        :data:`DEFAULT_LATENCY_BUDGET_FRAMES`.
        """
        pipeline_cfg = mapping(self._config, "pipeline")
        budget_ms = pipeline_cfg.get("latency_budget_ms")
        if budget_ms is not None:
            ms = float(budget_ms)
            return None if ms <= 0 else ms / 1000.0
        budget_frames = int(
            pipeline_cfg.get("latency_budget_frames", DEFAULT_LATENCY_BUDGET_FRAMES)
        )
        if budget_frames <= 0:
            return None
        fps = float(mapping(self._config, "camera").get("fps", 30)) or 30.0
        return budget_frames / fps

    @staticmethod
    def _is_late(frame: Frame, budget_s: float) -> bool:
        """True when the frame is older than the budget at processing time.

        Timestamps come from ``time.monotonic`` in the capture sources, so
        the same clock is used here; a future-dated frame (clock skew) is
        never late.
        """
        return (monotonic() - frame.timestamp_us / 1_000_000) > budget_s

    def _assets_for(self, chain: Chain, topic: str) -> tuple[ARAsset, ...]:
        """Story-Link assets for ``topic``, resolved once per run."""
        cached = self._assets.get(topic)
        if cached is None:
            cached = chain.storylink.assets_for_topic(topic)
            self._assets[topic] = cached
        return cached

    def _process(self, chain: Chain, frame: Frame) -> None:
        """Run one frame through L2 → L5 and surface unrecoverable errors."""
        try:
            depth = chain.depth.depth_for(frame)
            mask = chain.segmenter.segment(frame, depth)
            pose = CameraPose.identity(frame.camera_id, frame.timestamp_us)
            assets = self._assets_for(chain, chain.topic)
            fill = chain.compositor.render(frame, mask, pose, assets)
            chain.sink.send(fill, mask)
        except (RendererUnavailableError, SinkWriteError) as exc:
            raise PipelineError(f"layer failed on frame {frame.sequence}: {exc}") from exc


def _mean(values: list[float]) -> float:
    """Arithmetic mean, 0.0 for an empty list."""
    return sum(values) / len(values) if values else 0.0


def _progress(
    latencies: list[float],
    processed: int,
    started: float,
    desyncs: int,
    dropped: int,
) -> str:
    """One-line heartbeat matching the run report format."""
    elapsed = max(1e-9, perf_counter() - started)
    return (
        f"avg_latency_ms={_mean(latencies):.1f}, fps={processed / elapsed:.1f}, "
        f"desyncs={desyncs}, dropped={dropped}"
    )
