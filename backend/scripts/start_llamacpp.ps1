param(
    [int]$Port = 8080,
    [int]$ContextSize = 4096,
    [int]$GpuLayers = 24
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$binaryDir = Join-Path $repoRoot ".local\llama.cpp"
$modelPath = Join-Path $repoRoot ".models\Qwen2.5-Coder-3B-Instruct-Q4_K_M.gguf"
$logDir = Join-Path $repoRoot ".local\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$server = Get-ChildItem -Path $binaryDir -Filter "llama-server.exe" -Recurse | Select-Object -First 1
if (-not $server) { throw "llama-server.exe missing. Run backend/scripts/install_llamacpp.ps1 first." }
if (-not (Test-Path -LiteralPath $modelPath)) { throw "GGUF model missing. Run backend/scripts/install_llamacpp.ps1 first." }

$arguments = '--model "{0}" --alias "qwen2.5-coder-3b" --host 127.0.0.1 --port {1} --ctx-size {2} --n-gpu-layers {3} --parallel 1' -f $modelPath, $Port, $ContextSize, $GpuLayers
$process = Start-Process -FilePath $server.FullName -ArgumentList $arguments -WorkingDirectory $binaryDir -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logDir "llama-server.out.log") -RedirectStandardError (Join-Path $logDir "llama-server.err.log")
Write-Host "Started llama-server (PID $($process.Id)). Logs: $logDir"
Write-Host "Waiting for http://127.0.0.1:$Port/health ..."

$ready = $false
for ($attempt = 0; $attempt -lt 90; $attempt++) {
    Start-Sleep -Seconds 2
    if ($process.HasExited) {
        Get-Content (Join-Path $logDir "llama-server.err.log") -Tail 40
        throw "llama-server exited with code $($process.ExitCode)."
    }
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2 -UseBasicParsing
        if ($response.StatusCode -eq 200) { $ready = $true; break }
    } catch { }
}
if (-not $ready) { throw "llama-server did not become healthy within 180 seconds; inspect .local/logs/llama-server.err.log" }
Write-Host "llama-server is healthy at http://127.0.0.1:$Port/v1"
