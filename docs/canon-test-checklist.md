# Canon test checklist

Phase 1 acceptance run on the delivered rig: **Canon 5D Mark IV + 5D Mark II
(Magic Lantern)** into two USB FHD capture cards, monocular depth, no SDI.

Everything here is read-only or a normal run — no code changes, no config
edits. Record every number before moving to the next step.

## 0. Before you touch the cameras

- [ ] `git status` clean, `main` up to date with `origin/main`.
- [ ] Local checks green (they are the baseline for "nothing regressed"):
      `ruff check .` · `ruff format --check .` · `mypy src --strict` ·
      `pytest -rs` (expect **147 passed, 1 skipped**).
- [ ] **No other GPU compute job is running** (benchmarks, image/video
      generation, probes): one heavy GPU process at a time. A competing CUDA
      job once turned a 17 s image into 294.5 s.
- [ ] Both cameras on **USB 3.0 ports, direct** (no unpowered hub); each on
      its own controller if the rig has one — two cards sharing one bus is
      the usual source of desync.
- [ ] 5D II: Magic Lantern running, clean 1620×1080 pillarbox expected;
      5D IV: clean 1920×1080. Both must show live image before any timing
      measurement (a frozen stream still returns frames).

## 1. Pre-test — cameras are visible and healthy

```powershell
python scripts/diagnose_camera.py                 # per-camera mode table, 5 s window
python scripts/diagnose_camera.py --stress        # 30 s window
```

Read-only: the pipeline request is unchanged and the capture layer is not
touched.

- [ ] Every index opens and negotiates the requested geometry (1920×1080).
- [ ] Rig identity lines match expectation:
      `5D IV detected (clean 1920×1080)` / `5D II detected (pillarbox …)`.
- [ ] Canny verdict says **live**, not frozen; no black-frame guard trip.
- [ ] Sample PNG written to `out/diag/` — eyeball it once (bars cropped,
      no rotation, no colour cast).
- [ ] Note per-mode read latency (a mode that blocks for seconds *is* the
      finding — write it down, do not retry past it).

## 2. Measurements (in this order)

### M1 — real fps and drop rate per camera

```powershell
python scripts/diagnose_camera.py --seconds 10
```

- [ ] Record: **measured fps per camera**, drops vs the stream's own
      cadence (30 fps), negotiated mode.

### M2 — camera-to-camera skew

```powershell
python scripts/diagnose_camera.py --dual
```

Both cameras are read on their own thread (a single thread would serialise
the blocking `read()` calls and destroy the skew being measured).

- [ ] Record **max arrival skew** and compare against `camera.max_skew`
      in `configs/dev.yaml` (currently **2** frames).

### M3 — depth inference on the *client* machine

```powershell
python scripts/measure_depth_backends.py --frames 600 --warmup 60
```

Protocol v2 (pre-registered 2026-12-14 after the audit): **n ≥ 600 measured
frames with ≥ 60 warm-up** — the 20-frame runs that produced the 2026-12-14
table are a smoke test, not a gate: at n=20, p95 is effectively the
second-largest sample and its confidence interval is huge. Where the script
cannot run 600 frames in reasonable time (CPU onnx rows at ~1 s each),
record the reduced n **and label it** — a number without its n is not a
measurement.

The 35.5 ms figure in `CHANGELOG.md` and the `precision: "fp16"` comment in
`configs/dev.yaml` were measured on a **GeForce RTX 3080 Ti** — the customer
rig is a different GPU, so re-measure here before trusting any budget claim.

- [x] Record the full distribution per backend (avg / p50 / p95 / p99 / std —
       the table prints them). — 2026-12-14: done, Result block at the end
       of this section.
