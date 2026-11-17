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
python scripts/measure_depth_backends.py --frames 20 --warmup 5
```

The 35.5 ms figure in `CHANGELOG.md` and the `precision: "fp16"` comment in
`configs/dev.yaml` were measured on a **GeForce RTX 3080 Ti** — the customer
rig is a different GPU, so re-measure here before trusting any budget claim.

- [ ] Record ms per backend that the machine can run (fp16 / fp32 / onnx).
- [ ] **Decision gate:** if `depth.predict` on this machine is also
      **> 33 ms**, switch to the planned optimisation — fp16 ONNX export
      (`python scripts/export_depth_onnx.py`) plus moving the bicubic
      upsample onto the GPU path. Both are *proposed, not implemented*
      (see `CHANGELOG.md`); if the rig comes in ≤ 33 ms, do nothing.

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
mode=… total_frames=300 avg_latency_ms=… fps=… desyncs=…
```

- [ ] Record `avg_latency_ms`, `fps`, `desyncs` verbatim, and keep
      `out/canon_run.log`.

!!! note "Logging verbosity is not configurable yet"
    `logging: {level: …}` exists in `configs/dev.yaml` but is **not read
    by the pipeline** (proposed, not implemented) — with loguru 0.7.3
    installed, DEBUG lines go to stderr regardless. Redirect stderr to a
    file (`2> …`) as above so the summary stays readable; do not add a
    config key expecting it to do something.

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
