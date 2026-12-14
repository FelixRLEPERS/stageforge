"""Latency-budget policy and Story-Link asset caching in the pipeline.

Hermetic by construction: the chain is assembled from fakes and the real
synthetic layers, so no camera, model or renderer is touched.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import numpy as np

from stageforge.capture.base import CaptureSource
from stageforge.compositing.simple2d import Simple2DCompositor
from stageforge.core.types import ARAsset, Frame
from stageforge.orchestrator import pipeline as pipeline_module
from stageforge.orchestrator.builder import Chain
from stageforge.orchestrator.pipeline import StageForgePipeline
from stageforge.output.null_sink import NullOutputSink
from stageforge.reconstruction.synthetic import SyntheticDepthProvider
from stageforge.segmentation.depth_alpha import DepthAlphaSegmenter


class ScriptedSource(CaptureSource):
    """Replays scripted frames; repeats the last one once exhausted."""

    def __init__(self, frames: list[Frame]) -> None:
        self._frames = list(frames)
        self._index = 0

    def open(self) -> None:
        """Nothing to acquire."""

    def read(self) -> Frame:
        frame = self._frames[min(self._index, len(self._frames) - 1)]
        self._index += 1
        return frame

    def frames(self) -> Iterator[Frame]:
        while True:
            yield self.read()

    def close(self) -> None:
        """Nothing to release."""


class CountingStoryLink:
    """Counts ``assets_for_topic`` calls — the cache must collapse them."""

    def __init__(self) -> None:
        self.calls = 0

    def assets_for_topic(self, topic: str) -> tuple[ARAsset, ...]:
        self.calls += 1
        return ()


def _frame(age_s: float, sequence: int) -> Frame:
    """A frame whose capture timestamp is ``age_s`` seconds in the past."""
    return Frame(
        timestamp_us=int((time.monotonic() - age_s) * 1_000_000),
        camera_id="cam",
        width=2,
        height=2,
        data=np.zeros((2, 2, 3), dtype=np.uint8),
        sequence=sequence,
    )


def _patch_chain(monkeypatch, source: CaptureSource, storylink: CountingStoryLink) -> None:
    """Replace ``build_chain`` so ``run()`` uses the scripted chain."""

    def _build(config, dry_run: bool = False) -> Chain:
        return Chain(
            mode="synthetic",
            capture=source,
            depth=SyntheticDepthProvider(),
            segmenter=DepthAlphaSegmenter(),
            compositor=Simple2DCompositor(),
            sink=NullOutputSink(),
            storylink=storylink,  # type: ignore[arg-type]
            topic="topic",
        )

    monkeypatch.setattr(pipeline_module, "build_chain", _build)


def test_late_frames_are_dropped_and_counted(monkeypatch) -> None:
    source = ScriptedSource([_frame(1.0, 1), _frame(0.0, 2), _frame(1.0, 3), _frame(0.0, 4)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    stats = StageForgePipeline({"camera": {"fps": 30}}).run(max_frames=2)
    assert stats.total_frames == 2
    assert stats.dropped == 2


def test_budget_disabled_processes_everything(monkeypatch) -> None:
    source = ScriptedSource([_frame(1.0, 1), _frame(1.0, 2)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    config: dict[str, Any] = {"pipeline": {"latency_budget_frames": 0}}
    stats = StageForgePipeline(config).run(max_frames=2)
    assert stats.total_frames == 2
    assert stats.dropped == 0


def test_budget_scales_with_camera_fps(monkeypatch) -> None:
    """One frame at 10 fps = 100 ms: a 150 ms-old frame is late, 50 ms is not."""
    source = ScriptedSource([_frame(0.15, 1), _frame(0.05, 2)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    config: dict[str, Any] = {
        "pipeline": {"latency_budget_frames": 1},
        "camera": {"fps": 10},
    }
    stats = StageForgePipeline(config).run(max_frames=1)
    assert stats.total_frames == 1
    assert stats.dropped == 1


def test_assets_are_resolved_once_per_run_and_reset_between_runs(monkeypatch) -> None:
    source = ScriptedSource([_frame(0.0, 1), _frame(0.0, 2)])
    storylink = CountingStoryLink()
    _patch_chain(monkeypatch, source, storylink)
    pipeline = StageForgePipeline()
    pipeline.run(max_frames=2)
    assert storylink.calls == 1  # cached across the frames of one run
    pipeline.run(max_frames=1)
    assert storylink.calls == 2  # a new run resolves again (fresh chain)
