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

> **Known mypy baseline:** `mypy src scripts --strict` reports 8 errors in 5
> older scripts that pre-date ADR-0009 (`stage_reconstruct.py`,
> `profile_pipeline.py`, `measure_depth_backends.py`, `export_depth_onnx.py`,
> `gen_tree.py`; `diagnose_camera.py` was rewritten as a thin CLI in the
> diagnostics pass and is clean). CI type-checks `src/` only and stays
> green. Do not try to "fix" that baseline in the middle of an unrelated task —
> it is tracked as technical debt for the pilot.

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

All of them need `.[ml]` (the bench scripts also `[onnx-gpu]` for the
ONNX rows) and one heavy GPU process at a time — stop any LLM server
before a run and start it again after.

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
