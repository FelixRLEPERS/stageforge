"""Opening the exported ONNX depth graph on Windows.

``open_onnx_session`` is the one place a session is created (used by the
provider *and* by ``scripts/measure_depth_backends.py``): it checks the
extras, the exported file, and the Windows CUDA DLL quirk below.

ORT resolves the CUDA/cuDNN DLLs by bare name when the first Conv node
executes — a failed lookup surfaces *at run time*
(``cuDNN is unavailable ... LoadLibrary failed for cudnn64_9.dll``, error 2),
not at session creation, so the provider happily lists itself as active and
then crashes on frame 1. On Windows the ``[ml]`` extra ships those DLLs
inside ``torch/lib``; prepending that directory to ``PATH`` before the
session is created makes the resolution succeed.

Measured 2026-11-06 on the reference machine (see CHANGELOG): without this,
an isolated onnx CUDA run raises ``NOT_IMPLEMENTED`` on every Conv; with it,
inference runs on the GPU.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

from stageforge.core.log import logger

ONNX_HINT = 'monocular onnx backend requires [onnx-gpu] extras: pip install -e ".[ml,onnx-gpu]"'
ONNX_MISSING = "ONNX model not found. Run scripts/export_depth_onnx.py first."
HYBRID_HINT = (
    "both 'onnxruntime' and 'onnxruntime-gpu' distributions are installed — "
    "they share one module and the result is a silent hybrid (measured on "
    "this project 2026-12-14: a CPU-only build under GPU metadata, "
    "get_available_providers() without CUDA). Fix: pip uninstall -y "
    "onnxruntime onnxruntime-gpu, verify NEITHER an onnxruntime* module "
    "directory NOR an onnxruntime*.dist-info directory remains in "
    "site-packages (leftover dist-info alone would make this guard fire "
    "a false hybrid), then install exactly one (onnxruntime-gpu on a "
    "CUDA machine). pip check cannot catch this: the names differ, so "
    "nothing declared conflicts."
)

__all__ = [
    "HYBRID_HINT",
    "ONNX_HINT",
    "ONNX_MISSING",
    "check_ort_install",
    "enable_bundled_cuda_dlls",
    "open_onnx_session",
]


def check_ort_install(distribution: Any = None) -> None:
    """Raise when both ORT distributions are present (the silent hybrid).

    ``pip install .[onnx,onnx-gpu]`` legally installs both — extras are
    additive and pip has no cross-extra exclusivity — so the convention
    in ``pyproject.toml`` is not prevention. This is the mechanical guard:
    both dist-info entries present means the imported module belongs to
    whichever installer ran last, and the providers list lies about it.
    """
    if distribution is None:
        try:
            from importlib.metadata import distribution as _find
        except ImportError:  # pragma: no cover - py3.8+ always has it
            return
        distribution = _find
    from importlib.metadata import PackageNotFoundError

    found = []
    for name in ("onnxruntime", "onnxruntime-gpu"):
        try:
            distribution(name)
            found.append(name)
        except PackageNotFoundError:
            continue
        except Exception:  # pragma: no cover - defensive
            continue
    if len(found) == 2:
        raise RuntimeError(HYBRID_HINT)


def enable_bundled_cuda_dlls() -> bool:
    """Prepend torch's ``lib`` dir (cudnn/cublas DLLs) to the DLL search path.

    Uses ``find_spec`` instead of ``import torch`` — locating the directory
    must not cost a full torch import. No-op off Windows, without torch, or
    when the directory is already on ``PATH``. Returns whether the torch
    lib dir ended up on the search path (the smoke log records which
    mechanism is active — a session that only works by import order is a
    hidden dependency).
    """
    if sys.platform != "win32":
        return False
    spec = importlib.util.find_spec("torch")
    if spec is None or not spec.submodule_search_locations:
        return False
    torch_lib = Path(next(iter(spec.submodule_search_locations))) / "lib"
    if not torch_lib.is_dir():
        return False
    current = os.environ.get("PATH", "")
    if str(torch_lib) not in current.split(os.pathsep):
        os.environ["PATH"] = f"{torch_lib}{os.pathsep}{current}"
        return True
    return True


def open_onnx_session(model_path: str, providers: tuple[str, ...] | None = None) -> tuple[Any, str]:
    """Create the depth session; returns ``(session, runtime device name)``.

    Missing extras, a missing file and the hybrid-install trap below all
    explain themselves; the Windows CUDA DLL fix runs first, so the
    provider can actually execute its Convs.

    ``providers`` pins the execution providers (tests use CPU to stay
    hermetic); ``None`` — the documented default: CUDA when available,
    else CPU.
    """
    try:
        import onnxruntime as ort
    except ImportError as exc:
        raise RuntimeError(ONNX_HINT) from exc
    path = Path(model_path)
    if not path.is_file():
        raise RuntimeError(ONNX_MISSING)
    torch_on_path = enable_bundled_cuda_dlls()  # else ORT fails every Conv
    if providers is None:
        # Both dists installed = the silent hybrid: fail loud here only on
        # the auto-provider path (production). An explicitly pinned provider
        # list — tests pinning CPU to stay hermetic — is a deliberate
        # choice and must not depend on the machine's install state.
        check_ort_install()
        available = ort.get_available_providers()
        providers = tuple(
            p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in available
        )
    if providers[0] == "CUDAExecutionProvider":
        # Production-side DLL resolution, not just the smoke's: ORT needs
        # CUDA/cuDNN DLLs findable by bare name. preload_dlls() (ORT
        # >= 1.21) is tried first, then torch's lib dir via PATH. The log
        # records which mechanisms are active — a session that only works
        # by import order is a hidden dependency.
        preload = getattr(ort, "preload_dlls", None)
        if preload is not None:
            try:
                preload()
            except Exception as exc:  # pragma: no cover - version-dependent
                logger.warning(f"onnxruntime.preload_dlls() failed: {exc}")
        logger.info(
            f"onnx cuda dll resolution: preload_dlls={preload is not None} "
            f"torch_lib_on_path={torch_on_path}"
        )
    logger.info(f"loading onnx depth model {path} providers={list(providers)}")
    session = ort.InferenceSession(str(path), providers=list(providers))
    return session, "cuda" if providers[0] == "CUDAExecutionProvider" else "cpu"
