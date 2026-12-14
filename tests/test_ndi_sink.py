"""NDIOutputSink against a fake ``NDIlib`` module — no runtime needed.

The real NDI runtime cannot be installed on CI, so the sink's contract
(open/degrade/send/close) is verified against a scripted stand-in that
records every call. This is the only way the 27 %-covered module gets
tested; the degraded paths are the ones a show actually hits.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from stageforge.core.types import AlphaMask, Frame
from stageforge.output.base import SinkWriteError
from stageforge.output.ndi_sink import NDIOutputSink


def _make_fake_ndi(
    *,
    fourccs: tuple[str, ...] = ("FOURCC_VIDEO_TYPE_RGBA",),
    init_ok: bool = True,
    sender_ok: bool = True,
) -> SimpleNamespace:
    """A module-shaped stand-in for ``NDIlib`` with call recording."""
    fake = SimpleNamespace()
    fake.sent: list[Any] = []
    fake.destroy_calls = 0
    fake.send_destroy_calls = 0
    fake.initialize = lambda: init_ok
    fake.destroy = lambda: setattr(fake, "destroy_calls", fake.destroy_calls + 1)
    fake.SendCreate = lambda: SimpleNamespace(ndi_name="")
    fake.send_create = lambda settings: object() if sender_ok else None
    fake.VideoFrameV2 = lambda: SimpleNamespace(data=None, FourCC=None)
    fake.send_send_video_v2 = lambda sender, frame: fake.sent.append(frame.data)
    fake.send_destroy = lambda sender: setattr(
        fake, "send_destroy_calls", fake.send_destroy_calls + 1
    )
    for name in ("FOURCC_VIDEO_TYPE_RGBA", "FOURCC_VIDEO_TYPE_BGRA", "FOURCC_VIDEO_TYPE_RGBX"):
        setattr(fake, name, 1 if name in fourccs else None)
    return fake


def _fill() -> Frame:
    return Frame(
        timestamp_us=1,
        camera_id="cam",
        width=2,
        height=2,
        data=np.full((2, 2, 3), 128, dtype=np.uint8),
        sequence=1,
    )


def _key() -> AlphaMask:
    return AlphaMask(camera_id="cam", timestamp_us=1, data=np.full((2, 2), 255, dtype=np.uint8))


@pytest.fixture
def inject_ndi(monkeypatch: pytest.MonkeyPatch):
    """Install a fake NDIlib module for the duration of one test."""

    def _install(fake: SimpleNamespace) -> SimpleNamespace:
        monkeypatch.setitem(sys.modules, "NDIlib", fake)
        return fake

    return _install


def test_open_streams_and_send_counts_frames(inject_ndi) -> None:
    fake = inject_ndi(_make_fake_ndi())
    sink = NDIOutputSink(name="Test Sink")
    sink.open()
    assert sink.is_streaming is True
    assert sink.reason == ""

    stats = sink.send(_fill(), _key())
    assert stats.sent_frames == 1
    assert stats.dropped_frames == 0
    # one RGBA buffer really reached the runtime
    assert len(fake.sent) == 1
    assert fake.sent[0].shape == (2, 2, 4)
    assert fake.sent[0].dtype == np.uint8

    sink.close()
    assert fake.send_destroy_calls == 1
    assert fake.destroy_calls == 1
    assert sink.is_streaming is False


def test_send_before_open_raises(inject_ndi) -> None:
    inject_ndi(_make_fake_ndi())
    sink = NDIOutputSink()
    with pytest.raises(SinkWriteError, match="before open"):
        sink.send(_fill(), _key())


def test_runtime_initialize_failure_degrades(inject_ndi) -> None:
    inject_ndi(_make_fake_ndi(init_ok=False))
    sink = NDIOutputSink()
    sink.open()
    assert sink.is_streaming is False
    assert "initialise" in sink.reason
    stats = sink.send(_fill(), _key())
    assert stats.sent_frames == 0
    assert stats.dropped_frames == 1


def test_sender_unavailable_degrades(inject_ndi) -> None:
    inject_ndi(_make_fake_ndi(sender_ok=False))
    sink = NDIOutputSink()
    sink.open()
    assert "could not create a sender" in sink.reason


def test_missing_module_degrades_with_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    # No fake installed: the real ndi-python is absent here, so the import
    # inside open() must fail and the sink must explain how to fix it.
    monkeypatch.delitem(sys.modules, "NDIlib", raising=False)
    sink = NDIOutputSink()
    sink.open()
    assert sink.is_streaming is False
    assert "ndi-python is not installed" in sink.reason


def test_bgra_fourcc_selects_bgr_to_bgra_conversion(inject_ndi) -> None:
    fake = inject_ndi(_make_fake_ndi(fourccs=("FOURCC_VIDEO_TYPE_BGRA",)))
    sink = NDIOutputSink()
    sink.open()
    sink.send(_fill(), _key())
    assert len(fake.sent) == 1
    assert fake.sent[0].shape == (2, 2, 4)
    # BGR2BGRA keeps the channel order, alpha slot filled by the runtime
    assert sink._conversion == cv2.COLOR_BGR2BGRA


def test_close_is_safe_twice(inject_ndi) -> None:
    fake = inject_ndi(_make_fake_ndi())
    sink = NDIOutputSink()
    sink.open()
    sink.close()
    sink.close()
    assert fake.destroy_calls == 1