- [ ] **Timing method is part of the gate:** the p95 figure is the
       *production call-line* with terminal synchronisation — exactly what
       `measure_depth_backends.py` times (the 31.83 ms of 2026-12-14). The
       stage bench's per-iteration total distribution is diagnostic only:
       per-stage host-sync timing inflated the stage sum ×1.47 against the
       call-line, so a stage-sum number must never be compared to the gate.
       — 2026-12-14: honoured (gate p95 from the call line, n=600; the
       stage bench marked diagnostic in the report).
- [ ] **Dropped-rate, operationally defined.** Two causes, two counters —
       never conflate them:
      - `slot_overwrites` (RunStats, threaded capture only): capture-side
        loss — the reader produced frames the consumer never took. This
        is the **throughput signal the gate judges**: the pipeline cannot
        keep up. Rate = `slot_overwrites / offered_captures`, where
        offered = frames the sources actually delivered (on the rig that
        is the real cadence, e.g. 29.97 fps — never the configured 30).
      - `dropped` (RunStats): latency-budget expiry — the frame reached a
        round but was too old to process. A policy/stall signal, reported
        alongside with its own denominator: `dropped / (processed +
        dropped)` (frames offered to the pipeline, dequeued).
      Sustained window: **60 s after a 10 s warmup, warmup excluded** —
      and the p95 latency statistic is computed **over the same window**,
      so the timing and drop figures describe one run, not two.
- [ ] **Window arithmetic, stated before measuring:** 60 s × 30 fps ≈
      1800 offered → 0.1 % = 1.8 frames, i.e. the gate is effectively
      "≤ 1 overwrite per minute" — the window boundary decides outcomes
      at this scale. Attribute every counter to the frame's t0
      (host-receipt), and finalize the accounting **after draining the
      in-flight frames** (≤ 2 frames, ~100 ms), not at the window edge.
      Conservation identity (asserted in `test_capture_multi.py`):
      `offered == slot_overwrites + taken + pending` — a plumbing error
      in any counter breaks it and would otherwise surface only on the rig.
- [ ] **`yield = processed / offered` is a mandatory M3 report field**
      (the run summary prints `yield_pct`). Blind spot of the
      slot-counter gate: a small latency budget expires everything at
      dequeue while overwrites ≈ 0 — the gate would pass on an empty
      output. Sanity threshold, pre-registered: **yield ≥ 99 %** over the
      sustained window; below it, investigate the budget policy before
      believing any p95. (Also: the p95 is computed over *surviving*
      frames — survivorship; yield is what exposes that.)
      **Consequence of a sanity fail (pre-registered):** yield < 99 %
      over the sustained window → **M3 is not closed**, even if p95 and
      the slot rate pass the gate. Investigate the latency-budget
      policy and the tail (what expired at dequeue, and why) before any
      verdict — a gate passed on a starved output is not a pass.
- [ ] **Decision gate (pre-registered, formula revised 2026-12-14 after
       the counter split):** the budget is met only when
       **p95 ≤ 33 ms AND slot_overwrites/offered < 0.1 % over the
       sustained window** — not the average. Rationale: at ~95 % frame
       utilisation the tail, not the mean, decides whether frames reach
       air; and after the split the throughput signal is the slot
       counter, while expiry indictments belong to the budget policy,
       not to the machine. If the gate fails, the
       optimisation ladder runs in order of cheapness, each step only after
       a *measured* win: (1) fp16 ONNX graph — `python scripts/export_depth_onnx.py
       --fp16`, one config switch (`backend: "onnx"`, needs onnxruntime-gpu);
       (2) host-side stage cuts — `bench_depth_stages.py` shows processor +
       normalise + to_host ≈ half the stage sum (CUDA-events instrumentation,
       not host-sync timing, before trusting the split); (3) stage
       pipelining (pre-process N+1 during forward N); (4) channels_last /
       CUDA graphs. If the rig comes in under the gate, do nothing.
