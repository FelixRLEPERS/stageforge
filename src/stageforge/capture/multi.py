"""Multi-camera alignment without genlock.

Two USB capture cards on two different host controllers will not deliver
frames in lock-step: their counters drift by a frame or two depending on
USB scheduling. Rather than pretending we have genlock, this source
reads every camera once per round and *reports* how far apart the frame
ids are. A skew above ``max_skew`` is logged and counted, so drift shows
up in the run summary instead of silently degrading the composite.

With ``threaded=True`` every source gets its own reader thread feeding a
latest-wins slot: :meth:`read_round` then returns the freshest frame of
each camera immediately instead of serialising two blocking ``read()``
calls (which on a 30 fps rig can add a full frame period to every round).
Stale frames are overwritten in the slot — the same drop-late-work
policy the pipeline applies to its latency budget.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from time import monotonic

from stageforge.capture.base import CaptureSource, SourceUnavailableError
from stageforge.core.log import logger
from stageforge.core.types import Frame

__all__ = ["MultiCameraSource"]

_TAKE_TIMEOUT_S = 5.0
_JOIN_TIMEOUT_S = 2.0


class _LatestSlot:
    """Latest-wins mailbox between one camera's reader thread and the round.

    The reader thread ``put()``s every frame it gets; ``take()`` blocks
    until a frame *newer* than the one the pipeline last consumed shows
    up, so a slow consumer never sees the same frame twice and a dead
    camera surfaces as an error instead of a hang.

    ``overwrites`` counts frames replaced in the slot before the consumer
    took them — capture-side frame loss ("can't keep up"), a different
    cause from the pipeline's latency-budget drops ("frame went stale"),
    which the M3 gate judges separately.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._frame: Frame | None = None
        self._error = ""
        self._stopped = False
        self._consumed = -1
        self._overwrites = 0
        self._puts = 0
        self._taken = 0

    @property
    def overwrites(self) -> int:
        """Frames replaced in the slot before being consumed."""
        return self._overwrites

    @property
    def puts(self) -> int:
        """Frames the reader delivered to the slot (the offered count)."""
        return self._puts

    @property
    def taken(self) -> int:
        """Frames the consumer took out of the slot."""
        return self._taken

    def put(self, frame: Frame) -> None:
        """Store ``frame`` as the newest and wake any waiter."""
        with self._cond:
            if self._frame is not None and self._frame.sequence != self._consumed:
                self._overwrites += 1
            self._puts += 1
            self._frame = frame
            self._cond.notify_all()

    def fail(self, message: str) -> None:
        """Record a reader-thread failure and wake any waiter."""
        with self._cond:
            self._error = message
            self._cond.notify_all()

    def stop(self) -> None:
        """Release waiters during shutdown."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    def take(self, after_sequence: int, timeout_s: float = _TAKE_TIMEOUT_S) -> Frame:
        """Block until a frame with ``sequence > after_sequence`` arrives."""
        deadline = monotonic() + timeout_s
        with self._cond:
            while True:
                frame = self._frame
                if frame is not None and frame.sequence > after_sequence:
                    self._consumed = frame.sequence
                    self._taken += 1
                    return frame
                if self._error:
                    raise SourceUnavailableError(self._error)
                remaining = deadline - monotonic()
                if remaining <= 0 or self._stopped:
                    last = frame.sequence if frame is not None else None
                    raise SourceUnavailableError(
                        f"no fresh frame within {timeout_s:.1f}s (last sequence={last})"
                    )
                self._cond.wait(remaining)


class MultiCameraSource(CaptureSource):
    """Reads several :class:`CaptureSource` objects as aligned rounds."""

    def __init__(
        self,
        sources: list[CaptureSource],
        max_skew: int = 2,
        max_frames: int | None = None,
        threaded: bool = False,
        fps: float = 30.0,
    ) -> None:
        if not sources:
            raise ValueError("MultiCameraSource requires at least one source")
        self._sources = list(sources)
        self._max_skew = max_skew
        self.max_frames = max_frames
        self._desyncs = 0
        self._rounds = 0
        self._closed = False
        self._threaded = bool(threaded)
        self._fps = float(fps) if fps > 0 else 0.0
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._slots: list[_LatestSlot] = []
        self._taken: list[int] = [0] * len(sources)

    @property
    def desyncs(self) -> int:
        """Number of rounds whose frame-id spread exceeded ``max_skew``."""
        return self._desyncs

    @property
    def rounds(self) -> int:
        """Number of completed read rounds."""
        return self._rounds

    @property
    def slot_overwrites(self) -> int:
        """Frames lost in the latest-wins slots (threaded mode only).

        Capture-side loss — distinct from the pipeline's latency-budget
        drops; the M3 gate (docs/canon-test-checklist.md) judges the two
        causes separately. Zero in direct mode, which has no slots.
        """
        return sum(slot.overwrites for slot in self._slots)

    @property
    def offered_captures(self) -> int:
        """Frames the reader threads delivered to the slots (threaded only).

        The conservation identity the M3 accounting rests on::

            offered_captures == slot_overwrites + taken + pending

        where ``pending`` is the last unconsumed frame per slot at close
        (0..len(sources)). Direct mode has no slots and reads 0.
        """
        return sum(slot.puts for slot in self._slots)

    @property
    def taken_frames(self) -> int:
        """Frames the consumer took out of the slots (threaded only)."""
        return sum(slot.taken for slot in self._slots)

    @property
    def sources(self) -> tuple[CaptureSource, ...]:
        """The underlying sources, in read order."""
        return tuple(self._sources)

    @property
    def threaded(self) -> bool:
        """Whether reader threads feed the slots (see module docstring)."""
        return self._threaded

    def open(self) -> None:
        """Open every source; roll back the ones already opened on failure."""
        opened: list[CaptureSource] = []
        try:
            for source in self._sources:
                source.open()
                opened.append(source)
        except Exception:
            for source in reversed(opened):
                source.close()
            raise
        logger.info(f"multi-camera opened: {len(self._sources)} sources")
        if self._threaded and not self._threads:
            self._start_readers()

    def _start_readers(self) -> None:
        """Spawn one reader thread per source, each feeding a latest-wins slot."""
        self._slots = [_LatestSlot() for _ in self._sources]
        for index, (source, slot) in enumerate(zip(self._sources, self._slots, strict=True)):
            thread = threading.Thread(
                target=self._read_loop,
                args=(source, slot),
                name=f"stageforge-capture-{index}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        logger.info(f"multi-camera threaded readers started: {len(self._threads)}")

    def _read_loop(self, source: CaptureSource, slot: _LatestSlot) -> None:
        """Read ``source`` until stopped; pace synthetic sources at ``fps``.

        Real UVC sources block in ``read()`` until the driver delivers a
        frame, so the pace is a no-op there; generated sources would
        otherwise spin one core per camera.
        """
        interval = 1.0 / self._fps if self._fps > 0 else 0.0
        next_due = monotonic()
        try:
            while not self._stop.is_set():
                slot.put(source.read())
                if interval <= 0:
                    continue
                next_due += interval
                delay = next_due - monotonic()
                if delay > 0:
                    self._stop.wait(delay)
                else:
                    next_due = monotonic()
        except Exception as exc:
            if not self._stop.is_set():
                logger.warning(
                    f"capture reader thread {threading.current_thread().name} stopped: {exc}"
                )
                slot.fail(f"capture reader failed: {exc}")

    def read(self) -> Frame:
        """Contract-compatible single frame: the primary camera's picture.

        Use :meth:`read_round` when you need every camera at once.
        """
        return self.read_round()[0]

    def read_round(self) -> list[Frame]:
        """Read one frame per camera and check the frame-id spread."""
        frames = self._read_round_threaded() if self._threaded else self._read_round_direct()
        if not frames:
            raise SourceUnavailableError("multi-camera read produced no frames")

        self._rounds += 1
        sequence = [frame.sequence for frame in frames]
        spread = max(sequence) - min(sequence)
        if spread > self._max_skew:
            self._desyncs += 1
            logger.warning(
                f"camera desync: frame_ids={sequence} spread={spread} max_skew={self._max_skew}"
            )
        return frames

    def _read_round_direct(self) -> list[Frame]:
        """Blocking path: read every source in sequence (original behaviour)."""
        return [source.read() for source in self._sources]

    def _read_round_threaded(self) -> list[Frame]:
        """Latest-wins path: take the freshest frame each reader delivered."""
        frames: list[Frame] = []
        for index, slot in enumerate(self._slots):
            frame = slot.take(self._taken[index])
            self._taken[index] = frame.sequence
            frames.append(frame)
        return frames

    def frames(self) -> Iterator[Frame]:
        """Yield every camera's frame, round by round (flat iterator).

        Bounded by ``max_frames`` so an unattended consumer cannot spin
        forever once every source has delivered that many rounds.
        """
        produced = 0
        while self._sources and (self.max_frames is None or produced < self.max_frames):
            for frame in self.read_round():
                yield frame
                produced += 1
                if self.max_frames is not None and produced >= self.max_frames:
                    return

    def close(self) -> None:
        """Stop reader threads, then close every source. Safe to call twice.

        Idempotent: a second call is a no-op, so sources are released
        exactly once even if the caller tears down defensively.
        """
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        for slot in self._slots:
            slot.stop()
        for thread in self._threads:
            thread.join(timeout=_JOIN_TIMEOUT_S)
        self._threads = []
        for source in self._sources:
            try:
                source.close()
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning(f"close failed for {type(source).__name__}: {exc}")

    def now_us(self) -> int:
        """Shared monotonic timestamp for a round, in microseconds."""
        return int(monotonic() * 1_000_000)
