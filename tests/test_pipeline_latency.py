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


def _patch_chain(
    monkeypatch, source: CaptureSource, storylink: CountingStoryLink, depth: Any = None
) -> None:
    """Replace ``build_chain`` so ``run()`` uses the scripted chain."""

    def _build(config, dry_run: bool = False) -> Chain:
        return Chain(
            mode="synthetic",
            capture=source,
            depth=depth if depth is not None else SyntheticDepthProvider(),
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
    assert stats.slot_overwrites == 0  # direct mode: no slots, no capture-side loss
    assert stats.onnx_cpu_fallback is False  # synthetic depth never degrades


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


def test_no_budget_keys_uses_default_four_frames(monkeypatch) -> None:
    """Neither key configured: the default budget applies (4 frames / fps).

    Pins the third case of the key-precedence contract — the comment in
    ``configs/dev.yaml`` ("ms primary, frames fallback") would otherwise
    be convention only: 4 frames @ 30 fps = 133.3 ms. Ages are injected
    synthetically through the frame timestamp (no sleeps); the 50 ms
    frame pins the default from below (a 1-frame budget at 30 fps would
    drop it) and the 300 ms frame from above, so the assertion cannot
    pass under a different default.

    The LAST frame must be fresh: ``ScriptedSource`` repeats its last
    frame forever, so a trailing late frame would spin
    ``while processed < max_frames`` until memory runs out — on a real
    rig fresh frames always arrive, the synthetic source has to end on
    one. (Test 1 works for the same reason: its sequence ends fresh.)
    """
    source = ScriptedSource([_frame(0.30, 1), _frame(0.05, 2)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    stats = StageForgePipeline({"camera": {"fps": 30}}).run(max_frames=2)
    assert stats.total_frames == 2  # 50 ms fresh, 300 ms dropped, repeat is fresh
    assert stats.dropped == 1


def test_budget_ms_is_fps_independent_and_wins(monkeypatch) -> None:
    """``latency_budget_ms`` overrides frames and ignores ``camera.fps``.

    Both frames are older than the *frames* key would allow (1 frame @
    60 fps = 16.7 ms) but younger than the 250 ms budget — under the ms
    key both must be processed. That silent semantics change at 60 fps is
    exactly what the ms key exists to prevent.
    """
    source = ScriptedSource([_frame(0.10, 1), _frame(0.20, 2)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    config: dict[str, Any] = {
        "pipeline": {"latency_budget_ms": 250, "latency_budget_frames": 1},
        "camera": {"fps": 60},
    }
    stats = StageForgePipeline(config).run(max_frames=2)
    assert stats.total_frames == 2
    assert stats.dropped == 0


def test_budget_ms_zero_disables(monkeypatch) -> None:
    source = ScriptedSource([_frame(1.0, 1), _frame(1.0, 2)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    config: dict[str, Any] = {"pipeline": {"latency_budget_ms": 0}}
    stats = StageForgePipeline(config).run(max_frames=2)
    assert stats.total_frames == 2
    assert stats.dropped == 0


def test_frames_key_with_zero_fps_falls_back_to_30(monkeypatch) -> None:
    """The frames key needs an fps; 0/absent is defined behaviour, not ZeroDivision.

    Documented contract: the fps source is always ``camera.fps`` from the
    config (never the synthetic source's pace), defaulting to 30 when
    absent or invalid; the conversion is a continuous division — no
    rounding step exists. 1 frame @ 30 fps = 33.3 ms: the 50 ms-old
    frame is late, the 0 ms one is fresh (interleaved so the run can
    terminate — a repeating source with an all-late budget would spin
    forever, see test_no_budget_keys_uses_default_four_frames).
    """
    source = ScriptedSource([_frame(0.05, 1), _frame(0.0, 2)])
    _patch_chain(monkeypatch, source, CountingStoryLink())
    config: dict[str, Any] = {
        "pipeline": {"latency_budget_frames": 1},
        "camera": {"fps": 0},
    }
    stats = StageForgePipeline(config).run(max_frames=1)
    assert stats.total_frames == 1  # 50 ms late at the 33.3 ms fallback budget
    assert stats.dropped == 1


def test_onnx_cpu_fallback_flag_reaches_runstats(monkeypatch) -> None:
    """The depth layer's cpu_fallback attribute lands in RunStats.

    Tier C of the ONNX smoke gate (docs/canon-test-checklist.md) must be
    detected by machine — a run whose depth landed on the CPU execution
    provider says so in its own summary.
    """

    class _DegradeDepth(SyntheticDepthProvider):
        """Stands in for a monocular provider that fell back to CPU EP."""

        cpu_fallback = True

    source = ScriptedSource([_frame(0.0, 1)])
    _patch_chain(monkeypatch, source, CountingStoryLink(), depth=_DegradeDepth())
    stats = StageForgePipeline().run(max_frames=1)
    assert stats.onnx_cpu_fallback is True


def test_runstats_composes_with_capture_counters(monkeypatch) -> None:
    """RunStats fields compose with the capture-side conservation identity.

    Slot level: ``offered == slot_overwrites + taken + pending``.
    RunStats level: ``processed + dropped + slot_overwrites <= offered``
    (equality up to the ≤1-frame truncation excess of ``max_frames``).
    Two cameras, threaded slots, fast producer: a mis-wired counter —
    e.g. ``slot_overwrites`` fed from ``taken`` — breaks the composition
    here instead of only on the rig.
    """
    from stageforge.capture.multi import MultiCameraSource

    class PacedFake(CaptureSource):
        """2x2 frames with advancing sequences; the test only needs counts."""

        def __init__(self, name: str) -> None:
            self.name = name
            self._seq = 0
            self.reads = 0

        def open(self) -> None:
            """Nothing to acquire."""

        def read(self) -> Frame:
            self.reads += 1
            self._seq += 1
            return Frame(
                timestamp_us=int(time.monotonic() * 1_000_000),
                camera_id=self.name,
                width=2,
                height=2,
                data=np.zeros((2, 2, 3), dtype=np.uint8),
                sequence=self._seq,
            )

        def frames(self) -> Iterator[Frame]:
            while True:
                yield self.read()

        def close(self) -> None:
            """Nothing to release."""

    sources = [PacedFake("a"), PacedFake("b")]
    multi = MultiCameraSource(sources, max_skew=2, threaded=True, fps=2000)

    def _build(config, dry_run: bool = False) -> Chain:
        return Chain(
            mode="synthetic",
            capture=multi,
            depth=SyntheticDepthProvider(),
            segmenter=DepthAlphaSegmenter(),
            compositor=Simple2DCompositor(),
            sink=NullOutputSink(),
            storylink=CountingStoryLink(),  # type: ignore[arg-type]
            topic="topic",
            multi=multi,
        )

    monkeypatch.setattr(pipeline_module, "build_chain", _build)
    stats = StageForgePipeline().run(max_frames=4)

    assert stats.total_frames == 4
    assert stats.dropped == 0  # no latency budget in this config
    assert stats.slot_overwrites == multi.slot_overwrites
    pending = multi.offered_captures - multi.slot_overwrites - multi.taken_frames
    assert 0 <= pending <= 1  # one frame per camera can sit in the slot
    assert multi.offered_captures == (multi.slot_overwrites + multi.taken_frames + pending), (
        "capture-side conservation broken"
    )
    # RunStats composition: every frame is accounted for by process /
    # budget-drop / capture-loss, up to the truncation excess (the last
    # round may pull one more frame than max_frames allows).
    assert stats.total_frames + stats.dropped + stats.slot_overwrites <= multi.offered_captures
    assert multi.taken_frames - stats.total_frames in (0, 1)


def test_assets_are_resolved_once_per_run_and_reset_between_runs(monkeypatch) -> None:
    source = ScriptedSource([_frame(0.0, 1), _frame(0.0, 2)])
    storylink = CountingStoryLink()
    _patch_chain(monkeypatch, source, storylink)
    pipeline = StageForgePipeline()
    pipeline.run(max_frames=2)
    assert storylink.calls == 1  # cached across the frames of one run
    pipeline.run(max_frames=1)
    assert storylink.calls == 2  # a new run resolves again (fresh chain)