- [x] **ONNX smoke criteria (pre-registered 2026-12-14, before measuring;
       executed 2026-12-14 — Result block at the end of this section):**
      **Pre-flight: the GPU idle assertion runs before Phase 1** —
      `nvidia-smi --query-compute-apps` empty and VRAM under threshold,
      abort on a dirty GPU. "Killed :8090" is not "GPU free": the
      measurement's cleanliness is MEASURED from the artefact, not
      DERIVED from the fact of a kill.
      The smoke runs **through `open_onnx_session`** (the measure/bench
      scripts do — so the hybrid guard and the DLL-preload path are
      covered by the smoke route, not just by unit tests), a session
      whose `get_providers()[0]` is `CUDAExecutionProvider`, 10–20
      inferences at 1920×1080. The log must record **actions and
      results**: preload_dlls called (+outcome), torch/lib added to PATH
      (+was-it-already-there), CUDA EP registered, final providers list —
      "preload was what worked" is DERIVED until proven by an isolated
      run with the PATH fix disabled. **Execution order is part of the
      attribution**: the EP assert and the mini-timing run *before* the
      first `import torch` in the process — and the smoke takes this to
      its structural end: the ORT side and the torch side run in
      **separate processes** (`.npy` hand-off under `out/`), because
      cuDNN DLL names carry the cuDNN-major, not the CUDA-major — torch
      cu124 and the cu13-flavoured ORT extras both ship
      `cudnn64_9.dll`, and `LoadLibrary` resolves by base name, so one
      process would bind torch to whichever cuDNN loaded first. The
      ORT process logs `"torch" in sys.modules == False` at the EP
      assert — MEASURED, not DERIVED. Verdict:
      **Tier A (drop-in fallback): p95 ≤ 33 ms. Tier B (degraded
      fallback): p95 ≤ 66 ms plus a documented degradation policy.
      Tier C (CPU EP or worse): R3 stays open** — a fallback that exists
      only on paper is not a fallback. Also re-check the fp16 graph drift
      **on the CUDA EP** against the fp32-torch reference. **Drift
      metric, named before measuring:** max absolute difference of the
      raw `predicted_depth` (unnormalised) — the same metric that
      produced the historical 0.0078 in `export_depth_onnx.py --fp16`
      — on the fixed input `test_onnx_fp16_graph_matches_fp32` uses
      (seed 4, 924×518 random BGR frame), reference = fp32 torch model
      on the same input, tolerance 0.05. Caveat: a per-map min-max
      normalisation (the production path) absorbs affine drift
      (gain/offset), so the raw metric is the shape-sensitive one and is
      the one consistent with `normalise_depth`; revisit if a
      metric-depth path is ever added. **Primary metric is raw max-abs —
      the single pre-registered figure**: tolerance 0.05 applies to the
      raw value, the normalised number is diagnostic-only in the report
      (no post-hoc metric selection). Dropped-rate is **N/A**
      in the smoke (no capture loop) — that field belongs to M3 on the rig.
      **CPU baseline re-measured 2026-12-14** (same metric, same fixed
      input): raw max-abs 0.0037 (normalised 0.0013), fp32 reference
      range [1.66, 4.52]. The historical 0.0078 came from the export
      script's own gradient input (1920×1080), a different input — both
      sit far under the 0.05 tolerance. The GPU-vs-torch figure must be
      compared against 0.0037, not 0.0078: same input, same metric.
      The **depth-jump diagnostic** (ONNX-GPU vs transformers-fp16, not
      in the gate) is computed on the slice the compositing sees —
      per-map min-max **post-normalise** — so an affine scale/offset
      difference cannot mask or exaggerate the jump; the raw figure is
      printed as context only.

#### Result — 2026-12-14, this machine (RTX 3080 Ti, driver 621.47)

Smoke executed via `scripts/gpu-bench-ortgpu.ps1` (artefacts:
`docs/smoke-reports/2026-12-14/`; environment post:
`G:\OUTPUT\stageforge-audit-2026-12-14\environment-post-2026-12-14.txt`).

