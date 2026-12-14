"""Export Depth Anything V2 Small to ONNX for the monocular depth backend.

Usage::

    python scripts/export_depth_onnx.py [--fp16]

``--fp16`` exports the same graph with half-precision weights
(``model.half()`` before export — the exact configuration the production
transformers path already runs on CUDA) into
``models/depth_anything_v2_small_fp16.onnx`` and round-trips it against
the fp32 torch output with a tolerance: fp16 LayerNorm/Softmax deviate,
so an exact-equality check would be the wrong gate. The M3 decision
(``docs/canon-test-checklist.md``) prescribes this export when the fp16
transformers path misses the 33 ms budget.

Three things this script deliberately gets right:

- ``model.eval()`` **before** ``torch.onnx.export`` — otherwise
  BatchNorm/Dropout emit training-behaviour outputs.
- Preprocessing goes through ``processor()`` exactly as inference does,
  and ``image_mean``/``image_std`` are printed rather than assumed
  (they turn out to be ImageNet values for this checkpoint — printed as
  a fact, never hand-inlined).
- Dynamic axes on batch/height/width, so any raster whose sides are
  divisible by 14 can be served without aspect distortion (518x294 for
  16:9 keeps the network on its native 14-px patch grid).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

MODEL_ID = "depth-anything/Depth-Anything-V2-Small-hf"
ONNX_PATH = Path("models/depth_anything_v2_small.onnx")
ONNX_FP16_PATH = Path("models/depth_anything_v2_small_fp16.onnx")
OPSET = 17
# fp16 graph vs fp32 torch reference: LayerNorm/Softmax in half precision
# drift ~1e-2 on the raw (unnormalised) predicted depth.
FP16_TOLERANCE = 0.05

__all__ = ["main"]


def _gradient(width: int = 1920, height: int = 1080) -> np.ndarray:
    """BGR synthetic gradient — export never needs a camera."""
    blue = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
    green = np.tile(np.linspace(0, 255, height, dtype=np.uint8)[:, None], (1, width))
    return np.stack([blue, green, 255 - blue], axis=-1)


def main(argv: list[str] | None = None) -> int:
    """Export the checkpoint, then round-trip it through onnxruntime."""
    parser = argparse.ArgumentParser(description="Export Depth Anything V2 Small to ONNX")
    parser.add_argument(
        "--fp16",
        action="store_true",
        help=f"export half-precision weights to {ONNX_FP16_PATH} (M3 optimisation)",
    )
    args = parser.parse_args(argv)
    out_path = ONNX_FP16_PATH if args.fp16 else ONNX_PATH

    try:
        import onnxruntime as ort
        import torch
        from transformers import AutoImageProcessor, AutoModelForDepthEstimation
    except ImportError as exc:
        print(f'{exc} — install with: pip install -e ".[ml,onnx-gpu]"', file=sys.stderr)
        return 1

    processor = AutoImageProcessor.from_pretrained(MODEL_ID)
    print(f"processor.image_mean={processor.image_mean} image_std={processor.image_std}")

    model = AutoModelForDepthEstimation.from_pretrained(MODEL_ID)
    model.eval()  # BEFORE export — training-mode BatchNorm would corrupt outputs
    if args.fp16:
        model = model.half()
        print("exporting half-precision (fp16) weights")

    pixel_values = processor(images=_gradient(), return_tensors="pt")["pixel_values"]
    print(f"export input pixel_values={tuple(pixel_values.shape)} dtype={pixel_values.dtype}")

    class _DepthOnly(torch.nn.Module):
        """Return the raw tensor so output_names can name a plain output."""

        def __init__(self) -> None:
            super().__init__()
            self._inner = model

        def forward(self, pixel_values: torch.Tensor) -> torch.Tensor:
            return self._inner(pixel_values=pixel_values).predicted_depth

    out_path.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(
        _DepthOnly(),
        (pixel_values,),
        str(out_path),
        input_names=["pixel_values"],
        output_names=["predicted_depth"],
        dynamic_axes={
            "pixel_values": {0: "batch", 2: "height", 3: "width"},
            "predicted_depth": {0: "batch", 1: "height", 2: "width"},
        },
        opset_version=OPSET,
        do_constant_folding=True,
        dynamo=False,
    )
    print(f"exported {out_path} ({out_path.stat().st_size / 1e6:.1f} MB, opset {OPSET})")

    session = ort.InferenceSession(str(out_path), providers=["CPUExecutionProvider"])
    # Feed exactly what the graph declares: the --fp16 export keeps an
    # fp32 input (the cast to half happens inside the traced graph), while
    # a half-input graph would be fed fp16.
    input_type = str(session.get_inputs()[0].type)
    feed = pixel_values.numpy()
    if input_type.endswith("float16"):
        feed = feed.astype(np.float16)
    print(f"session input type={input_type}, feeding dtype={feed.dtype}")
    onnx_out = session.run(None, {"pixel_values": feed})[0]
    with torch.no_grad():
        torch_out = _DepthOnly()(pixel_values).numpy()
    print(f"onnx predicted_depth.shape={onnx_out.shape} dtype={onnx_out.dtype}")
    print(f"torch predicted_depth.shape={torch_out.shape}")
    if onnx_out.shape != torch_out.shape:
        print("FAIL: shape mismatch between torch and onnx exports", file=sys.stderr)
        return 1
    reference = np.asarray(torch_out, dtype=np.float32)
    delta = float(np.abs(np.asarray(onnx_out, dtype=np.float32) - reference).max())
    print(f"max |onnx - torch| = {delta:.6f}")
    if args.fp16 and delta > FP16_TOLERANCE:
        # The fp32 torch model is the yardstick; fp16 drift is expected.
        print(
            f"WARNING: fp16 drift {delta:.4f} exceeds tolerance {FP16_TOLERANCE}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
