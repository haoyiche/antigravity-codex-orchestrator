[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE '.gemini\config\plugins\antigravity-codex-orchestrator'),
    [switch]$NoRules,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

if (Test-Path $TargetDir) {
    if (-not $Force) {
        Write-Error "Target directory already exists: $TargetDir`nRe-run with -Force to overwrite."
        exit 1
    }
    Remove-Item -Path $TargetDir -Recurse -Force
}

New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null

foreach ($item in @('plugin.json', 'LICENSE', 'README.md')) {
    $src = Join-Path $RepoRoot $item
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $TargetDir $item) -Force
    }
}

$skillsSrc = Join-Path $RepoRoot 'skills'
$skillsDst = Join-Path $TargetDir 'skills'
Copy-Item -Path $skillsSrc -Destination $skillsDst -Recurse -Force
Get-ChildItem -Path $skillsDst -Directory -Recurse -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$rulesInstalled = $false
if (-not $NoRules) {
    $rulesSrc = Join-Path $RepoRoot 'rules'
    $rulesDst = Join-Path $TargetDir 'rules'
    if (Test-Path $rulesSrc) {
        Copy-Item -Path $rulesSrc -Destination $rulesDst -Recurse -Force
        $rulesInstalled = $true
    }
}

$orchestratorPath = Join-Path $TargetDir 'skills\dual-engine\scripts\orchestrate.py'

Write-Output ''
Write-Output 'Installed antigravity-codex-orchestrator successfully.'
Write-Output "  TargetDir      : $TargetDir"
Write-Output "  RulesInstalled : $rulesInstalled"
Write-Output ''
Write-Output 'Next step (verify Codex CLI discovery):'
Write-Output "  python `"$orchestratorPath`" preflight"
