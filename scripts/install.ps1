[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE '.gemini\config\plugins\antigravity-codex-orchestrator'),
    [switch]$NoRules,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

function Resolve-PhysicalPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    $unresolved = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
    $full = [System.IO.Path]::GetFullPath($unresolved)
    $root = [System.IO.Path]::GetPathRoot($full).TrimEnd('\', '/')
    $tail = New-Object System.Collections.Generic.List[string]
    $probe = $full

    while ($probe -and ($probe.TrimEnd('\', '/') -ne $root) -and (-not (Test-Path -LiteralPath $probe))) {
        $leaf = Split-Path -Path $probe -Leaf
        $parent = Split-Path -Path $probe -Parent
        if (-not $leaf -or $parent -eq $probe) { break }
        $tail.Add($leaf)
        $probe = $parent
    }

    $resolvedBase = $probe
    if (Test-Path -LiteralPath $probe) {
        $item = Get-Item -LiteralPath $probe -Force
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            if ($item.PSObject.Methods['ResolveLinkTarget']) {
                $targetObj = $item.ResolveLinkTarget($true)
                if ($targetObj) { $resolvedBase = $targetObj.FullName }
            } elseif ($item.Target) {
                $rawTarget = if ($item.Target -is [array]) { $item.Target[0] } else { $item.Target }
                if ($rawTarget) {
                    $resolvedBase = if ([System.IO.Path]::IsPathRooted($rawTarget)) {
                        [System.IO.Path]::GetFullPath($rawTarget)
                    } else {
                        [System.IO.Path]::GetFullPath((Join-Path (Split-Path -Path $probe -Parent) $rawTarget))
                    }
                }
            }
        } else {
            $resolvedBase = $item.FullName
        }
    }

    $combined = $resolvedBase
    for ($i = $tail.Count - 1; $i -ge 0; $i--) {
        $combined = Join-Path $combined $tail[$i]
    }
    return [System.IO.Path]::GetFullPath($combined).TrimEnd('\', '/')
}

$RepoRoot = Resolve-PhysicalPath -Path (Join-Path $PSScriptRoot '..')
$ResolvedTarget = Resolve-PhysicalPath -Path $TargetDir
$DriveRoot = ([System.IO.Path]::GetPathRoot($ResolvedTarget)).TrimEnd('\', '/')

if ($ResolvedTarget -eq $DriveRoot) {
    Write-Error "Refusing to install to drive root: $ResolvedTarget"
    exit 1
}

if (
    $ResolvedTarget.Equals($RepoRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
    $RepoRoot.StartsWith("$ResolvedTarget\", [System.StringComparison]::OrdinalIgnoreCase) -or
    $ResolvedTarget.StartsWith("$RepoRoot\", [System.StringComparison]::OrdinalIgnoreCase)
) {
    Write-Error "TargetDir ($ResolvedTarget) cannot overlap with or wrap the source repository ($RepoRoot)."
    exit 1
}

if (Test-Path -LiteralPath $ResolvedTarget) {
    if (-not $Force) {
        Write-Error "Target directory already exists: $ResolvedTarget`nRe-run with -Force to overwrite."
        exit 1
    }

    $existingItems = @(Get-ChildItem -LiteralPath $ResolvedTarget -Force -ErrorAction SilentlyContinue)
    if ($existingItems.Count -gt 0) {
        $manifestPath = Join-Path $ResolvedTarget 'plugin.json'
        $isOwnedPlugin = $false
        if (Test-Path -LiteralPath $manifestPath) {
            try {
                $manifest = Get-Content -LiteralPath $manifestPath -Encoding UTF8 -Raw | ConvertFrom-Json
                if (
                    ($manifest -is [pscustomobject]) -and
                    ($null -ne $manifest.PSObject.Properties['name']) -and
                    ($manifest.name -is [string]) -and
                    ($manifest.name -ceq 'antigravity-codex-orchestrator')
                ) {
                    $isOwnedPlugin = $true
                }
            } catch {
                $isOwnedPlugin = $false
            }
        }
        if (-not $isOwnedPlugin) {
            Write-Error "Refusing -Force overwrite because '$ResolvedTarget' is non-empty and does not belong to antigravity-codex-orchestrator."
            exit 1
        }
    }

    Remove-Item -LiteralPath $ResolvedTarget -Recurse -Force
}

New-Item -ItemType Directory -Path $ResolvedTarget -Force | Out-Null

foreach ($item in @('plugin.json', 'LICENSE', 'README.md')) {
    $src = Join-Path $RepoRoot $item
    if (Test-Path -LiteralPath $src) {
        Copy-Item -LiteralPath $src -Destination (Join-Path $ResolvedTarget $item) -Force
    }
}

$skillsSrc = Join-Path $RepoRoot 'skills'
$skillsDst = Join-Path $ResolvedTarget 'skills'
Copy-Item -LiteralPath $skillsSrc -Destination $skillsDst -Recurse -Force
Get-ChildItem -LiteralPath $skillsDst -Directory -Recurse -Filter '__pycache__' -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

$rulesInstalled = $false
if (-not $NoRules) {
    $rulesSrc = Join-Path $RepoRoot 'rules'
    $rulesDst = Join-Path $ResolvedTarget 'rules'
    if (Test-Path -LiteralPath $rulesSrc) {
        Copy-Item -LiteralPath $rulesSrc -Destination $rulesDst -Recurse -Force
        $rulesInstalled = $true
    }
}

$orchestratorPath = Join-Path $ResolvedTarget 'skills\dual-engine\scripts\orchestrate.py'

Write-Output ''
Write-Output 'Installed antigravity-codex-orchestrator successfully.'
Write-Output "  TargetDir      : $ResolvedTarget"
Write-Output "  RulesInstalled : $rulesInstalled"
Write-Output ''
Write-Output 'Next step (verify Codex CLI discovery):'
Write-Output "  python `"$orchestratorPath`" preflight"