- Pre-flight idle: **CONFIRMED** — after the criterion was revised the
  same day on a measured false negative: 13 desktop GUI apps were
  listed as compute apps with `[N/A]` memory while VRAM was 829 MiB
  (DirectComposition contexts; "apps == 0" can never hold on a
  logged-in desktop). Revised criterion: **no app with numeric
  `used_memory` > 100 MiB AND VRAM < 2000 MiB**. The first abort also
  left :8090 dead until a manual reboot — the restart now runs in a
  `finally` block, so no exit path leaves the provider down.
- Distribution (n=600, warmup=60, call line): transformers fp16 avg
  33.66 / p50 33.31 / **p95 36.34** / p99 39.03 / std 1.56 ms; onnx
  (cuda) fp32 p95 71.25 ms; onnx fp16 p95 72.19 ms (std 12–15 ms —
  bimodal; clocks 210→1815 MHz, 46–61 °C, no throttling: power-state
  ramp). Stage bench (diagnostic only, never gate-compared): onnx fp16
  stage-sum p95 36.38 ms.
- **Decision gate: M3 stays OPEN.** The p95 component fails on this
  machine (fastest backend 36.34 > 33 ms). The slot-overwrite/yield
  components are not measured here — no capture loop in the smoke;
  they belong to the rig run. Ladder step 1 (fp16 ONNX graph) is a
  **measured loss** on the call line (72.19 vs 36.34 p95) — not
  adopted, per "each step only after a measured win"; step 2
  (host-side stage cuts, CUDA-events instrumentation) is next.
- ORT fallback Tier: CUDA EP **MEASURED** (providers[0] = CUDA, device
  cuda, GPU-speed inference — not Tier C), but p95 72.19 ms is under
  Tier B's 66 ms on the gate protocol. The mini-timing (n=15, warm
  GPU, random input) p50 21.09 / p95 47.06 ms suggests the gap is
  partly clock ramp / per-iteration harness overhead — attribution
  **unresolved**, recorded as such (the protocols differ in n, input
  and warm-up; "a number without its n is not a measurement").
- Drift: **PASS** — raw max-abs **0.009100** vs baseline 0.0037
  (tolerance 0.05), fixed-input hash MATCH (numpy unmoved at 2.5.3),
  fp32 reference range [1.6561, 4.5197] = the pre-registered [1.66,
  4.52]. Normalised 0.00266 (diagnostic); post-normalise depth-jump
  ONNX-GPU vs transformers-fp16: 0.003793 (diagnostic; raw context
  0.011719).
- EP attribution: `preload_dlls=True torch_lib_on_path=True` logged;
  ORT 1.31.1 (cu13 build) logs `cublasLt64_13 / cublas64_13 /
  cudart64_13` load failures, yet the CUDA EP registers and runs at
  GPU speed — working cuBLAS/cuDNN resolve under the names torch
  ships (cu12 + cuDNN-9). "Preload was what worked" remains
  **DERIVED** (no isolated run with the PATH fix disabled).
  `"torch" in sys.modules` at the EP assert: **False — MEASURED**
  (separate-process design).

### M4 — per-stage budget profile

```powershell
python scripts/profile_pipeline.py --config configs/dev.yaml --frames 100
```

Prints `capture.read`, `depth.predict`, `segment`, `assets_for_topic`,
`composite`, `sink.send` and a `TOTAL` against the **33 ms** budget
(synthetic frame — the real-camera capture cost is measured in M1/M5, not
here).

- [ ] Record the whole table. Known blind spot: **file-sink PNG encoding and
      debug logging are outside the table** (a real-camera run once showed a
      ~237 ms residual beyond the named stages) — if M5's latency is far
      above M4's total, that residual is where to look first.

### M5 — end-to-end run

```powershell
python -m stageforge.orchestrator --config configs/dev.yaml --record-raw --frames 300 2> out\canon_run.log
```

`--record-raw` writes every Nth **pre-crop** frame plus a merged
`manifest.json` (per camera: `fps_reported`/`fps_actual`; per frame:
`timestamp_us`/`frame_id`/`resolution`/`file`) — keep it for any post-mortem.

