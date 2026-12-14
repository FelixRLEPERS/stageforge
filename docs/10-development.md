# Development Guide

## Layout

```
src/stageforge/        installable package
  core/                shared types + base contracts
  capture/             L1
  reconstruction/      L2 (depth)
  tracking/            L2 (pose)
  segmentation/        L3
  compositing/         L4
  storylink/           L4 (editorial mapping)
  orchestrator/        wiring + lifecycle
tests/                 pytest suite
docs/                  this documentation
prototypes/            throwaway MVP experiments
infra/                 hardware, docker
configs/               YAML configuration
scripts/               bootstrap and tooling
```

## Interfaces

Every layer package has the same shape:

| File | Contents |
|------|----------|
| `__init__.py` | re-exports the public names |
| `base.py` | one `abc.ABC` — the contract |
| `stub.py` | a class implementing it by raising `NotImplementedError` |

Adding a layer means adding those three files plus an entry in
`orchestrator/pipeline.py`.

## Rules we actually enforce

1. `ruff check`, `ruff format --check` and `mypy --strict` pass.
2. Files stay under ~200 lines; split before you sprawl.
3. Public behaviour changes need a test and a `CHANGELOG.md` entry.
4. Architectural changes need an ADR ([adr/README.md](adr/README.md)).
5. UTF-8 + LF everywhere (`.editorconfig`, `.gitattributes`,
   `pre-commit` `mixed-line-ending` hook all agree).
6. **Epistemic labelling in reports/benchmarks** (adopted from the
   2026-12-14 audit): mark every number `MEASURED` (came out of a
   tool), `DERIVED` (arithmetic from measured numbers) or `ARGUED`
   (judgement). "All statements are measured facts" is itself a claim
   that needs the label. Environment facts (driver, CUDA/cuDNN, package
   versions, clock state) belong in the artifact set next to the raw
   logs — a benchmark without its environment is not reproducible.
7. **Coverage ratchet**: the CI gate is `floor(measured − 1 p.p.)` and
   is never lowered; raising it when coverage grows is encouraged, not
   the other way round. Current: gate 80, measured 83 (CI simulation).
   The one skipped test (`test_missing_extras_raise_actionable_hint`)
   skips *by design* where `[ml]` extras exist — it asserts the error
   path of a bare environment.
8. **Measurement protocol v2** (pre-registered in
   [canon-test-checklist.md](canon-test-checklist.md), M3): gates are
   judged on p95 + dropped-rate, never on the average; n ≥ 600 measured
   frames with ≥ 60 warm-up; a reduced n must be labelled with its n.

> **Known mypy baseline:** `mypy src scripts --strict` reports 8 errors in 5
> older scripts that pre-date ADR-0009 (`stage_reconstruct.py`,
> `profile_pipeline.py`, `measure_depth_backends.py`, `export_depth_onnx.py`,
> `gen_tree.py`; `diagnose_camera.py` was rewritten as a thin CLI in the
> diagnostics pass and is clean). CI type-checks `src/` only and stays
> green. This is a **timeboxed debt, not an open-ended excuse**: a
> dedicated half-hour slot per pilot milestone clears or re-files it —
> never "fix it in the middle of an unrelated task".

## Autonomous-audit self-review (before pushing to main)

An agent-authored batch of commits gets one extra gate: re-read the full
`git diff` of the batch as a reviewer would (not the commit messages —
the diff), confirm every changed public behaviour has a test and a
CHANGELOG line, and confirm no file was touched that no task needed.
Tag the pre-audit state (`git tag audit-<date>-before <sha>`) so
"before/after" attribution never rests on prose hashes.

## Commands

```bash
make install   # editable install + hooks
make lint      # ruff + mypy
make fmt       # auto-fix
make test      # pytest
make docs      # mkdocs build --strict
make clean     # remove caches

# Coverage (the CI gate; measured, not guessed — see ci.yml):
pytest -q --cov=stageforge --cov-report=term-missing --cov-fail-under=80

# Nightly perf gate (also runs in CI via .github/workflows/perf.yml):
python scripts/profile_pipeline.py --frames 20 --budget-ms 33 --fail-over
```

The coverage gate is **80 %** because that is what the suite measures
with the `[dev]` extra only — the imports CI does not install (torch,
transformers, onnxruntime) are simulated locally by blocking them; the
ML-heavy tests skip there, exactly as they do on a bare runner.

## Performance probes

`scripts/` carries the measurement tooling behind the 33 ms frame
budget (decision gates in `docs/canon-test-checklist.md`):

| Script | What it measures |
|--------|------------------|
| `profile_pipeline.py` | per-stage latency of the full synthetic chain (`capture.read` … `sink.send`) against the budget; `--fail-over` for CI |
| `measure_depth_backends.py` | end-to-end depth latency per backend (transformers fp32/fp16, torch.compile, ONNX fp32/fp16 when exported) |
| `bench_depth_stages.py` | the same path split per stage (processor / transfer / forward / upsample / to_host / normalise) — the optimisation target as a measured fact |
| `export_depth_onnx.py` | ONNX export; `--fp16` is the M3 half-precision graph |
| `smoke_fp16_drift.py` | the R3-closing smoke: CUDA-EP assert + mini-timing **before the first `import torch`** (DLL-attribution order), then fp16 drift (primary raw max-abs vs the 0.0037 CPU baseline, tolerance 0.05) and a post-normalise depth-jump diagnostic |
| `gpu-bench-ortgpu.ps1` | orchestrates the whole smoke on one machine: stop the LLM server (:8090) → measure/bench → drift smoke → server restart + health-check, with a GPU clock/temperature sampler; artefacts land in `out/gpu-bench-<date>/` |

