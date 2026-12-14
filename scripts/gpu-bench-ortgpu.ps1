# ORT-GPU smoke session: stop the local LLM server (:8090) -> depth
# benchmarks -> fp16 drift smoke -> restart the server. The R3-closing
# smoke (docs/canon-test-checklist.md, M3 section); its artefacts go to
# the smoke report: providers, DLL log (order + torch-in-modules), Tier,
# raw-drift vs the 0.0037 baseline, post-normalise depth-jump,
# clocks/temp, environment post, conservation.
#
# Machine-specific by nature (kills the LLM provider on :8090 and
# restarts it from D:\llamAmpere) -- the GPU rule "one heavy GPU process
# at a time" makes this orchestration necessary, never synchronous.
#
# 2026-12-14 incident lessons baked in:
#   1. The LLM server is restarted on EVERY exit path (finally block).
#      The first abort left :8090 dead until a manual reboot.
#   2. The pre-flight idle check must NOT demand "zero compute apps":
#      every GUI process on a logged-in Windows desktop (explorer,
#      chrome, edge, telegram, ...) shows up in --query-compute-apps
#      with used_memory "[N/A]" (DirectComposition contexts) -- that
#      condition can never hold. Idle = VRAM under the threshold AND
#      no compute app reporting a NUMERIC memory above 100 MiB (only
#      real compute processes - llama-server, torch, ORT - report one).
#
# Usage (from the repo root, admin not required):
#   powershell -ExecutionPolicy Bypass -File scripts\gpu-bench-ortgpu.ps1
param(
    [string]$LogDir = (Join-Path "G:\stageforge\out" ("gpu-bench-" + (Get-Date -Format "yyyy-MM-dd"))),
    # Tier-grade n per the v2 protocol (>= 600 / >= 60): the ORT-GPU rows
    # are cheap (~33 ms), reduced-n p95 is too coarse for a Tier verdict.
    [int]$MeasureFrames = 600,
    [int]$MeasureWarmup = 60,
    # Stage bench stays diagnostic (reduced n, marked in the report).
    [int]$StageFrames = 40,
    [int]$StageWarmup = 5,
    [int]$RestartWaitSeconds = 600
)
$ErrorActionPreference = "Continue"
$RepoRoot = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
function Log($m) { "$(Get-Date -Format o) $m" | Out-File -Append -Encoding utf8 "$LogDir\session.log" }

# Bring :8090 back up and wait for its health endpoint. Idempotent: if
# something already listens there, it only health-checks.
function Ensure-LLMUp {
    Log "ensuring LLM server (:8090) is up"
    $conns = Get-NetTCPConnection -LocalPort 8090 -State Listen -ErrorAction SilentlyContinue
    if (-not $conns) {
        Start-Process -FilePath "D:\llamAmpere\start-qwen4-iq3xxs.cmd" -WindowStyle Minimized
    }
    $healthy = $false
    for ($i = 0; $i -lt [int]($RestartWaitSeconds / 5); $i++) {
        Start-Sleep -Seconds 5
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:8090/health" -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { $healthy = $true; break }
        } catch { }
    }
    if ($healthy) { Log "server healthy" } else { Log "WARNING: server not healthy after $RestartWaitSeconds s" }
}

function Get-GpuComputeApps {
    $raw = nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits 2>$null
    @($raw | Where-Object { $_ -and $_.Trim() })
}

# A "heavy" compute app reports a NUMERIC used_memory (MiB); desktop
# composition contexts report "[N/A]". Anything over 100 MiB numeric is
# a real compute process and blocks the pre-flight.
function Get-HeavyApps($apps) {
    @($apps | Where-Object {
        $mem = ($($_ -split ',')[-1]).Trim()
        ($mem -match '^\d+$') -and ([int]$mem -gt 100)
    })
}

Log "log dir: $LogDir"

# Give an interactive session a moment to finish writing before we kill
# the LLM server that hosts it.
Start-Sleep -Seconds 20

