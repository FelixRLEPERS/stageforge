# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **MVP implementation in `src/stageforge/`**, replacing the stubs while
  keeping every existing interface and test intact:
  - `capture`: `UsbCameraSource` (UVC + cached pillarbox autocrop),
    `SyntheticCameraSource` (hardware-free dry runs), `MultiCameraSource`
    (frame-id alignment + desync counter), `crop.py` bar detection.
  - `reconstruction`: `MonocularDepthProvider` (Depth Anything V2 Small
    via `transformers`, relative depth in `[0, 1]`),
    `SyntheticDepthProvider` radial ramp.
  - `segmentation`: `DepthAlphaSegmenter` (percentile stretch + optional
    morphology), `metric.py` for the future depth-sensor pilot.
  - `compositing`: `Simple2DCompositor` + `assets.py` loader/placeholders
    (no external render bridge required).
  - `output`: `FileOutputSink`, `NDIOutputSink` (degrades to a counted
    no-op when `ndi-python` is absent), `NullOutputSink`.
  - `storylink`: `YamlStoryLink` resolving `configs/storylink.yaml`.
  - `orchestrator`: `builder.py` layer factory, `StageForgePipeline`
    with per-frame latency and run summary, `--frames` / `--dry-run`
    CLI flags. The scaffold `Pipeline` class is kept untouched so
    `tests/test_pipeline.py` still passes.
- Optional extras in `pyproject.toml`: `ml` (torch, torchvision,
  transformers, timm) and `ndi` (ndi-python).
- **Godot render layer** (ADR-0004, replaces the UE5 concept):
  `godot/` scaffold — 1920x1080 transparent SubViewport, vendored
  `godot-ndi` addon (NDI source `StageForge_Godot`), `receiver.gd`
  consuming the stream, headless smoke asserts (fps ≥ 25);
  `blender/` — `export_for_godot.py` glTF 2.0 export + MCP bridge;
  `output.GodotOutputSink` (`output.mode: "godot"`, file-backed RGBA
  buffer with seqlock); OpenCode MCP servers `godot` and `blender`.
  Headless smoke measured 30.6 fps on an *empty* scene (1920x1080,
  transparent_bg) — real scenes with AR models and lighting need a
  separate measurement at pilot stage.
- **ColorChecker calibration package** (ADR-0005): `src/stageforge/calibration/`
  — reference values for the 24-patch chart + synthetic generator,
  Canny/quad patch detection with a manual `--rect` fallback,
  least-squares **3x3 CCM** (numpy only, no scipy), `.ccm`/`.cube`
  writers, frame application (CCM / trilinear cube / EV offset) and a
  config-gated calibrator compiled by `builder.py` and applied in the
  run loop before depth estimation. `scripts/calibrate.py` CLI
  (`--capture` / `--build` / `--test-frame` / `--grey`), two empty
  per-lens profile templates (50 mm, 40 mm) and `calibration/README.md`
  one-time procedure. `calibration.enabled: false` by default (identity);
  captures, `*.ccm` and `*.cube` are gitignored.
- ADR 0002 (`monocular-depth-contract`) and ADR 0003
  (`pull-based-capture-contract`), both indexed in `docs/adr/README.md`
  and `mkdocs.yml`.
- Tests: `test_capture_autocrop`, `test_reconstruction_monocular`
  (skips without the `[ml]` extra), `test_segmentation_depth_alpha`,
  `test_pipeline_e2e_synthetic`.
- `stageforge.core.log` — prefers `loguru`, falls back to stdlib
  `logging`, so the package imports in a bare environment.
- `RelativeDepthFrame` in `core/types.py` and `SyntheticDepthProvider`
  in `reconstruction/synthetic.py`.
- **ONNX depth backend (scenario D of the incremental perf pass)**:
  `MonocularDepthProvider(backend=...)` accepts `"transformers"`
  (default, previous behaviour) or `"onnx"`, wired through `builder.py`
  as `reconstruction.monocular.backend` (optional `onnx_path` too);
  `scripts/export_depth_onnx.py` exports the checkpoint (opset 17,
  dynamic batch/H/W axes, `model.eval()` **before** export, values
  normalised through `processor()` exactly as inference does);
  `scripts/measure_depth_backends.py` benchmarks every backend the
  current machine can run (backend runners split into the sibling
  `scripts/_depth_backends.py` so both files stay < 200 lines). New
  extras `onnx` / `onnx-gpu` and a mypy override for `onnxruntime`
  (no stubs).
- `reconstruction/onnx_support.py` — `open_onnx_session()`, the single
  place a session is created (provider and benchmark share it), plus
  `enable_bundled_cuda_dlls` (why that exists: see Fixed).
- `reconstruction/depth_norm.py` — `normalise_depth`, moved out of
  `monocular.py`; still re-exported from `monocular` and the package
  root, so no import site changed.
- `configs/dev_single.yaml` — single-camera variant of `dev.yaml` for
  benches where only the index-1 UVC device delivers frames (the
  two-camera wrapper ends the run on the silent one).
- Tests: `test_calibration_reference`, `test_calibration_apply`,
  `test_calibration_build_lut`, `test_calibration_detect`,
  `test_calibration_profiles` (all on synthetic chart data — no
  physical ColorChecker needed in CI).
- Tests: `test_onnx_output_shape`, `test_onnx_backend_matches_transformers`
  (≤ 5 % of range), `test_onnx_missing_model_points_at_export_script`,
  `test_unknown_backend_is_rejected`.
- **Level A — 3D studio import pipeline** (ADR-0009, supersedes ADR-0006
  for occlusion): `scripts/import_studio_reconstruction.py` converts an
  offline Blender reconstruction (mesh + `cameras.json`) into
  `godot/assets/studio/` (`studio_mesh.glb` + per-camera
  position/quaternion/FOV), with `--scale-ref` for scene scale and
  Blender→Godot Z-up→Y-up conversion; `godot/studio_3d_loader.gd` a
  `Node3D` loader that instantiates the mesh and spawns `Marker3D`/`Camera3D`
  per camera. New `reconstruction` extra (`trimesh` only — no `scipy`,
  no `pygltflib`); tests `test_import_reconstruction` (4).
