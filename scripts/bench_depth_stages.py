"""Per-stage breakdown of the monocular depth path — where does the time go?

Usage::

    python scripts/bench_depth_stages.py [--frames 20] [--warmup 3]

The M3 gate (``docs/canon-test-checklist.md``) sends a depth path over
33 ms to "fp16 ONNX export + GPU upsample", but a total alone does not
say *which* stage to cut. This probe times every stage of
``MonocularDepthProvider._infer`` separately — HF processor
preprocessing, host-to-device transfer, model forward, bicubic
upsample, device-to-host copy, normalise — for the transformers-fp16
path and for whichever ONNX graphs exist on this machine, so the
optimisation target is a measured fact and not a guess.

The runners mirror ``_depth_backends.py``; a failing backend becomes a
row with its error instead of aborting the table.
"""

from __future__ import annotations

import argparse
import sys
from time import perf_counter
from typing import Any

import numpy as np
from _depth_backends import MODEL_ID, ONNX_FP16_MODEL, ONNX_MODEL, frame, free_gpu, normalise

STAGE_NAMES = ("processor", "transfer", "forward", "upsample", "to_host", "normalise")

__all__ = ["main"]


def _timed(stages: dict[str, list[float]], name: str, start: float) -> float:
    """Record ``now - start`` into ``stages[name]`` and return ``now``."""
    now = perf_counter()
    stages[name].append((now - start) * 1000.0)
    return now


def _hf_runner(
    processor: Any,
    rgb: np.ndarray,
    device: str,
    stages: dict[str, list[float]],
) -> tuple[Any, Any]:
    """Build one HF fp16-CUDA stage runner; returns (runner, cleanup)."""
    import torch
    import torch.nn.functional as functional
    from transformers import AutoModelForDepthEstimation

    height, width = rgb.shape[:2]
    holder: list[Any] = [
        AutoModelForDepthEstimation.from_pretrained(MODEL_ID).half().to(device).eval()
    ]

    def runner() -> None:
        t0 = perf_counter()
        batch = processor(images=rgb, return_tensors="pt")
        t1 = _timed(stages, "processor", t0)
        tensors = {name: t.to(device) for name, t in batch.items()}
        tensors = {name: (t.half() if t.is_floating_point() else t) for name, t in tensors.items()}
        t2 = _timed(stages, "transfer", t1)
        with torch.no_grad():
            outputs = holder[0](**tensors)
        t3 = _timed(stages, "forward", t2)
        depth = functional.interpolate(
            outputs.predicted_depth.float()[:, None],
            size=(height, width),
            mode="bicubic",
            align_corners=False,
        )
        t4 = _timed(stages, "upsample", t3)
        array = np.asarray(depth[0, 0].detach().cpu().numpy(), dtype=np.float32)
        t5 = _timed(stages, "to_host", t4)
        normalise(array)
        _timed(stages, "normalise", t5)

    def cleanup() -> None:
        holder.clear()
        free_gpu()

    return runner, cleanup


def _onnx_runner(
    processor: Any,
    rgb: np.ndarray,
    model_path,
    stages: dict[str, list[float]],
) -> tuple[Any, Any]:
    """Build one ONNX stage runner; the session opens exactly like production."""
    import cv2

    from stageforge.reconstruction.onnx_support import open_onnx_session

    height, width = rgb.shape[:2]
    session, _ = open_onnx_session(str(model_path))
    input_type = str(session.get_inputs()[0].type)
    feed_dtype = np.float16 if input_type.endswith("float16") else np.float32
    holder: list[Any] = [session]

    def runner() -> None:
        t0 = perf_counter()
        batch = processor(images=rgb, return_tensors="np")
        t1 = _timed(stages, "processor", t0)
        pixel_values = np.asarray(batch["pixel_values"], dtype=feed_dtype)
        t2 = _timed(stages, "transfer", t1)  # numpy cast: the "transfer" slot
        depth = holder[0].run(None, {"pixel_values": pixel_values})[0][0]
        t3 = _timed(stages, "forward", t2)
        # fp16 graphs emit float16, which cv2.resize rejects (it takes
        # 8u/16u/32f) — cast first, exactly like the production _infer_onnx.
        depth = np.asarray(depth, dtype=np.float32)
        if depth.shape != (height, width):
            depth = cv2.resize(depth, (width, height), interpolation=cv2.INTER_CUBIC)
        t4 = _timed(stages, "upsample", t3)
        array = np.asarray(depth, dtype=np.float32)
        t5 = _timed(stages, "to_host", t4)
        normalise(array)
        _timed(stages, "normalise", t5)

    def cleanup() -> None:
        holder.clear()
        free_gpu()

    return runner, cleanup