$verdict = "complete"
try {
    Log "looking for :8090 owner"
    $conns = Get-NetTCPConnection -LocalPort 8090 -State Listen -ErrorAction SilentlyContinue
    foreach ($c in $conns) {
        $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
        if ($p) { Log "killing PID $($p.Id) ($($p.ProcessName))"; Stop-Process -Id $p.Id -Force }
    }
    Start-Sleep -Seconds 5

    # Pre-flight GPU-idle guard -- universal (nvidia-smi), separate from
    # the machine-specific kill/restart above. "Killed :8090" is NOT
    # "GPU free": another heavy consumer may remain, and the
    # one-GPU-process rule is iron. The measurement's cleanliness must be
    # MEASURED from the artefact, not DERIVED from the fact of a kill.
    # Abort on a dirty GPU -- never benchmark on top of someone's job.
    $idle = $false
    for ($i = 0; $i -lt 36; $i++) {  # up to 3 minutes
        $apps = Get-GpuComputeApps
        $heavy = Get-HeavyApps $apps
        $used = [int](nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits)
        Log "pre-flight: VRAM used=$used MiB, compute apps: $($apps.Count), heavy: $($heavy.Count)"
        foreach ($h in $heavy) { Log "  HEAVY app: $h" }
        if ($heavy.Count -eq 0 -and $used -lt 2000) { $idle = $true; break }
        Start-Sleep -Seconds 5
    }
    if (-not $idle) {
        throw "GPU is not idle after 3 minutes (heavy compute apps or VRAM above threshold) - refusing to measure on a dirty GPU"
    }
    Log "pre-flight idle: CONFIRMED (no heavy compute apps, VRAM < 2000 MiB)"

    Set-Location $RepoRoot
    # Clock/temperature sampler: the 2026-12-14 baseline recorded no clocks,
    # so a p95 regression could not be attributed to thermal/power states.
    $gpumon = Start-Job -Name gpumon -ScriptBlock {
        param($out)
        while ($true) {
            $line = nvidia-smi --query-gpu=clocks.sm,temperature.gpu,utilization.gpu,memory.used --format=csv,noheader,nounits 2>$null
            "$(Get-Date -Format o) $line" | Out-File -Append -Encoding utf8 $out
            Start-Sleep -Seconds 2
        }
    } -ArgumentList "$LogDir\gpu-mon.log"

    # Smoke subset (audit review 2026-12-14): ORT-GPU rows (Tier verdict),
    # transformers-fp16 cross-check, then smoke_fp16_drift.py. EXCLUDED with
    # reasons (report must list them):
    #   - torch.compile fp32: CUDA trace costs ~27 min to a known
    #     InternalTorchDynamoError; upstream retest is covered by the CPU
    #     canary, and paying it here would also preheat the GPU before the
    #     ORT timings.
    #   - transformers fp32: historical audit row, already MEASURED.
    #   - CPU onnx rows: the x26 CPU baseline is MEASURED (2026-12-14 audit);
    #     closing R3 needs the GPU EP.
    Log "measure rows: transformers fp16 + onnx (cuda), n=$MeasureFrames warmup=$MeasureWarmup; excluded: torch.compile, transformers fp32, cpu onnx"
    python scripts/measure_depth_backends.py --frames $MeasureFrames --warmup $MeasureWarmup --only "transformers fp16" --only "onnx" 2>&1 |
        Out-File -Append -Encoding utf8 "$LogDir\measure_depth_backends.log"
    Log "exit=$LASTEXITCODE measure_depth_backends done"

    Log "running bench_depth_stages.py --frames $StageFrames --warmup $StageWarmup"
    python scripts/bench_depth_stages.py --frames $StageFrames --warmup $StageWarmup 2>&1 |
        Out-File -Append -Encoding utf8 "$LogDir\bench_depth_stages.log"
    Log "exit=$LASTEXITCODE bench_depth_stages done"

    Log "running fp16 drift smoke (smoke_fp16_drift.py; 3 phases, separate processes: torch -> ort -> compare)"
    python scripts/smoke_fp16_drift.py 2>&1 |
        Out-File -Append -Encoding utf8 "$LogDir\fp16_drift.log"
    Log "exit=$LASTEXITCODE smoke_fp16_drift done"
} catch {
    $verdict = "aborted: $_"
    Log "ERROR: $verdict"
} finally {
    Stop-Job -Name gpumon -ErrorAction SilentlyContinue
    Receive-Job -Name gpumon -ErrorAction SilentlyContinue | Out-Null
    Remove-Job -Name gpumon -Force -ErrorAction SilentlyContinue
    # Restart the provider on EVERY path, including abort: an aborted
    # bench must never leave the session's LLM server dead.
    Ensure-LLMUp
    Log "artefacts in $LogDir -- attach to the smoke report"
    Log "DONE ($verdict)"
}
if ($verdict -ne "complete") { exit 1 }