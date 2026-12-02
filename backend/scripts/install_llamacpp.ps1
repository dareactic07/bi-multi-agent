param(
    [string]$ReleaseTag = "b12774",
    [string]$ModelFile = "Qwen2.5-Coder-3B-Instruct-Q4_K_M.gguf"
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$binaryDir = Join-Path $repoRoot ".local\llama.cpp"
$modelDir = Join-Path $repoRoot ".models"
$binaryZip = Join-Path $env:TEMP "llama-$ReleaseTag-bin-win-cuda-12.4-x64.zip"
$cudaZip = Join-Path $env:TEMP "cudart-llama-bin-win-cuda-12.4-x64.zip"
$modelPath = Join-Path $modelDir $ModelFile

New-Item -ItemType Directory -Force -Path $binaryDir, $modelDir | Out-Null

function Download-File([string]$Uri, [string]$Destination) {
    if (Test-Path -LiteralPath $Destination) {
        Write-Host "Already downloaded: $Destination"
        return
    }
    Write-Host "Downloading $Uri"
    Invoke-WebRequest -Uri $Uri -OutFile $Destination -UseBasicParsing
}

$releaseBase = "https://github.com/ggml-org/llama.cpp/releases/download/$ReleaseTag"
Download-File "$releaseBase/llama-$ReleaseTag-bin-win-cuda-12.4-x64.zip" $binaryZip
Download-File "$releaseBase/cudart-llama-bin-win-cuda-12.4-x64.zip" $cudaZip

Write-Host "Extracting llama.cpp CUDA server..."
Expand-Archive -LiteralPath $binaryZip -DestinationPath $binaryDir -Force
Expand-Archive -LiteralPath $cudaZip -DestinationPath $binaryDir -Force

if (-not (Test-Path -LiteralPath $modelPath)) {
    $modelUri = "https://huggingface.co/bartowski/Qwen2.5-Coder-3B-Instruct-GGUF/resolve/main/$ModelFile"
    Write-Host "Downloading the large GGUF model with resumable curl..."
    & curl.exe -L -C - --fail --retry 3 --output $modelPath $modelUri
    if ($LASTEXITCODE -ne 0) { throw "Model download failed with curl exit code $LASTEXITCODE." }
} else {
    Write-Host "Model already downloaded: $modelPath"
}

$server = Get-ChildItem -Path $binaryDir -Filter "llama-server.exe" -Recurse | Select-Object -First 1
if (-not $server) {
    throw "llama-server.exe was not found after extraction. Check the downloaded archive."
}
Write-Host "Setup complete. Server: $($server.FullName)"
Write-Host "Model: $modelPath"