The last line of stdout is the run summary:

```
mode=… total_frames=300 avg_latency_ms=… fps=… desyncs=… dropped=…
```

- [ ] Record `avg_latency_ms`, `fps`, `desyncs`, `dropped`,
      `slot_overwrites` verbatim, and keep `out/canon_run.log`.
- [ ] **Dropped-rate < 0.1 % sustained** is part of the M3 gate (see
       above): `dropped / (processed + dropped)`; `slot_overwrites`
       reported alongside (capture-side cause, judged separately).
- [ ] **Per-frame timestamps into the raw log** (capture→sink), not only
       summary tables: the manifest carries the capture-side
       `timestamp_us`; extend the run log (or the manifest) with the
       sink-side time per frame. **t0 is the host-receipt moment** —
       `time.monotonic()`/`perf_counter` at capture delivery, never the
       sensor timestamp — otherwise Phase 2's glass-to-glass measurement
       has no comparable base. This is the precondition for the future
       metrics endpoint being "transport over data already collected" —
       without it, the first rig run would have to be repeated to get
       per-frame data.

!!! note "Logging verbosity: env var yes, config key no"
    `logging: {level: …}` exists in `configs/dev.yaml` but is **not read
    by the pipeline** (proposed, not implemented). `STAGEFORGE_LOG_LEVEL`
    (env) *is* read since the 2026-12-14 audit — unknown values warn and
    keep the current level. With loguru 0.7.3 installed, DEBUG lines go to
    stderr regardless; redirect stderr to a file (`2> …`) as above so the
    summary stays readable; do not add a config key expecting it to do
    something.

## 3. Success criteria (Phase 1 / P01–P02)

| # | Criterion | Source | Pass |
|---|-----------|--------|------|
| 1 | **≥ 25 fps sustained** over the 300-frame run | roadmap Phase 1 (last open box) | ☐ |
| 2 | **end-to-end latency ≤ 4 frames** (`avg_latency_ms` ≤ 133 ms at 30 fps) | P02 | ☐ |
| 3 | **`desyncs = 0`** with `max_skew: 2` | P01/P02 config | ☐ |
| 4 | `depth.predict` **≤ 33 ms** on this machine | 33 ms budget gate | ☐ |
| 5 | Both cameras identified and **live**, no drops above the stream cadence | M1 | ☐ |

## 4. If we do not fit

Do **not** tune blindly — record the exact numbers first:

- [ ] Full per-stage table from M4 (which stage blew the budget).
- [ ] `capture.read` from M1/M5 (device pacing vs pipeline cost).
- [ ] Drop rate and skew from M1/M2.
- [ ] `avg_latency_ms`, `fps`, `desyncs` from M5 and the stderr log.
- [ ] `out/raw_frames/manifest.json` if a frame looks wrong.

Likely fixes, in the order they should be attempted (each needs an explicit
go-ahead, they are code changes):

1. **Async capture queue** (reader thread + `threading.Queue`) only if
   `capture.read` dominates — it hides device pacing; without measurements it
   is guesswork.
2. **fp16 ONNX + GPU upsample** only if criterion 4 fails on this machine.
3. Cheaper encode / `logging` level for runs only if the residual outside the
   stage table dominates.

## 5. Traps already paid for

- Never read both cameras from **one thread** — blocking `read()` serialises
  them and the skew you measure is an artefact.
- A silent second camera ends the dual wrapper's run; the single-device
  variant is `configs/dev_single.yaml`.
- `depth` fp16 requires CUDA — on CPU it raises
  `fp16 requires CUDA; use fp32 on CPU` instead of failing deep in `half()`.
- `diagnose_camera.py` is read-only: an unsupported mode blocking for seconds
  is a *finding*, not something to retry past.
- Keep the run order: cameras (§1) → numbers (§2) → verdict (§3) → only then
  any code change (§4).
