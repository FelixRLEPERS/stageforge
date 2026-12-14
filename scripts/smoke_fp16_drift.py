"""GPU smoke: ONNX CUDA-EP verification + fp16 drift on the CUDA EP.

Part of the R3-closing smoke (docs/canon-test-checklist.md, M3 section);
orchestrated by ``scripts/gpu-bench-ortgpu.ps1``.

**Two-process architecture** (audit review 2026-12-14). The ORT work and
the torch work run in SEPARATE processes, exchanging ``.npy`` files
under ``out/``:

- cuDNN is suffixed by cuDNN-major, not CUDA-major: torch cu124 ships
  ``cudnn64_9.dll`` and the cu13-flavoured ORT extras ship cuDNN 9 too —
  the SAME file name. Windows ``LoadLibrary`` resolves by base name and
  returns the already-loaded module, so in one process torch would bind
  to the cuDNN build ORT loaded first (and vice versa). Separate
  processes make the collision structurally impossible — and they
  strengthen DLL attribution for free: the ORT process logs
  ``"torch" in sys.modules == False`` at the EP assert as a MEASURED
  fact, not a DERIVED one from code structure.
- Phases:
  1. ``--phase torch``: the fixed input (frozen ``.npy`` fixture — the
     numpy version then cannot move the input stream), the processor's
     ``pixel_values``, the fp32-torch reference and the transformers-
     fp16 reference are computed and saved.
  2. ``--phase ort``: torch-free. Session through ``open_onnx_session``
     (hybrid guard + DLL log), EP assert, mini-timing (15 inferences),
     then the fp16 ONNX inference on the saved ``pixel_values``.
  3. ``--phase compare``: numpy-only. Primary metric = raw max-abs of
     the unnormalised ``predicted_depth`` vs the fp32-torch reference
     (tolerance 0.05, CPU baseline 0.0037 re-measured 2026-12-14);
     normalised drift and the post-normalise depth-jump (ONNX-GPU vs
     transformers-fp16, the slice compositing sees) are diagnostic.

Running with no ``--phase`` orchestrates all three in order and
propagates the verdict's exit code. The smoke is the R3 arbiter, not a
suggestion.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

MODEL_ID = "depth-anything/Depth-Anything-V2-Small-hf"
ONNX_PATH = Path("models/depth_anything_v2_small_fp16.onnx")
OUT_DIR = Path("out")
FIXTURE = OUT_DIR / "smoke_input_seed4.npy"
TOLERANCE = 0.05
CPU_BASELINE = 0.0037  # re-measured 2026-12-14, same metric, same input
INPUT_SHAPE = (1, 3, 518, 924)  # the fixed test input's pixel_values shape
TIMING_RUNS = 15

__all__ = ["main"]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _minmax(a: np.ndarray) -> np.ndarray:
    m = a[0] if a.ndim == 3 else a
    m = m.astype(np.float32)
    return (m - m.min()) / (m.max() - m.min())


def phase_torch() -> int:
    """Process 1: the torch side — fixed input, references, pixel_values."""
    import torch
    from transformers import AutoImageProcessor, AutoModelForDepthEstimation

    OUT_DIR.mkdir(exist_ok=True)
    if FIXTURE.is_file():
        frame = np.load(FIXTURE)
        print(f"input fixture: {FIXTURE} sha256={_sha256(FIXTURE)}")
    else:
        frame = np.random.default_rng(4).integers(0, 255, (518, 924, 3), dtype=np.uint8)
        np.save(FIXTURE, frame)
        print(f"input fixture CREATED: {FIXTURE} sha256={_sha256(FIXTURE)}")

    proc = AutoImageProcessor.from_pretrained(MODEL_ID)
    batch = proc(images=frame, return_tensors="pt")["pixel_values"]
    np.save(OUT_DIR / "smoke_pixel_values.npy", batch.numpy())

    model = AutoModelForDepthEstimation.from_pretrained(MODEL_ID).eval()
    with torch.no_grad():
        ref = model(pixel_values=batch).predicted_depth.numpy().astype(np.float32)
    np.save(OUT_DIR / "smoke_ref_fp32_torch.npy", ref)

    model16 = AutoModelForDepthEstimation.from_pretrained(MODEL_ID).eval().half()
    with torch.no_grad():
        ref16 = model16(pixel_values=batch.half()).predicted_depth.float().numpy()
    np.save(OUT_DIR / "smoke_ref_fp16_torch.npy", ref16)

    print(f"fp32 reference range: [{ref.min():.4f}, {ref.max():.4f}]")
    print("saved: smoke_pixel_values.npy, smoke_ref_fp32_torch.npy, smoke_ref_fp16_torch.npy")
    return 0


def phase_ort() -> int:
    """Process 2: the ORT side — torch-free, EP assert, mini-timing, inference."""
    from stageforge.reconstruction.onnx_support import open_onnx_session

    session, device = open_onnx_session(str(ONNX_PATH))  # CUDA EP or loud failure
    providers = session.get_providers()
    print(f"session providers: {providers}")
    assert providers[0] == "CUDAExecutionProvider", f"expected CUDA EP first, got {providers}"
    print(f"runtime device: {device}")
    # Self-contained artefact: "EP registered before torch" is MEASURED
    # from this line — this process never imported torch, and the DLL
    # log line above (torch_lib_on_path=...) comes from find_spec("torch"),
    # which locates the lib dir without importing it.
    print(f'"torch" in sys.modules at EP-assert: {"torch" in sys.modules}')

    # Mini-timing: input content is irrelevant for timing; the graph is fixed.
    rng = np.random.default_rng(0)
    dummy = rng.random(INPUT_SHAPE, dtype=np.float32)
    latencies = []
    for _ in range(TIMING_RUNS):
        t0 = time.perf_counter()
        session.run(None, {"pixel_values": dummy})
        latencies.append((time.perf_counter() - t0) * 1000.0)
    latencies.sort()
    p50 = latencies[len(latencies) // 2]
    p95 = latencies[int(len(latencies) * 0.95) - 1]
    print(
        f"mini-timing ({TIMING_RUNS} inferences, {INPUT_SHAPE}): "
        f"p50={p50:.2f} ms p95={p95:.2f} ms max={latencies[-1]:.2f} ms"
    )

    pixel_values = np.load(OUT_DIR / "smoke_pixel_values.npy")
    out = session.run(None, {"pixel_values": pixel_values})[0].astype(np.float32)
    np.save(OUT_DIR / "smoke_onnx_out.npy", out)
    print("saved: smoke_onnx_out.npy")
    return 0


def phase_compare() -> int:
    """Process 3: numpy-only — primary drift verdict + diagnostics."""
    ref = np.load(OUT_DIR / "smoke_ref_fp32_torch.npy")
    out = np.load(OUT_DIR / "smoke_onnx_out.npy")

    drift = float(np.abs(out - ref).max())
    print(
        f"fp16 drift (raw max abs, CUDA EP): {drift:.6f}  "
        f"<- PRIMARY, vs baseline {CPU_BASELINE:.6f}, tolerance {TOLERANCE}"
    )
    print(
        f"drift diagnostic (normalised max abs): "
        f"{float(np.abs(_minmax(out) - _minmax(ref)).max()):.6f}"
    )
    verdict = "PASS" if drift <= TOLERANCE else "FAIL"
    print(f"verdict: {verdict}")

    # Depth-jump diagnostic (not in the gate): on the slice compositing
    # sees — per-map min-max post-normalise — so an affine difference
    # cannot mask or exaggerate the jump; raw printed as context only.
    ref16_path = OUT_DIR / "smoke_ref_fp16_torch.npy"
    if ref16_path.is_file():
        ref16 = np.load(ref16_path)
        jump_norm = float(np.abs(_minmax(out) - _minmax(ref16)).max())
        jump_raw = float(np.abs(out - ref16).max())
        print(
            f"diagnostic: ONNX-GPU vs transformers-fp16, post-normalise max abs: "
            f"{jump_norm:.6f}  (raw, context only: {jump_raw:.6f})"
        )
    else:
        print("diagnostic: transformers-fp16 reference missing — depth-jump skipped")
    return 0 if drift <= TOLERANCE else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StageForge ORT-GPU fp16 smoke")
    parser.add_argument("--phase", choices=("torch", "ort", "compare"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.phase is not None:
        return {"torch": phase_torch, "ort": phase_ort, "compare": phase_compare}[args.phase]()

    # Orchestration: separate processes, .npy hand-off, output inherited
    # (the ps1 captures the whole stream into fp16_drift.log).
    for phase in ("torch", "ort", "compare"):
        print(f"===== phase {phase} (separate process) =====", flush=True)
        code = subprocess.call([sys.executable, str(Path(__file__).resolve()), "--phase", phase])
        if code != 0:
            print(f"phase {phase} failed (exit {code})", flush=True)
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
