"""MultiCameraSource: desync counting, rollback, bounds and threaded mode.

The threaded path is covered with programmable fake sources so the tests
stay hermetic: no camera, no sleeps beyond the readers' own pacing.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import numpy as np
import pytest

from stageforge.capture.base import CaptureSource, SourceUnavailableError
from stageforge.capture.multi import MultiCameraSource
from stageforge.core.types import Frame


class FakeSource(CaptureSource):
    """A source whose behaviour the test scripts: offsets, failures, opens."""

    def __init__(
        self,
        name: str = "fake",
        seq_offset: int = 0,
        fail_on_open: bool = False,
        fail_after: int | None = None,
    ) -> None:
        self.name = name
        self.seq_offset = seq_offset
        self.fail_on_open = fail_on_open
        self.fail_after = fail_after
        self.opens = 0
        self.closes = 0
        self.reads = 0
        self._seq = seq_offset

    def open(self) -> None:
        self.opens += 1
        if self.fail_on_open:
            raise SourceUnavailableError(f"{self.name}: cannot open")

    def read(self) -> Frame:
        self.reads += 1
        if self.fail_after is not None and self.reads > self.fail_after:
            raise SourceUnavailableError(f"{self.name}: device stopped delivering frames")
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
        self.closes += 1


def _multi(*sources: CaptureSource, **kwargs: object) -> MultiCameraSource:
    return MultiCameraSource(list(sources), **kwargs)  # type: ignore[arg-type]


def test_open_rolls_back_already_opened_sources() -> None:
    first, second = FakeSource("a"), FakeSource("b", fail_on_open=True)
    multi = _multi(first, second)
    with pytest.raises(SourceUnavailableError, match="cannot open"):
        multi.open()
    assert first.closes == 1
    assert second.opens == 1


def test_desync_counted_when_frame_ids_drift() -> None:
    multi = _multi(FakeSource("a"), FakeSource("b", seq_offset=5), max_skew=2)
    multi.open()
    multi.read_round()
    assert multi.desyncs == 1
    multi.close()


def test_in_sync_rounds_never_counted() -> None:
    multi = _multi(FakeSource("a"), FakeSource("b"), max_skew=2)
    multi.open()
    multi.read_round()
    multi.read_round()
    assert multi.desyncs == 0
    assert multi.rounds == 2
    multi.close()


def test_frames_iterator_respects_max_frames() -> None:
    multi = _multi(FakeSource("a"), FakeSource("b"), max_frames=4)
    multi.open()
    produced = list(multi.frames())
    assert len(produced) == 4
    multi.close()


def test_close_is_idempotent_and_closes_every_source() -> None:
    sources = [FakeSource("a"), FakeSource("b")]
    multi = _multi(*sources)
    multi.open()
    multi.close()
    multi.close()
    assert [source.closes for source in sources] == [1, 1]


def test_threaded_rounds_return_fresh_frames_per_camera() -> None:
    multi = _multi(FakeSource("a"), FakeSource("b"), threaded=True, fps=2000)
    multi.open()
    try:
        first = multi.read_round()
        second = multi.read_round()
        assert [frame.camera_id for frame in first] == ["a", "b"]
        # latest-wins: every round must advance both sequences, never repeat
        assert second[0].sequence > first[0].sequence
        assert second[1].sequence > first[1].sequence
        assert multi.desyncs == 0
    finally:
        multi.close()


def test_threaded_reader_failure_surfaces_on_next_take() -> None:
    # The first read succeeds, the second raises: the slot must turn that
    # into a SourceUnavailableError instead of hanging the pipeline.
    dying = FakeSource("dying", fail_after=1)
    multi = _multi(dying, FakeSource("ok"), threaded=True, fps=2000)
    multi.open()
    try:
        multi.read_round()  # consumes the first (good) frame of both cameras
        with pytest.raises(SourceUnavailableError, match="capture reader failed"):
            multi.read_round()
    finally:
        multi.close()


def test_threaded_close_stops_readers_and_is_safe_twice() -> None:
    sources = [FakeSource("a"), FakeSource("b")]
    multi = _multi(*sources, threaded=True, fps=2000)
    multi.open()
    assert multi.threaded is True
    multi.read_round()
    multi.close()
    multi.close()
    assert not multi._threads  # joined and cleared
    assert all(source.closes >= 1 for source in sources)


def test_slot_overwrites_count_capture_side_loss() -> None:
    """A producer outrunning the consumer must surface as slot overwrites.

    Capture-side loss ("can't keep up") is a different cause from the
    pipeline's latency-budget drops, and the M3 gate judges the two
    separately — so the counter has to exist and count.
    """
    source = FakeSource("fast")
    multi = _multi(source, threaded=True, fps=2000)  # 0.5 ms pace
    assert multi.slot_overwrites == 0  # no slots before open()
    multi.open()
    try:
        deadline = time.monotonic() + 10.0
        while source.reads < 15 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert source.reads >= 15, "reader thread did not deliver frames"
        multi.read_round()
        # 15 puts, one take: everything but the newest was overwritten.
        assert multi.slot_overwrites >= 13
    finally:
        multi.close()


def test_direct_mode_has_no_slot_overwrites() -> None:
    """The direct path has no slots — the metric is defined as zero there."""
    multi = _multi(FakeSource("a"))
    multi.open()
    try:
        multi.read_round()
        assert multi.slot_overwrites == 0
        assert multi.offered_captures == 0
        assert multi.taken_frames == 0
    finally:
        multi.close()


def test_slot_accounting_conserves_frames() -> None:
    """The M3 accounting identity: offered == overwrites + taken + pending.

    ``pending`` is the last unconsumed frame per slot at close (0..1 per
    camera). A plumbing error in any of the three counters breaks this
    identity and would otherwise surface only on the rig, where the gate
    threshold (0.1 % of ~1800 offered frames ≈ 1.8 frames) is decided by
    exactly these counts.
    """
    source = FakeSource("fast")
    multi = _multi(source, threaded=True, fps=2000)
    multi.open()
    try:
        deadline = time.monotonic() + 10.0
        while source.reads < 15 and time.monotonic() < deadline:
            time.sleep(0.01)
        for _ in range(3):
            multi.read_round()
    finally:
        multi.close()
    pending = multi.offered_captures - multi.slot_overwrites - multi.taken_frames
    assert multi.taken_frames == 3  # three rounds, one frame each
    assert 0 <= pending <= 1  # one camera: at most the last frame in the slot
    assert multi.offered_captures == multi.slot_overwrites + multi.taken_frames + pending
    assert multi.slot_overwrites > 0  # the stress pace really lost frames
