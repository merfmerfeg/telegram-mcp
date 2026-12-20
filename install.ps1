#Requires -Version 5.1
<#
.SYNOPSIS
One-line installer and updater for telegram-mcp on Windows.

.EXAMPLE
irm https://raw.githubusercontent.com/merfmerfeg/telegram-mcp/main/install.ps1 | iex

.NOTES
Optional environment overrides:
  $env:TELEGRAM_MCP_DIR        = "$HOME\.telegram-mcp"
  $env:TELEGRAM_MCP_REPO       = "https://github.com/merfmerfeg/telegram-mcp.git"
  $env:TELEGRAM_MCP_BRANCH     = "main"
  $env:TELEGRAM_MCP_NO_CONNECT = "1"   # skip registering in MCP clients
  $env:TELEGRAM_MCP_NO_UI      = "1"   # do not open the local Setup UI at the end
#>

$ErrorActionPreference = "Stop"

$RepoUrl    = if ($env:TELEGRAM_MCP_REPO)   { $env:TELEGRAM_MCP_REPO }   else { "https://github.com/merfmerfeg/telegram-mcp.git" }
$Branch     = if ($env:TELEGRAM_MCP_BRANCH) { $env:TELEGRAM_MCP_BRANCH } else { "main" }
$InstallDir = if ($env:TELEGRAM_MCP_DIR)    { $env:TELEGRAM_MCP_DIR }    else { Join-Path $HOME ".telegram-mcp" }

function Write-Step($Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Ensure-Command($Name, $Hint) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Required tool '$Name' was not found on PATH. $Hint"
    }
}

Write-Host "telegram-mcp installer (Windows)" -ForegroundColor Green

Write-Step "Checking prerequisites (git, uv)"
Ensure-Command "git" "Install Git first: winget install Git.Git"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (official Astral installer)..." -ForegroundColor Yellow
    Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
    $env:PATH = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:LOCALAPPDATA\Microsoft\WinGet\Links;$env:PATH"
    Ensure-Command "uv" "Restart your terminal after uv installation and re-run this script."
}

Write-Step "Cloning or updating telegram-mcp in $InstallDir"
if (Test-Path (Join-Path $InstallDir ".git")) {
    git -C $InstallDir fetch origin $Branch
    if ($LASTEXITCODE -ne 0) { throw "git fetch failed." }
    git -C $InstallDir checkout $Branch
    if ($LASTEXITCODE -ne 0) { throw "git checkout failed." }
    git -C $InstallDir pull --ff-only origin $Branch
    if ($LASTEXITCODE -ne 0) { throw "git pull failed." }
} elseif (Test-Path $InstallDir) {
    throw "Target directory '$InstallDir' already exists and is not a git repository. Set `$env:TELEGRAM_MCP_DIR to a different path."
} else {
    git clone --branch $Branch $RepoUrl $InstallDir
    if ($LASTEXITCODE -ne 0) { throw "git clone failed." }
}

Push-Location $InstallDir
try {
    Write-Step "Installing Python environment and dependencies via uv"
    uv sync
    if ($LASTEXITCODE -ne 0) { throw "uv sync failed." }

    Write-Step "Initializing local config.yaml and .env (preserving existing files)"
    uv run telegram-mcp init
    if ($LASTEXITCODE -ne 0) { throw "telegram-mcp init failed." }

    if ($env:TELEGRAM_MCP_NO_CONNECT -ne "1") {
        Write-Step "Registering telegram-mcp in detected MCP clients"
        uv run telegram-mcp connect
        if ($LASTEXITCODE -ne 0) { throw "telegram-mcp connect failed." }
    }

    Write-Host ""
    Write-Host "Installation complete!" -ForegroundColor Green
    Write-Host "Install directory: $InstallDir"
    Write-Host "Re-open Setup UI anytime with: cd `"$InstallDir`"; uv run telegram-mcp ui"

    if ($env:TELEGRAM_MCP_NO_UI -ne "1") {
        Write-Step "Launching local Setup UI (http://127.0.0.1:8765/) — press Ctrl+C when finished"
        uv run telegram-mcp ui
    }
}
finally {
    Pop-Location
}