All of them need `.[ml]` (the bench scripts also `[onnx-gpu]` for the
ONNX rows) and one heavy GPU process at a time — stop any LLM server
before a run and start it again after. To re-run the smoke end-to-end
(the artefacts that close R3 and gate the tag), on a clean checkout run
the export first — the smoke presupposes the exported fp16 graph
(`models/depth_anything_v2_small_fp16.onnx`, gitignored; it needs the
HF weights of DAv2 Small):

```powershell
python scripts/export_depth_onnx.py --fp16
powershell -ExecutionPolicy Bypass -File scripts\gpu-bench-ortgpu.ps1
```

Machine-specific part: the script kills and restarts the local LLM
server on :8090 (`D:\llamAmpere\start-qwen4-iq3xxs.cmd`) — edit the
restart path if the provider differs. Before measuring, the script
asserts the GPU is idle — **no compute app reporting a numeric
`used_memory` above 100 MiB, and VRAM under threshold**; abort on a
dirty GPU ("killed :8090" is not "GPU free"). A bare
`--query-compute-apps` count is NOT the criterion: every GUI process on
a logged-in desktop (explorer, browsers, …) appears there with `[N/A]`
memory (DirectComposition contexts), so "zero apps" can never hold
(measured 2026-12-14: 13 desktop apps, 0 heavy, VRAM 829 MiB — idle).
The server restart runs in a `finally` block: an abort never leaves
:8090 dead (the first abort did — until a manual reboot). The smoke report must carry: pre-flight idle CONFIRMED,
**n/warmup per row** (Tier rows at the protocol's ≥ 600 / ≥ 60; the
stage bench's reduced n marked as such), the **excluded-backends list
with reasons** (torch.compile — ~27 min CUDA trace to a known
`InternalTorchDynamoError`, covered by the CPU canary; transformers
fp32 and CPU onnx rows — already MEASURED in the audit),
`session.get_providers()`, the DLL log (order + torch-in-modules), the
Tier verdict, raw-drift vs 0.0037, the post-normalise depth-jump,
clocks/temp, **GPU-idle pre-flight**, environment post, conservation.
Two comparability artefacts join the list: the **fixed-input hash
before and after the install** (`sha256` of the seed-4 924×518 frame —
equal means the 0.0037 CPU baseline and the GPU figure share one input;
unequal means the CPU baseline is recomputed in the new environment)
and the **numpy version before/after** (the ORT 1.31.1 wheel requires
`numpy>=1.21.6`, so the installed 2.5.3 must not move). The smoke also
logs the **cuDNN DLL names/majors** of both sides: torch cu124 ships
`cudnn64_9.dll` and the cu13-flavoured ORT extras ship cuDNN 9 under
the SAME name (cuDNN is suffixed by cuDNN-major, not CUDA-major) —
which is why the smoke runs the ORT side and the torch side in
**separate processes** exchanging `.npy` files: one process would bind
torch to whichever cuDNN `LoadLibrary` resolved first by base name.
Separate processes also make the ORT process's
`"torch" in sys.modules == False` a MEASURED fact at the EP assert.

For gate-grade numbers use protocol v2 (see rule 8 above and
`docs/canon-test-checklist.md` M3): `--frames 600 --warmup 60`, judge on
the printed p95/std columns, label any reduced n. The 20-frame defaults
are a smoke test.

**Smoke result 2026-12-14 (this machine, RTX 3080 Ti, driver 621.47;
artefacts: `docs/smoke-reports/2026-12-14/`)** — pre-flight idle
CONFIRMED; measure rows n=600/warmup=60: transformers fp16 p50 33.31 /
p95 36.34 ms, onnx (cuda) fp32 p95 71.25 ms, onnx fp16 p95 72.19 ms.
M3 stays **open** on the p95 component (fastest backend 36.34 > 33 ms);
the slot-overwrite/yield components belong to the rig run (no capture
loop in the smoke). Ladder step 1 (fp16 ONNX graph) is a measured LOSS
on the call line (72.19 vs 36.34 p95) — not adopted; step 2 (host-side
stage cuts) is next. ORT fallback: CUDA EP MEASURED (not Tier C), but
p95 72.19 ms is under Tier B's 66 ms on the gate protocol; the smoke's
mini-timing (n=15, warm GPU) p50 21.09 / p95 47.06 ms points at clock
ramp / harness overhead — attribution unresolved, recorded as such.
Drift **PASS**: raw max-abs 0.009100 vs baseline 0.0037 (tolerance
0.05), same fixed input (hash MATCH), normalised 0.00266 diagnostic,
post-normalise depth-jump 0.003793 diagnostic. EP attribution:
preload_dlls=True + torch/lib on PATH logged; ORT 1.31.1 (cu13 build)
logs `cublas*_13`/`cudart*_13` load failures yet registers the CUDA EP
and runs at GPU speed — it resolves working cuBLAS/cuDNN under the
cu12/cuDNN-9 names torch ships; "preload was what worked" stays
DERIVED (no isolated run with the PATH fix disabled). Clocks 210→1815
MHz, 46–61 °C — no throttling; the p95 spread is power-state ramp.

## Adding a test

```python
# tests/test_core_types.py
from stageforge.core.types import Frame


def test_frame_is_immutable() -> None:
    f = Frame(timestamp_us=0, width=1920, height=1080, data=None)
    assert f.timestamp_us == 0
```

## Debugging tips

- Set `STAGEFORGE_LOG_LEVEL=debug` to see per-layer timing.
- `STAGEFORGE_FAKE_INPUT=1` replaces cameras with a generated pattern,
  so the pipeline runs with no hardware.
- `scripts/gen_tree.py` regenerates the tree shown in the README.