- **Raw-frame recording for offline debugging**: new `debug` config
  section (`record_raw`, `raw_dir`, `raw_format`, `raw_every_n`) plus a
  `--record-raw` CLI flag — every Nth *pre-crop* frame is written to
  `out/raw_frames/cam{index}_frame{ID}.{png|jpg}` next to a merged
  `manifest.json` (per camera `name`/`fps_reported`/`fps_actual`, per
  frame `timestamp_us`/`frame_id`/`resolution`/`file`). Implemented in
  the new `capture/record.py` (`RawFrameRecorder`), wired through
  `build_capture(..., debug_cfg)` into both `UsbCameraSource` and
  `SyntheticCameraSource`; off by default, best-effort writes that never
  stop the pipeline. Tests: `test_capture_record_raw` (5).
- **Extended camera diagnostics for test day**: new `capture/diag.py`
  with `probe_modes()` (candidate-mode table: negotiated geometry +
  read latency per mode, where an unsupported mode blocking for seconds
  *is* the finding), `measure()` (streaming window with **measured**
  fps, drop counting vs the stream's own cadence, Canny-based
  live/frozen verdict, sample PNG in `out/diag/`, rig identity
  heuristic) and `identify()` (`5D II detected (pillarbox …)` /
  `5D IV detected (clean 1920×1080)` / black-frame guard).
  `scripts/diagnose_camera.py` rewritten as a thin CLI over it
  (`--seconds`, `--stress` for a 30 s window) printing a per-camera
  mode table, stream report and a closing summary. Read-only: the
  pipeline request is unchanged and the capture layer is untouched.
  Tests: `test_capture_diag` (12).
- **Dual-camera sync diagnostic (`--dual`)**: new `capture/diag_sync.py`
  reads both capture indices concurrently, each on its own thread (a
  single thread would serialise the two blocking `read()` calls and
  destroy the skew being measured), stamps every frame's arrival with
  `time.monotonic()` and matches stamps across cameras with a
  nearest-neighbour search run in both directions. `--dual` prints
  `cam0: N frames, avg interval X ms, drops N`, `max skew: N ms` and
  `recommendation: genlock unavailable, use software sync` (default
  30 s window, `--seconds` overrides); a missing or silent camera
  degrades to `only 1 camera found, dual skipped` / `no cameras found`
  instead of a guess. Measurement only — per p02 the desync is
  measured, never corrected. Tests: `test_capture_diag_sync` (6).
- **Quick one-shot calibration (`--quick`)**: new
  `calibration/quick.py` (`quick_calibrate`) does in one call what
  capture -> build -> grey took three: a ColorChecker in frame is
  detected, fitted to a 3x3 CCM written beside the profile (with
  `lut_path` updated), and the fit residual reported as a percentage
  of the full sRGB scale — anything above `RESIDUAL_WARN_PCT` (5%) is
  flagged as "chart not flat or clipped". With no chart it falls back
  to the centre 18% grey card (EV trim only, with an explicit warning
  that no matrix was fitted). `scripts/calibrate.py` gains `--quick`,
  `--output` (alias of `--profile`), `--camera-name` and a
  `_grab(camera, warmup=5)` helper so `--quick --camera 0` grabs the
  frame itself after auto-exposure settles (now also used by
  `--capture`). Tests: `test_calibration_quick` (6).
- **Latency budget enforcement** (`pipeline.latency_budget_frames`,
  default 4 ≈ 133 ms at 30 fps; 0 or negative disables): a frame older
  than the budget is dropped and counted in `RunStats.dropped` instead
  of reaching air, and the run report line gained `dropped=N`.
- **Threaded multi-camera capture** (`camera.threaded`, library default
  false, `configs/dev.yaml` turns it on): each source gets its own
  reader thread feeding a latest-wins slot, so a slow blocking
  `capture.read` no longer serialises with depth/composite; `close()`
  is idempotent. This is the "latest frame wins" reader of the async
  queue proposal, implemented ahead of the Canon measurements.
- **fp16 ONNX depth export**: `scripts/export_depth_onnx.py --fp16`
  exports half-precision weights with the fp32→fp16 cast traced inside
  the graph (round-trip drift 0.0078 against the fp32 torch reference,
  tolerance 0.05). The provider casts the batch to whatever input type
  the session declares and normalises fp16 outputs before the resize,
  so the graph drops in through the existing `backend` / `onnx_path`
  keys — the M3 optimisation is one config switch away. New
  `scripts/bench_depth_stages.py` times every stage of the depth path
  (processor / transfer / forward / upsample / to_host / normalise)
  separately, so the optimisation target is a measured fact.
- **Story-link asset caching**: per-topic assets load once per run
  instead of once per frame.
- **Environment support that the docs already promised**:
  `STAGEFORGE_CONFIG` (config path when `--config` is absent),
  `STAGEFORGE_LOG_LEVEL` (validated — an unknown value warns and keeps
  the current level, never kills the run) and `STAGEFORGE_FAKE_INPUT=1`
  (same effect as `--dry-run`). Previously documented in
  `docs/09-configuration.md` / `10-development.md` but read by no code.
- Tests: `test_pipeline_latency`, `test_capture_multi`,
  `test_orchestrator_main` (CLI contract incl. the env vars),
  `test_ndi_sink` (fake `NDIlib`), `test_onnx_fp16_graph_matches_fp32`
  (CPU execution providers — no GPU needed).
- **Nightly perf gate** (`.github/workflows/perf.yml`):
  `profile_pipeline.py` gained `--budget-ms` / `--fail-over`; the
  workflow runs it nightly with a 150 ms default (GitHub runners are
  slower than the customer's RTX box — retune with the
  `PERF_BUDGET_MS` repository variable) and uploads the profile table
  as an artifact on every run.
