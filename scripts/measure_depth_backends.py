"""Benchmark monocular-depth backends on one synthetic 1920x1080 frame.

Usage::

    python scripts/measure_depth_backends.py [--frames 20] [--warmup 3]

Each row runs ``MonocularDepthProvider._infer``'s exact steps —
``processor()`` preprocessing, inference, bicubic resize, min-max
normalise — and a failing backend becomes a row with its error instead of
aborting the table. The runners live in ``scripts/_depth_backends.py``;
their cleanup frees VRAM before the next row is measured. No camera.
"""

from __future__ import annotations

import argparse
import sys
from time import perf_counter
from typing import Any

import numpy as np
from _depth_backends import (
    MODEL_ID,
    ONNX_FP16_MODEL,
    frame,
    hf_factory,
    onnx_factory,
)

BUDGET_MS = 33.0

__all__ = ["main"]


def _measure(runner: Any, warmup: int, frames: int) -> tuple[list[float], np.ndarray]:
    """Warm up, then time ``frames`` runs; returns (ms samples, last output)."""
    output = runner()
    for _ in range(max(0, warmup - 1)):
        output = runner()
    samples: list[float] = []
    for _ in range(frames):
        start = perf_counter()
        output = runner()
        samples.append((perf_counter() - start) * 1000.0)
    return samples, np.asarray(output)


def _row(label: str, samples: list[float], shape: str) -> dict[str, Any]:
    values = np.asarray(samples, dtype=np.float64)
    return {
        "backend": label,
        "avg": f"{values.mean():8.2f}",
        "p50": f"{np.percentile(values, 50):8.2f}",
        "p95": f"{np.percentile(values, 95):8.2f}",
        "p99": f"{np.percentile(values, 99):8.2f}",
        "std": f"{values.std():8.2f}",
        "shape": shape,
        "ms": float(values.mean()),
    }


def _skip(label: str, reason: str) -> dict[str, Any]:
    na = "     n/a"
    return {
        "backend": label,
        "avg": na,
        "p50": na,
        "p95": na,
        "p99": na,
        "std": na,
        "shape": reason[:60],
        "ms": float("inf"),
    }


def _attempt(label: str, factory: Any, args: argparse.Namespace) -> dict[str, Any]:
    """Build one backend and time it; failures become table rows."""
    try:
        runner, describe, cleanup = factory()
        try:
            samples, output = _measure(runner, args.warmup, args.frames)
            return _row(label, samples, describe(output))
        finally:
            cleanup()
    except Exception as exc:
        return _skip(label, f"failed: {type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    """Load every backend that works here and print the comparison table."""
    parser = argparse.ArgumentParser(description="StageForge depth backend benchmark")
    parser.add_argument(
        "--frames",
        type=int,
        default=20,
        help="measured iterations (the M3 protocol asks for >= 600 on the rig)",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=3,
        help="unmeasured warm-up runs (the M3 protocol asks for >= 60)",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=None,
        help=(
            "substring filter on backend labels, repeatable; default = every "
            "row (full audit reproduction). The ORT smoke uses it to skip the "
            "torch.compile row: its CUDA trace costs ~27 min to reach a "
            "known InternalTorchDynamoError (measured 2026-12-14), and that "
            "path is covered by the CPU canary (tests/test_torch_compile_"
            "canary.py) instead."
        ),
    )
    args = parser.parse_args(argv)

    try:
        import torch

        cuda = torch.cuda.is_available()
        print(f"torch {torch.__version__}  cuda_available={cuda}")
    except ImportError as exc:
        print(f'{exc} — install with: pip install -e ".[ml]"', file=sys.stderr)
        return 1

    rgb = frame()
    height, width = rgb.shape[:2]
    print(f"frame {width}x{height} (synthetic gradient), warmup={args.warmup} iters={args.frames}")

    from transformers import AutoImageProcessor

    processor = AutoImageProcessor.from_pretrained(MODEL_ID)
    print(f"processor.image_mean={processor.image_mean} image_std={processor.image_std}")

    device = "cuda" if cuda else "cpu"
    common = (processor, rgb, height, width)

    def att(label: str, factory: Any) -> dict[str, Any]:
        return _attempt(label, factory, args)

    # Candidates are (label, factory-or-None, skip-reason); the --only
    # filter runs BEFORE any factory is built, so excluded rows cost
    # nothing — that is the point for the ORT smoke (see --only help).
    candidates: list[tuple[str, Any, str]] = [
        (
            "transformers fp32 (device=auto)",
            lambda: hf_factory(common, device, "fp32"),
            "",
        ),
        (
            "transformers fp16 (cuda)",
            (lambda: hf_factory(common, "cuda", "fp16")) if cuda else None,
            "" if cuda else "skipped: no CUDA",
        ),
        ("torch.compile fp32", lambda: hf_factory(common, device, "compile"), ""),
        (f"onnx ({'cuda' if cuda else 'cpu'})", lambda: onnx_factory(common), ""),
    ]
    if ONNX_FP16_MODEL.is_file():
        # M3 optimisation: the half-precision graph, same session-opening path.
        candidates.append(
            (
                f"onnx fp16 ({'cuda' if cuda else 'cpu'})",
                lambda: onnx_factory(common, ONNX_FP16_MODEL),
                "",
            )
        )

    rows: list[dict[str, Any]] = []
    for label, factory, skip_reason in candidates:
        if args.only and not any(pattern in label for pattern in args.only):
            rows.append(_skip(label, "not selected (--only)"))
        elif factory is None:
            rows.append(_skip(label, skip_reason))
        else:
            rows.append(att(label, factory))

    print(f"{'backend':<34}{'avg':>9}{'p50':>9}{'p95':>9}{'p99':>9}{'std':>9}  shape")
    for row in rows:
        print(
            f"{row['backend']:<34}{row['avg']:>9}{row['p50']:>9}"
            f"{row['p95']:>9}{row['p99']:>9}{row['std']:>9}  {row['shape']}"
        )

    best = min(rows, key=lambda row: row["ms"])
    verdict = "OK" if best["ms"] <= BUDGET_MS else "FAIL"
    print(f"recommended: {best['backend']}, {best['ms']:.1f} ms -> budget 33 ms: {verdict}")
    print(
        "note: verdict is on the average; the M3 gate (docs/canon-test-checklist.md)"
        " is p95 <= 33 ms AND dropped < 0.1% sustained — judge on p95, not avg"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