def _measure(runner: Any, warmup: int, frames: int) -> None:
    """Warm up, then run ``frames`` measured iterations in place."""
    for _ in range(max(0, warmup)):
        runner()
    for _ in range(frames):
        runner()


def _attempt(label: str, factory: Any, warmup: int, frames: int) -> dict[str, list[float]]:
    """One backend's stage timings; failures print and yield nothing."""
    stages: dict[str, list[float]] = {name: [] for name in STAGE_NAMES}
    try:
        runner, cleanup = factory(stages)
        try:
            _measure(runner, warmup, frames)
        finally:
            cleanup()
    except Exception as exc:
        print(f"  {label}: failed — {type(exc).__name__}: {exc}", file=sys.stderr)
        return {}
    return stages


def _print_row(label: str, stages: dict[str, list[float]]) -> float:
    """Print one stage row plus the per-iteration total distribution; returns the summed average."""
    if not stages:
        return float("inf")
    means = {name: float(np.mean(values)) for name, values in stages.items() if values}
    cells = "".join(f"{means.get(name, 0.0):9.2f}" for name in STAGE_NAMES)
    total = sum(means.values())
    print(f"  {label:<28}{cells}{total:9.2f}")
    # Per-iteration totals: the stages run in lockstep, so summing the
    # parallel lists gives one duration per frame — the distribution the
    # M3 gate (p95, dropped-rate) is actually judged on, not the mean.
    lengths = [len(values) for values in stages.values() if values]
    if lengths and min(lengths) > 1:
        rows = min(lengths)
        sums = np.sum([stages[name][:rows] for name in STAGE_NAMES if stages[name]], axis=0)
        print(
            f"  {'  totals p50/p95/p99/std':<28}"
            f"{np.percentile(sums, 50):9.2f}{np.percentile(sums, 95):9.2f}"
            f"{np.percentile(sums, 99):9.2f}{float(np.std(sums)):9.2f}"
        )
    return total


def main(argv: list[str] | None = None) -> int:
    """Probe every depth stage on this machine and print the breakdown."""
    parser = argparse.ArgumentParser(description="StageForge depth stage breakdown")
    parser.add_argument("--frames", type=int, default=20, help="measured iterations")
    parser.add_argument("--warmup", type=int, default=3, help="unmeasured warm-up runs")
    args = parser.parse_args(argv)

    try:
        import torch

        cuda = torch.cuda.is_available()
        print(f"torch {torch.__version__}  cuda_available={cuda}")
    except ImportError as exc:
        print(f'{exc} — install with: pip install -e ".[ml]"', file=sys.stderr)
        return 1
    if not cuda:
        print("no CUDA here — the fp16 rows are the production path; aborting", file=sys.stderr)
        return 1

    from transformers import AutoImageProcessor

    processor = AutoImageProcessor.from_pretrained(MODEL_ID)
    rgb = frame()
    print(f"frame {rgb.shape[1]}x{rgb.shape[0]}, warmup={args.warmup} iters={args.frames}")
    header = "".join(f"{name:>9}" for name in STAGE_NAMES)
    print(f"  {'backend':<28}{header}{'TOTAL':>9}")

    totals: dict[str, float] = {}
    jobs: list[tuple[str, Any]] = [
        (
            "transformers fp16 (cuda)",
            lambda stages: _hf_runner(processor, rgb, "cuda", stages),
        ),
    ]
    if ONNX_MODEL.is_file():
        jobs.append(
            (
                f"onnx ({ONNX_MODEL.name})",
                lambda stages, path=ONNX_MODEL: _onnx_runner(processor, rgb, path, stages),
            )
        )
    if ONNX_FP16_MODEL.is_file():
        jobs.append(
            (
                f"onnx fp16 ({ONNX_FP16_MODEL.name})",
                lambda stages, path=ONNX_FP16_MODEL: _onnx_runner(processor, rgb, path, stages),
            )
        )
    for label, factory in jobs:
        totals[label] = _print_row(label, _attempt(label, factory, args.warmup, args.frames))

    best = min(totals, key=lambda key: totals[key])
    print(
        f"best: {best} at {totals[best]:.2f} ms — budget 33 ms: "
        + ("OK" if totals[best] <= 33.0 else "OVER")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