- **Audit follow-ups (2026-12-14 review)**:
  - `pipeline.latency_budget_ms` — fps-independent primary budget key
    (the frames key converts through `camera.fps` and silently changed
    meaning at 60 fps); tests cover precedence, fps-independence and
    the off switch.
  - M3 gate **pre-registered** in `docs/canon-test-checklist.md`:
    p95 ≤ 33 ms AND dropped < 0.1 % sustained, protocol v2 (n ≥ 600,
    warmup ≥ 60), optimisation ladder in order of cheapness. Bench
    tables now print p50/p95/p99/std and the stage bench prints the
    per-iteration total distribution — the average is no longer the
    number a gate can hide behind.
  - `onnx_providers` parameter (`MonocularDepthProvider` /
    `open_onnx_session`): tests pin `CPUExecutionProvider` so an
    onnxruntime-gpu install can never drag a CUDA context into pytest
    next to a running LLM server; production keeps CUDA-when-available.
  - `torch.compile` canary (`tests/test_torch_compile_canary.py`):
    xfail while transformers 5.x Dynamo is broken, XPASS when upstream
    fixes it — "deferred" cannot silently become "forgotten".
  - Doc-promise contract test (`tests/test_doc_env_promises.py`): every
    `STAGEFORGE_*` variable promised in docs 09/10 must exist in
    `src/` or `godot/` — the CONFIG/LOG_LEVEL/FAKE_INPUT drift class
    cannot return silently.
  - `docs/10`: epistemic labelling (MEASURED/DERIVED/ARGUED), coverage
    ratchet rule, mypy-debt timebox, autonomous-audit self-review
    checklist.
- **Audit review follow-ups (same day, second pass)**:
  - **Drop causes separated**: `_LatestSlot.overwrites` counts
    capture-side loss (frames replaced before the consumer took them);
    `RunStats.slot_overwrites` reports it next to the latency-budget
    `dropped`. The M3 gate now judges the two rates separately with an
    operational definition (denominator = offered frames, 60 s sustained
    window after a 10 s warmup). Tests: overwrite counting under a fast
    producer, zero in direct mode.
  - **Timing method is part of the M3 gate** (checklist): p95 ≤ 33 ms is
    the production call-line with terminal sync; stage-sum distributions
    are diagnostic only (×1.47 host-sync inflation).
  - **ONNX smoke tiers pre-registered before measuring**: Tier A
    drop-in (p95 ≤ 33 ms), Tier B degraded (≤ 66 ms + documented policy),
    Tier C = R3 stays open; fp16 drift re-checked on the CUDA EP.
  - Canary is now `xfail(strict=True)` — the upstream Dynamo fix must
    break CI and force the marker's removal, not pass silently as XPASS.
  - **Fail-loud ONNX CPU fallback**: when the auto provider path lands
    on CPU (measured ×26 slower), the provider logs an ERROR naming the
    cause and the fix; an explicitly pinned CPU (tests) stays quiet.
  - `pyproject.toml` documents the `onnx` / `onnx-gpu` extras conflict
    (both install one module; installing both yields a silent hybrid —
    the dev box's exact state, found 2026-12-14).
  - `camera.fps` contract for the frames-key budget: source is always
    the config key, default/fallback 30 when absent or 0, continuous
    division (no rounding step); edge test added.
  - Doc-promise contract test extended to the reverse direction: every
    `STAGEFORGE_*` the code reads must be documented somewhere.
  - M5 checklist requires per-frame capture→sink timestamps in the raw
    log — precondition for the future metrics endpoint.
- **Audit review, third pass (pre-session fixes)**:
  - **M3 gate formula revised after the counter split**: the gate is
    `p95 ≤ 33 ms AND slot_overwrites/offered < 0.1 %` (throughput
    signal); latency-budget expiry is reported with its own denominator
    `dropped / (processed + dropped)`. Timing p95 and drop rates share
    one 60 s sustained window (10 s warmup excluded); the rig
    denominator is the real capture cadence (29.97 ≠ 30), not the
    configured fps.
  - **Hybrid-ORT guard** (`check_ort_install` in `onnx_support.py`):
    both `onnxruntime` and `onnxruntime-gpu` dist-info present →
    RuntimeError with the reinstall protocol. pip cannot prevent this
    (extras are additive) and `pip check` cannot see it (names differ);
    the dev box's measured state proves the trap. Tests: both / one /
    neither.
  - **DLL resolution lives in the production backend**, not only the
    smoke: `open_onnx_session` tries `onnxruntime.preload_dlls()` (ORT
    ≥ 1.21) when the CUDA EP is selected, keeps the torch/lib PATH fix,
    and logs which mechanisms are active.
  - **`RunStats.onnx_cpu_fallback`** (+ `MonocularDepthProvider.cpu_fallback`,
    report field `onnx_cpu_fallback=1`): Tier C of the smoke gate is
    detected by machine, not by reading logs. Tests cover flag plumbing
    and the default-false path.
  - **Drift metric named in the smoke pre-registration**: max abs
    difference of min-max normalised [0,1] maps, same fixed input as
    `test_onnx_fp16_graph_matches_fp32` (seed 4, 924×518), tolerance
    0.05 — CPU and GPU numbers comparable by construction.
  - **Nightly full-env canary job** (`perf.yml`): the main CI installs
    `[dev]` only, so the strict-xfail tripwire would never fire there;
    the canary now runs nightly with `[dev,ml]` (CPU torch is enough —
    the test exercises the Dynamo trace, not CUDA kernels).
  - M5: per-frame t0 is the **host-receipt** moment (monotonic), never
    the sensor timestamp — Phase 2's glass-to-glass needs the base.
- **Audit review, fourth pass (pre-push)**:
  - **Conservation identity** for the M3 accounting: `_LatestSlot` now
    counts `puts`/`taken` alongside `overwrites`;
    `offered_captures == slot_overwrites + taken + pending` is asserted
    in `test_capture_multi.py` — a plumbing error in any counter breaks
    it instead of surfacing only on the rig, where the gate threshold
    (0.1 % of ~1800 offered frames ≈ 1.8 frames per minute) is decided
    by exactly these counts. Window arithmetic stated in the checklist:
    attribute by frame t0, finalize after draining in-flight frames.
  - **`yield_pct = processed/offered`** is a mandatory M3 report field
    (run summary prints it) with a pre-registered sanity threshold of
    ≥ 99 %: closes the slot-counter gate's blind spot (tiny latency
    budget → everything expires at dequeue, overwrites ≈ 0, gate passes
    on an empty output) and exposes p95 survivorship.
  - **Canary CPU-equivalence MEASURED**: with `CUDA_VISIBLE_DEVICES=''`
    the trace raises the identical `InternalTorchDynamoError`
    (`torch.compiler.is_exporting` AttributeError) in ~1 s instead of
    the ~27 min the CUDA path needs. The test pins CPU (fast on dev
    machines, same failure class nightly) and pins
    `raises=InternalTorchDynamoError` — a *different* Dynamo failure
    must not silently satisfy the marker.
  - **fp16 drift baseline re-measured on the named metric** (raw max
    abs vs fp32 torch, fixed seed-4 924×518 input): CPU 0.0037
    (normalised 0.0013). The historical 0.0078 was the export script's
    own gradient input — the GPU figure is compared against 0.0037.
    Drift caveat recorded: per-map min-max absorbs affine drift, the
    raw metric is the shape-sensitive one.
  - **Hybrid-hint protocol extended**: orphan cleanup must remove
    `onnxruntime*.dist-info` too, or the guard fires a false hybrid
    after a reinstall.
  - Smoke script gains a GPU clock/temperature sampler (the baseline
    run recorded none — p95 regressions could not be attributed to
    thermal states) and a pre-registered drift re-check step that goes
    through `open_onnx_session` and asserts `get_providers()[0]`.
