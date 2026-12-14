"""Canary: ``torch.compile`` on the depth model.

The transformers fp32 row of ``scripts/measure_depth_backends.py`` has
failed with ``InternalTorchDynamoError`` since 2026-11-06 and again on
2026-12-14 (transformers 5.22 + torch 2.6). This test is the tripwire
the audit asked for: it xfails while upstream is broken and, being
``strict=True``, a fixed upstream breaks CI and forces removing the
marker — "deferred" can never silently become "forgotten". Retest on
every torch / transformers upgrade.

Two facts measured 2026-12-14 justify the test's shape:

- **CPU reproduces the same failure class as CUDA** — with
  ``CUDA_VISIBLE_DEVICES=''`` the trace raises the identical
  ``torch._dynamo.exc.InternalTorchDynamoError`` (``AttributeError:
  module 'torch.compiler' has no attribute 'is_exporting'``), in ~1 s
  instead of the ~27 min the CUDA path needs. So the nightly
  full-env canary (``perf.yml``, CPU torch from PyPI) catches the same
  breakage, and this test pins CPU to stay fast on dev machines too.
  A CUDA-only breakage would be missed here — that path stays covered
  by ``measure_depth_backends.py`` when a human runs it.
- The exception class is pinned via ``raises=`` (xfail has no
  ``match=``), and the body additionally asserts the message carries
  ``is_exporting`` — ``InternalTorchDynamoError`` is a wide wrapper, so
  a *different* Dynamo bug of the same class must fail the test, not
  silently keep the marker green.
"""

from __future__ import annotations

from typing import Any

import pytest

MODEL_ID = "depth-anything/Depth-Anything-V2-Small-hf"


def _has_ml() -> bool:
    try:
        import torch  # noqa: F401
        import transformers  # noqa: F401
    except ImportError:
        return False
    return True


requires_ml = pytest.mark.skipif(not _has_ml(), reason="requires [ml] extras")


def _xfail_dynamo() -> pytest.MarkDecorator:
    """``xfail(strict=True)``, pinned to the exact exception class when importable.

    The class lives in a private torch module; bare environments (no
    torch) skip this test anyway, so the import is best-effort.
    """
    kwargs: dict[str, Any] = {
        "reason": (
            "transformers 5.x + torch 2.6 Dynamo trace error "
            "(module 'torch.compiler' has no attribute 'is_exporting'; "
            "measured on CPU and CUDA 2026-12-14); strict=True so the "
            "upstream fix fails CI and forces removing this marker"
        ),
        "strict": True,
    }
    try:
        from torch._dynamo.exc import InternalTorchDynamoError

        kwargs["raises"] = InternalTorchDynamoError
    except ImportError:  # pragma: no cover - torch present means the import works
        pass
    return pytest.mark.xfail(**kwargs)


@requires_ml
@_xfail_dynamo()
def test_torch_compile_depth_model() -> None:
    """Compile the depth model and run one forward — the exact bench row, on CPU."""
    import torch
    from transformers import AutoModelForDepthEstimation

    model = AutoModelForDepthEstimation.from_pretrained(MODEL_ID).eval()
    compiled = torch.compile(model)
    pixel_values = torch.randn(1, 3, 112, 112)  # 112 = 8 * 14, the patch grid
    from torch._dynamo.exc import InternalTorchDynamoError

    try:
        with torch.no_grad():
            outputs = compiled(pixel_values=pixel_values)
    except InternalTorchDynamoError as exc:
        # ``InternalTorchDynamoError`` is a wide wrapper: pin the *bug*, not
        # just the class. A different Dynamo failure must surface as a test
        # failure (an AssertionError is not in ``raises=``), not keep this
        # marker green after the original bug was fixed differently.
        assert "is_exporting" in str(exc), f"different Dynamo bug: {exc}"
        pytest.xfail("known transformers 5.x + torch 2.6 bug: is_exporting AttributeError")
    else:
        # Upstream fixed: the strict marker turns this into a hard XPASS
        # failure, forcing removal of the marker.
        assert outputs.predicted_depth.shape == (1, 112, 112)
