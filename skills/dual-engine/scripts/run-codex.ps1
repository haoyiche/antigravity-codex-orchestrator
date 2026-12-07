[CmdletBinding()]
param(
    [ValidateSet('exec', 'review', 'resume')]
    [string]$Mode = 'exec',

    [string]$Prompt = '',

    [string]$PromptFile = '',

    [string]$WorkDir = (Get-Location).Path,

    [string]$Model = $(if ($env:DUAL_ENGINE_CODEX_MODEL) { $env:DUAL_ENGINE_CODEX_MODEL } else { 'gpt-6.2-sol' }),

    [ValidateSet('low', 'medium', 'high', 'xhigh', 'max', 'ultra')]
    [string]$Effort = $(if ($env:DUAL_ENGINE_CODEX_EFFORT) { $env:DUAL_ENGINE_CODEX_EFFORT } else { 'high' }),

    [ValidateSet('read-only', 'workspace-write')]
    [string]$Sandbox = 'read-only',

    [string]$OutputFile = '',

    [switch]$SkipGitCheck,

    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = $utf8NoBom
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom

function Resolve-CodexExe {
    if ($env:DUAL_ENGINE_CODEX_BIN -and (Test-Path $env:DUAL_ENGINE_CODEX_BIN)) {
        return $env:DUAL_ENGINE_CODEX_BIN
    }
    $pkg = Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction SilentlyContinue |
        Sort-Object Version -Descending |
        Select-Object -First 1
    if ($pkg) {
        $candidate = Join-Path $pkg.InstallLocation 'app\resources\codex.exe'
        if (Test-Path $candidate) { return $candidate }
    }
    $fallback = Join-Path $env:USERPROFILE '.codex\.sandbox-bin\codex.exe'
    if (Test-Path $fallback) { return $fallback }
    $cmd = Get-Command codex -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw 'codex.exe not found in DUAL_ENGINE_CODEX_BIN, OpenAI.Codex package, ~/.codex/.sandbox-bin, or PATH.'
}

$codexExe = Resolve-CodexExe
$version = (& $codexExe --version 2>&1) -join ' '

if ($CheckOnly) {
    Write-Output "CODEX_EXE=$codexExe"
    Write-Output "CODEX_VERSION=$version"
    Write-Output "DEFAULT_MODEL=$Model"
    Write-Output "DEFAULT_EFFORT=$Effort"
    exit 0
}

if ($PromptFile) {
    if (-not (Test-Path $PromptFile)) { throw "PromptFile not found: $PromptFile" }
    $Prompt = Get-Content -Encoding UTF8 -Raw $PromptFile
}

if ($Mode -in @('exec', 'resume') -and [string]::IsNullOrWhiteSpace($Prompt)) {
    throw 'Either -Prompt or -PromptFile is required for exec/resume mode.'
}

$argsList = @('exec', '-m', $Model, '-c', "model_reasoning_effort=`"$Effort`"", '-C', $WorkDir, '-s', $Sandbox, '--color', 'never')

if ($SkipGitCheck -or -not (Test-Path (Join-Path $WorkDir '.git'))) {
    $argsList += '--skip-git-repo-check'
}

if ($OutputFile) {
    $outDir = Split-Path -Parent $OutputFile
    if ($outDir -and -not (Test-Path $outDir)) {
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    }
    $argsList += @('-o', $OutputFile)
}

if ($Mode -eq 'review') {
    $argsList += 'review'
    if (-not [string]::IsNullOrWhiteSpace($Prompt)) {
        $argsList += $Prompt
    }
    & $codexExe @argsList
    exit $LASTEXITCODE
}

if ($Mode -eq 'resume') {
    $argsList += @('resume', '--last', '-')
    $Prompt | & $codexExe @argsList
    exit $LASTEXITCODE
}

# Default: exec with UTF-8 prompt passed via stdin ('-') to avoid Windows quoting issues
$argsList += '-'
$Prompt | & $codexExe @argsList
exit $LASTEXITCODE