- **Audit review, fifth pass (final pre-push)**:
  - **Canary pins the bug, not just the class**: the body asserts the
    exception message carries `is_exporting` before `pytest.xfail()` —
    `InternalTorchDynamoError` is a wide wrapper, and a *different*
    Dynamo bug of the same class now fails the test instead of keeping
    the marker green (an AssertionError is not in `raises=`).
  - **Drift: one primary metric** — raw max-abs; tolerance 0.05 applies
    to it, the normalised figure is diagnostic-only in the report (no
    post-hoc metric selection).
  - **yield sanity has a consequence**: < 99 % over the sustained
    window → M3 is not closed even if p95 and the slot rate pass;
    investigate the budget policy and the tail first.
  - **RunStats/capture composition test**: threaded two-camera chain,
    `offered == overwrites + taken + pending` plus
    `processed + dropped + slot_overwrites <= offered` — a mis-wired
    counter breaks here, not only on the rig.
  - Smoke diagnostic (not in the gate): ONNX-GPU vs transformers-fp16
    raw max-abs on the same input — the "depth jump" a backend
    config-switch would introduce. **Computed post-normalise** (the
    slice compositing sees): an affine difference cannot mask or
    exaggerate the jump; raw printed as context only.
  - **Smoke execution order is part of attribution**: the EP assert and
    mini-timing run before the first `import torch` in the process —
    otherwise torch loads the CUDA/cuDNN DLLs first and the assert
    passes regardless of `preload_dlls`, leaving "which mechanism
    worked" DERIVED. MEASURED causality would need an isolated
    subprocess (no torch, no PATH fix); the smoke requires the order.
    Phase 1 logs `"torch" in sys.modules` at the EP assert, so
    "EP registered before torch" is MEASURED from the artefact.
  - **Smoke tooling versioned in the repo**: `scripts/smoke_fp16_drift.py`
    + `scripts/gpu-bench-ortgpu.ps1` (were `%TEMP%` one-offs — a gate
    artefact you cannot re-run from the tag breaks the reproducibility
    discipline the bundle/inventory exist for). docs/10 documents the
    re-run command and the required smoke-report fields.
  - Key-precedence third case pinned by test: neither budget key
    configured → the 4-frame default applies (was comment-only).
    Ages injected synthetically via frame timestamps with wide margins
    (no sleeps), so the test cannot flip under CI load.
  - **Pre-flight GPU-idle assertion** in `gpu-bench-ortgpu.ps1` before
    Phase 1: `nvidia-smi --query-compute-apps` empty + VRAM under
    threshold, abort on a dirty GPU — "killed :8090" is not "GPU free";
    the measurement's cleanliness is MEASURED from the artefact, not
    DERIVED from the kill. The universal guard (nvidia-smi) is separate
    from the machine-specific kill/restart.
  - Smoke re-run documented with its presuppose: clean checkout runs
    `export_depth_onnx.py --fp16` first (`models/` is gitignored), so
    the smoke is re-runnable from the tag.
  - **Smoke split into separate processes** (`smoke_fp16_drift.py`
    phases torch → ort → compare, `.npy` hand-off under `out/`):
    cuDNN DLL names carry the cuDNN-major, not the CUDA-major — torch
    cu124 and the cu13-flavoured ORT 1.31.1 extras (PyPI has no cu12
    variant of 1.31.1; the wheel ships zero CUDA DLLs) both ship
    `cudnn64_9.dll`, and `LoadLibrary` resolves by base name, so a
    single process would bind torch to whichever cuDNN loaded first.
    Separate processes make the collision structurally impossible and
    turn the ORT process's `"torch" in sys.modules == False` at the EP
    assert into a MEASURED fact. The fixed input is a frozen `.npy`
    fixture, so the numpy version cannot move the input stream; the
    input hash before/after the install stays a report artefact.
  - **Coverage ratchet re-measured and raised**: CI-sim (ML imports
    blocked) covers 82.5 % after the iterations (was 83 %) — new code
    added lines the blocked environment cannot reach. Gate moves
    `--cov-fail-under` 80 -> 81 = floor(measured - 1), per the ratchet
    rule (never lowered).
  - **ORT reinstall per protocol** (2026-12-14): both hybrid dists
    uninstalled, the empty `onnxruntime` namespace-package orphan
    removed from the USER site-packages (the system-site glob missed
    it — check both), offline install from the wheelhouse, single
    dist confirmed, numpy unmoved at 2.5.3, `get_available_providers()`
    now lists CUDAExecutionProvider.
  - **`measure_depth_backends.py --only <substring>`** (repeatable;
    default = every row, audit reproduction unchanged): the ORT smoke
    passes a subset — transformers fp16 + onnx rows at the protocol's
    n ≥ 600 / warmup ≥ 60 — and excludes torch.compile (CUDA trace
    costs ~27 min to a known `InternalTorchDynamoError`; the CPU canary
    covers the upstream retest, and paying it would preheat the GPU
    before the ORT timings), transformers fp32 and CPU onnx rows
    (already MEASURED in the audit). Exclusions and reasons are a
    required smoke-report field. The filter runs before any factory is
    built, so excluded rows cost nothing.
  - **GPU smoke run + verdicts** (2026-12-14, artefacts
    `docs/smoke-reports/2026-12-14/`): pre-flight idle CONFIRMED after
    the criterion was revised on a measured false negative (desktop GUI
    apps appear in `--query-compute-apps` with `[N/A]` memory — "zero
    apps" can never hold on a logged-in desktop); revised criterion:
    no app with numeric `used_memory` > 100 MiB AND VRAM < 2000 MiB.
    The LLM restart moved to a `finally` block, so no exit path leaves
    the provider dead (the first abort did — until a manual reboot).
    Measure rows n=600/warmup=60: transformers fp16 p95 36.34 ms, onnx
    (cuda) p95 71.25 / 72.19 ms — **M3 stays OPEN** (p95 component
    fails; ladder step 1, the fp16 ONNX graph, is a measured LOSS on
    the call line and was not adopted). ORT fallback: CUDA EP
    MEASURED (not Tier C) but under Tier B on the gate protocol;
    mini-timing (n=15) points at clock ramp — attribution unresolved.
    Drift **PASS** (raw max-abs 0.009100 <= 0.05 vs baseline 0.0037,
    input hash MATCH). `"torch" in sys.modules` at the EP assert:
    False — MEASURED (separate-process design).

### Proposed — waiting for Canon measurements (not implemented)

- **Async camera queue** (opt-in via `camera.async_capture: true`) —
  proposed, waiting for M1/M5 measurements in
  `docs/canon-test-checklist.md` on the Canon rig. If `capture.read`
  ≈ 33 ms on real hardware, the queue is unnecessary; if it is back at
  ≈ 1000 ms (the bench device delivered ~1 fps), implement it as a
  wrapper `AsyncCameraSource` with a "latest frame wins" policy,
  `frame_id`/`timestamp_us` stamped by the reader thread. Note:
  `camera.threaded` (Added above) already ships the latest-wins reader
  — what remains to decide on the rig is whether threaded reads are
  enough or the full async wrapper with stamped frames is needed.
- **Depth fp16: 35.5 ms on RTX 3080 Ti (budget 33 ms).** Decision gate:
  M3 in `docs/canon-test-checklist.md` re-measures on the Canon rig.
  If ≤ 33 ms — no change. If > 33 ms — the fp16 ONNX graph
  (`export_depth_onnx.py --fp16`, exported and tested; switch via
  `backend: "onnx"`) plus moving the bicubic upsample onto the GPU.
  `bench_depth_stages.py` now shows *which* stage to cut before
  touching any code — run it on the rig first.

### Changed

- `CaptureSource` contract: added abstract `read()`; `frames()` remains
  the iterator form (ADR 0003).
- `DepthProvider.depth_for()` now returns `DepthMap | RelativeDepthFrame`
  (ADR 0002).
- `Segmenter.segment()` accepts `DepthMap | RelativeDepthFrame | None`
  so the alpha layer can consume monocular depth.
- `configs/dev.yaml` extended with the MVP keys (`mode`, `camera`,
  `reconstruction`, `segmentation`, `compositing`, `output.mode`,
  `storylink`, `calibration`); the original scaffold keys are retained
  below a separator for reference.
- `docs/03-capture.md`, `04-reconstruction-tracking.md`,
  `05-segmentation-alpha.md`, `07-output-delivery.md`,
  `11-roadmap.md`, `prototypes/p01-depth-mvp/README.md` updated to the
  real rig (Canon 5D IV + 5D II with Magic Lantern, two USB FHD cards,
  monocular depth); `docs/09-configuration.md` now documents the full
  MVP schema.
- `mypy` overrides added for the optional extras (`torch`,
  `transformers`, `timm`, `NDIlib`) and `loguru`, all of which may be
  absent from CI.
- **CI: Python 3.13 joined the matrix** (3.11/3.12/3.13) and the
  classifiers list; `pytest-cov` moved into the `dev` extra.
- **CI: coverage gate at 80 %** (`pytest --cov-fail-under=80`).
  Measured, not guessed: with the `[dev]` extra only — the imports CI
  does not install (torch/transformers/onnxruntime) blocked — the
  suite covers 83 %; 80 leaves a margin for platform differences.
- **CLI contract hardened**: a missing or unreadable config file exits
  1 with a logged explanation instead of a traceback.
- `generated/` (machine-generated MCP declarations) is gitignored.
- `docs/09-configuration.md` / `10-development.md` document the new
  keys (`camera.threaded`, `pipeline.latency_budget_frames`,
  `reconstruction.monocular.precision/backend/onnx_path`), the env
  table, the coverage gate and the perf probes.

### Fixed

- **pre-commit `mypy` hook was broken** (stale revs, no stub deps):
  scoped to `files: ^src/` (mirrors the CI `mypy src` job), given
  `additional_dependencies` + `types-PyYAML` + `opencv-python`, revs
  bumped to ruff v0.16.7 / mypy v2.3.1. Verified live:
  `pre-commit run mypy --all-files` → Passed.
- **`pip install -e ".[ml]"` resolved `torch>=2.0` to the CPU wheel
  from PyPI and would have silently replaced the existing CUDA build**
  (`2.6.0+cu124`, `cuda_available=True`). The running install was
  aborted mid-download (nothing installed yet) and redone in the
  README's order: torch/torchvision from
  `download.pytorch.org/whl/cu124` first (`torchvision-0.21.0+cu124`
  matches torch 2.6 — the latest PyPI torchvision pins `torch==2.15`
  and would flip CUDA off), then `transformers timm`, then
  `pip install -e ".[ml]" --no-deps`. Documented in README "ML extras
  on a CUDA machine"; moving torch out of the `[ml]` extra entirely is
  deferred (it would break the bare `pip install -e ".[ml]"` path on
  CPU-only machines).
- **onnxruntime's CUDA provider registered itself but failed every
  Conv: `cuDNN is unavailable ... LoadLibrary failed for
  cudnn64_9.dll, error 2`.** On Windows those DLLs ship inside
  `torch/lib` and are not on the process DLL search path — the failure
  only stayed hidden in the first benchmark because torch had already
  been imported in the same process. `enable_bundled_cuda_dlls()` now
  prepends `torch/lib` to `PATH` before the session is created, which
  the isolated benchmark confirmed (crash → GPU inference).
- **Camera conversion used `T · M · Tᵀ`, which points every imported
  camera the wrong way** (pre-flight on a real Blender export caught it:
  an identity Blender camera looking straight down ended up looking
  horizontally in Godot). Conjugation re-expresses the node's *local*
  coordinates, but a camera's local convention (−Z forward, +Y up) is
  identical in both engines — only the world side changes, so the
  conversion is `M_godot = T · M_blender` (left-multiply only).
  Verified against Blender's own glTF exporter (`export_cameras=True`):
  output quaternions now match Blender's camera nodes to 8 decimals
  (4/4 cameras, incl. non-unit scale via SVD orthonormalization).
  Regression test: `test_camera_look_direction_converts`.
- **`godot/studio_3d_loader.gd` did not parse in Godot 4.5** (`var x :=
  … if … else null` cannot infer a type with this project's
  warnings-as-errors) and then referenced `cast_geometry_into_occlusion_buffer`,
  a property that does not exist in 4.5 (occlusion culling is done via
  `OccluderInstance3D` + an `Occluder3D` resource). AR depth-occlusion
  itself needs neither — the studio mesh renders in the same 3D scene,
  so nodes behind it fail the depth test; the `OccluderInstance3D`
  wiring stays with the follow-up ADR. Headless pre-flight
  (`godot/preflight_check.tscn`) now loads the real import and asserts
  mesh AABB, marker positions, look directions and FOV.

### Performance

Second implementation pass: the pipeline was profiled per stage with
`scripts/profile_pipeline.py` (new) and cut to the 33 ms / 1080p30
frame budget. Measured on the full 1920x1080 raster, synthetic mode:

| stage | before | after |
| --- | ---: | ---: |
| `capture.read` (2 cams) | 10.2 ms | 3.8 ms |
| `depth.predict` | 46.8 ms | 0.01 ms |
| `segment` | 37.3 ms | 11.2 ms |
| `composite` | 49.3 ms | 11.1 ms |
| **TOTAL** | **~132 ms** | **26.2 ms** |

- **Autocrop is now a real cache** (`capture/source.py`,
  `capture/synthetic.py`): a `_detected_once` flag plus a
  `_since_detect` counter replaced `frame_id % refresh == 0`, which on
  a bar-free camera (the 5D Mark IV — the main scenario) left
  `_rect is None` and re-ran `detect_bars` on **every** frame
  (45.8 ms/frame of wasted CPU).
- **`detect_bars` computes both brightness profiles once**
  (`capture/crop.py`): `detect_pillarbox`/`detect_letterbox` still
  compute their own profiles for direct callers, but the combined
  detector feeds one `_profiles()` pass into both bounds checks —
  two `np.mean` sweeps instead of four.
- **Percentiles run on a downscaled copy** (`segmentation/depth_alpha.py`):
  new `percentile_scale` (default `0.25`, wired through
  `builder.py` and configurable under `segmentation.depth_alpha`)
  samples 480x270 instead of 1920x1080 for `np.percentile`; normalise
  and round are now in-place single-pass (`cv2.convertScaleAbs`).
- **Background dimming uses saturating uint8 OpenCV ops**
  (`compositing/simple2d.py::dim_background`): the task proposed int16
  arithmetic, but measuring both showed int16 at 31 ms vs uint8 at
  6.6 ms, and `diff * alpha` overflows int16 for `shade < 0.5`.
  Kept `_dim_background_reference` (float32) for the equivalence test —
  max deviation 1/255 at 1080p.
- **Synthetic depth ramp is cached per raster**
  (`reconstruction/synthetic.py`), and `radial_depth` builds from 1-D
  coordinate vectors instead of `np.mgrid` (which allocated two int64
  index grids, 23 MB, per frame).
- **AR placeholder composites only its box**
  (`compositing/assets.py`): the full-frame `copy` + `addWeighted`
  (~9 ms) became a region-sized blend.
- New `tests/test_compositing_simple2d.py`; autocrop cache and
  single-pass profiles covered in `tests/test_capture_autocrop.py`;
  percentile downsampling covered in `tests/test_segmentation_depth_alpha.py`.
  The commit message says "int16 composite"; the shipped
  implementation is the faster uint8 path described above.
- Third pass — **real monocular-depth inference**, measured with
  `scripts/measure_depth_backends.py` (20 iters after 3 warm-up, full
  1920x1080 synthetic frame, the same pre/infer/post steps as
  `MonocularDepthProvider._infer`, each backend's GPU memory released
  before the next row):

  | backend | avg ms | min | max | p95 |
  | --- | ---: | ---: | ---: | ---: |
  | transformers fp32 (device=auto) | 52.07 | 50.36 | 54.11 | 53.33 |
  | transformers fp16 (cuda) | 34.37 | 33.44 | 36.25 | 35.35 |
  | torch.compile fp32 | n/a | n/a | n/a | n/a |
  | onnx (cuda) | **47.29** | 45.52 | 49.07 | 48.60 |

  Run-to-run spread across four executions: fp32 52–53, fp16 34–37,
  onnx 46–48 ms.

  - Scenario selection: fp32 measured **> 40 ms → scenario D (ONNX
    backend)**; `torch.compile` dies on this Windows machine
    (`InternalTorchDynamoError`), so scenario C was untestable.
  - Measured facts that were previously assumed: the processor uses
    **ImageNet** normalisation — `image_mean=(0.485, 0.456, 0.406)`,
    `image_std=(0.229, 0.224, 0.225)`, *not* `[0.5, 0.5, 0.5]` — and
    `predicted_depth.shape == (1, 518, 924)`, **no extra singleton
    axis**, so `result[0]` (the batch index) is the 2-D map.
  - ONNX export round-trips against torch at
    `max |onnx − torch| = 0.000056` (fp32, opset 17, 99.1 MB model in
    gitignored `models/`).
  - The released transformer path (fp32) goes **52.07 → 47.29 ms** on
    the ONNX backend. Best available remains transformers fp16 at
    34.4 ms — budget 33 ms is still **FAIL by ~1.4 ms**; fp16 has since
    become the shipped default (next bullet), ONNX stays opt-in.
    Proposed next steps (not implemented): fp16 ONNX export, moving the
    bicubic upsample onto the GPU path.
  - The first onnx run printed avg 119.6 / max 1367.6 ms: the
    benchmark's local `model` variable held a second reference, so the
    "free between rows" cleanup did not actually release the torch
    models. The script now keeps exactly one reference per backend —
    47.29 ms is the same-process number after that fix.
  - Real-camera run (`configs/dev_single.yaml`, 30 frames, 1920x1080
    from the index-1 device): `avg_latency_ms=1303.3`. Layer probe —
    `capture.read` **1000 ms** (this bench device delivers ~1 fps;
    the code blocks in `capture.read()` with no sleeps of its own),
    `depth_for` **66 ms** steady on real frames after warm-up, the
    ~237 ms residual is file-sink PNG encoding + debug logging (both
    outside `profile_pipeline.py`'s stage table). No `autocrop updated:`
    line is correct here — detection runs once, `None -> None` does not
    log (`capture/source.py`). Next steps proposed, not implemented:
    async capture queue to hide the device pacing, `logging.level: info`
    for runs, PNG → lossless-but-cheaper encode or file sink behind a
    `--frames` dry profile.
- **Default backend switched to fp16 (35.5 ms vs ONNX 47.3 ms).**
  `MonocularDepthProvider` gained `precision` (default `"fp16"`),
  wired through `builder.py` and `reconstruction.monocular.precision`
  in `configs/dev.yaml` / `configs/dev_single.yaml`; the transformers
  path loads weights and inputs as half. No CUDA (or an explicit
  `device: "cpu"`) raises `RuntimeError("fp16 requires CUDA; use fp32
  on CPU")` instead of failing inside `half()`; unknown precision
  values raise `ValueError` at the constructor like unknown backends.
  ONNX remains an opt-in via `backend="onnx"` — its graph precision is
  fixed at export, so `precision` applies to the transformers path
  only. Both existing CPU tests pin `precision="fp32"` explicitly.

### Measured (ML backends, 2026-11-06)

Canonical table for the pitch deck (accepted rounded numbers; per-run
min/max/p95 detail is in the table above):

| backend           | avg ms | budget 33 ms |
| ----------------- | -----: | ------------ |
| transformers fp32 |   52.5 | FAIL         |
| transformers fp16 |   35.5 | FAIL (best)  |
| onnx CUDA         |   47.3 | FAIL         |
| torch.compile     |    n/a | Windows fail |

Facts verified by measurement (not hypotheses):

- `processor.image_mean = (0.485, 0.456, 0.406)` — ImageNet, not
  `[0.5, 0.5, 0.5]`.
- `predicted_depth.shape = (1, 518, 924)` — no extra singleton axis.
- fp16 is 12 ms faster than ONNX at the same budget.

Decision: default backend = fp16 (fastest available). ONNX stays an
opt-in via `backend="onnx"` in config.

### Measured (depth backends, 2026-12-14)

Re-measurement after the audit batch, on the same RTX 3080 Ti with the
LLM server stopped (one heavy GPU process at a time), 20 frames at
1920x1080 via `scripts/measure_depth_backends.py` and the new
`scripts/bench_depth_stages.py`:

| backend                    | avg ms | p95 ms | budget 33 ms |
| -------------------------- | -----: | -----: | ------------ |
| transformers fp32          |  48.42 |  50.01 | FAIL         |
| transformers fp16 (cuda)   |  31.83 |  33.92 | **OK (avg)** |
| torch.compile fp32         |   n/a  |    n/a | Dynamo error (transformers 5.x, unchanged from 2026-11-06) |
| onnx fp32 (CPU EP)         | 834.33 | 844.15 | FAIL         |
| onnx fp16 (CPU EP)         | 1335.52| 1376.57| FAIL         |

Per-stage breakdown of the production path (transformers fp16, cuda):
`processor 10.14 / transfer 1.81 / forward 21.57 / upsample 0.07 /
to_host 5.46 / normalise 7.68 ms` — forward dominates; the summed
stages (46.7) exceed the whole-call average (31.8) because timing each
stage adds sync points the pipelined call hides.

Facts the numbers settle:

- **fp16 transformers now averages under the 33 ms budget** (31.8 ms;
  p95 33.9 ms is a rounding of the same distribution). The M3 gate
  says "<= 33 ms — no change": no preprocessing optimisation was
  made, because the budget is met and a change would be unverifiable
  upside. The fp16 ONNX graph stays as the prepared fallback.
- The installed onnxruntime is **CPU-only** (`get_providers()` reports
  `CPUExecutionProvider` for both graphs) — the `--fp16` export cannot
  win here until an onnxruntime-gpu build with matching CUDA/cuDNN is
  installed; that is an environment task, not a code task.
- `bench_depth_stages.py` caught a real bug during this run: the
  fp16 graph emits float16, which `cv2.resize` rejects; the stage
  runner now casts to float32 first, exactly like `_infer_onnx`.

### Camera bench diagnosis (2026-11-06)

Measured with `scripts/diagnose_camera.py` (two phases per index: the
device's default negotiated mode, then the pipeline's
1920x1080/fps30/MJPG request from `capture/source.py:87-92`), plus
`ffmpeg -f dshow -list_devices/-list_options` and a PnP device query:

| idx | device present today | default mode | pipeline 1080p request |
| --- | --- | --- | --- |
| 0 | Logitech QuickCam Pro 9000 (USB 2.0, behind a Genesys hub) | 640x480@30, **live** (reads 25-62 ms, frame diff 2.9) | **unsupported** — dshow lists no 1920x1080 mode (max 1600x1200@5); read blocks ~10 s with 0 frames or raises `cv2.error: _step >= minstep` |
| 1 | NVIDIA Broadcast virtual camera (VCAMDS) | 640x480 at ~1 fps, near-black (consumer `Init Failed Err -610`, Broadcast app closed) | 1920x1080 at exactly ~1005 ms (**1 fps**), bit-identical all-black frames (`std=0`, `diff=0`) |

Facts (each measured, not assumed):

- The FHD HDMI capture dongle (`VID_345F PID_2131`) is a PnP **phantom —
  physically absent**; no Canon body is enumerated anywhere. The config
  labels "5D Mark IV" / "5D Mark II (ML)" do not correspond to present
  hardware; the earlier "camera 1: 1920x1080 @ 1 fps" was the virtual
  Broadcast camera, not a Canon.
- Camera index order was re-verified in-process via the VCAMDS driver
  log timestamps against the script's wall-clock markers — indices are
  0 = Logitech, 1 = Broadcast cam on this bench.
- Refuted hypotheses: *camera in Photo mode* (no Canon attached to
  inspect), *USB 2.0 bandwidth* (the dongle chained directly to a
  USB 3.0 root hub while present; the Logitech's own modes are USB 2.0
  by design), *YUY2 uncompressed overload* (dshow reports `bgr24` /
  `yuv420p` formats only).
- Conclusion: the ~1000 ms `capture.read` is an **external
  device-cause, not a pipeline defect** — per the no-guessing rule no
  code was changed; the camera path is re-verified when the dongle and
  Canon bodies are re-attached (pilot).
- Artifacts: `out/diag_cam_*.png` (phase-B frames),
  `out/diag_err*.log` (VCAMDS driver log), both under gitignored `out/`.

### Decisions taken while scaffolding (MVP)

- **MVP keys mirror the plan's schema instead of reusing the scaffold
  keys.** The plan specified top-level `segmentation:` and
  `compositing:`, while the scaffold already had `segmenter:` and
  `compositor:` for the abstract contracts. Both are kept: the MVP keys
  are read by `builder.py`, the scaffold keys document the layer
  contracts and are marked as such in the file and in
  `docs/09-configuration.md`. Folding them together would have silently
  renamed the specified schema.
- **`Pipeline` (scaffold) and `StageForgePipeline` (MVP) coexist.**
  Rewriting `Pipeline.run()` to do real work would have broken
  `tests/test_pipeline.py`, which the plan forbids; the plan itself
  allows adding a `StageForgePipeline` class instead.
- **`MultiCameraSource.read()` returns a single `Frame`.** The plan
  asked for `list[Frame]`, which would violate the `CaptureSource`
  contract mypy enforces; the aligned batch is `read_round()`.
- **`assets_for_topic(topic)` added next to `assets_for(cue)`.** Same
  reason: overriding the base signature with a different parameter type
  would break the `StoryLink` contract; the cue-based API stays intact.
- **Detector polarity** — `depth_rel` is normalised so 0 = near,
  1 = far (`near_is_high: true` records Depth Anything's native
  polarity and flips it), because `DepthAlphaSegmenter` inverts on that
  assumption.
- **`--dry-run` with no config** falls back to
  `mode=synthetic, output.mode=null` so the flag works on a bare clone.

- Initial repository scaffold (see `[0.1.0]`).

## [0.1.0] - 2026-11-06

### Added

- Initial repository scaffold: five-layer package layout
  (`capture`, `reconstruction`, `tracking`, `segmentation`,
  `compositing`, `storylink`, `output`, `orchestrator`), shared data
  contracts in `core/types.py`, abstract interfaces in `base.py` and
  raising stubs in `stub.py`.
- Documentation set under `docs/` with index, layer pages,
  configuration and development guides, roadmap and the ADR process
  (ADR 0001).
- GitHub infrastructure: CI (Python 3.11/3.12 matrix), docs build,
  issue templates and pull request checklist.
- Prototypes P01–P03, MVP bill of materials, Docker image and compose
  file, dev/prod configs, bootstrap scripts.

### Decisions taken while scaffolding

- `mkdocs.yml` added at the repository root because `make docs` and the
  docs workflow call `mkdocs build --strict`; without it the target
  would fail. `mkdocs-material` is not pinned as a dependency yet — it
  is expected from the environment.
- `tests/` added with three suites (`test_core_types`,
  `test_interfaces`, `test_pipeline`) because the CI workflow runs
  `pytest`; they assert only scaffold invariants so they stay green as
  real implementations land.
- `configs/storylink.yaml` added as the example rule table referenced
  by `docs/06-compositing-ar.md` and `prod.example.yaml`.
- `assets/sample-data/.gitkeep` added because `.gitignore` excludes
  the sample data directory.
- The CI line-ending check only fails on `crlf`/`mixed` index states so
  that intentionally binary files are not flagged.

[Unreleased]: https://github.com/FelixRLEPERS/stageforge/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/FelixRLEPERS/stageforge/releases/tag/v0.1.0
