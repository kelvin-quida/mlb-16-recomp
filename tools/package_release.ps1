<#
.SYNOPSIS
    Package a clean Windows x64 release archive for MLB 16 Recomp.

.DESCRIPTION
    Enforces release hygiene before creating dist\MLB16Recomp-<Version>-win64.zip:
      1. Fails if ps3recomp has uncommitted changes or if its HEAD does not match
         the submodule commit pinned by this repository (override with -AllowDirty
         only for local test zips).
      2. Fails if MLB16Recomp.exe is missing or older than ps3recomp HEAD.
      3. Embeds BUILD_INFO.txt recording the exact app and ps3recomp commits.
      4. Prints the ready-to-paste `Runtime: ps3recomp @ <hash>` note and checks
         RELEASE_NOTES.md if present.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Version,
    [string]$BuildDir = "build",
    [string]$LauncherBuildDir = "build_launcher",
    [string]$DistRoot = "dist",
    [string]$PythonEmbedVersion = "3.13.3",
    [string]$PythonEmbedZip = "",
    [switch]$SkipPythonEmbed,
    [switch]$AllowDirty
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot

function Invoke-Git {
    param([string[]]$GitArgs)
    $out = & git @GitArgs 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "git $($GitArgs -join ' ') failed: $($out -join "`n")"
    }
    return ($out -join "`n").TrimEnd()
}

function Assert-ReleaseClean {
    param(
        [string]$SubmodulePath,
        [string]$ExePath,
        [switch]$AllowDirtyBuild
    )

    $subDirty = Invoke-Git @("-C", $SubmodulePath, "status", "--porcelain")
    if ($subDirty -and -not $AllowDirtyBuild) {
        throw "Submodule '$SubmodulePath' has uncommitted changes. Commit/push '$SubmodulePath' first or pass -AllowDirty for a local test zip."
    }

    $subStatus = Invoke-Git @("submodule", "status", $SubmodulePath)
    $prefix = if ($subStatus.Length -gt 0) { $subStatus.Substring(0, 1) } else { "" }
    if (($prefix -eq "+" -or $prefix -eq "-" -or $prefix -eq "U") -and -not $AllowDirtyBuild) {
        throw "Submodule '$SubmodulePath' HEAD does not match the commit pinned by this repo ('$subStatus'). Run 'git add $SubmodulePath && git commit' first, or pass -AllowDirty."
    }

    $appDirty = & git status --porcelain --untracked-files=no 2>&1
    if ($LASTEXITCODE -eq 0 -and $appDirty) {
        Write-Warning "Repository has uncommitted tracked changes:`n$($appDirty -join "`n")"
    }

    $subCommitIso = Invoke-Git @("-C", $SubmodulePath, "show", "-s", "--format=%cI", "HEAD")
    $subCommitUtc = [DateTimeOffset]::Parse($subCommitIso).UtcDateTime
    $exeUtc = (Get-Item -LiteralPath $ExePath).LastWriteTimeUtc
    if ($exeUtc -lt $subCommitUtc) {
        $msg = "Executable '$ExePath' ($($exeUtc.ToString('u'))) is older than '$SubmodulePath' HEAD ($($subCommitUtc.ToString('u'))). Rebuild before packaging."
        if (-not $AllowDirtyBuild) {
            throw $msg
        }
        Write-Warning $msg
    }

    return [pscustomobject]@{
        AppCommit     = Invoke-Git @("rev-parse", "--short", "HEAD")
        SubShort      = Invoke-Git @("-C", $SubmodulePath, "rev-parse", "--short", "HEAD")
        SubFull       = Invoke-Git @("-C", $SubmodulePath, "rev-parse", "HEAD")
        SubBranch     = (& git -C $SubmodulePath symbolic-ref --short -q HEAD 2>$null | Out-String).Trim()
        SubDirty      = [bool]$subDirty
        SubMismatched = ($prefix -eq "+" -or $prefix -eq "-" -or $prefix -eq "U")
    }
}

Push-Location $ProjectRoot
try {
    $pkgName = "MLB16Recomp-$Version-win64"
    $pkgDir  = Join-Path $DistRoot $pkgName
    $zipPath = Join-Path $DistRoot "$pkgName.zip"

    $recompExe = Join-Path $BuildDir "MLB16Recomp.exe"
    if (-not (Test-Path -LiteralPath $recompExe)) {
        throw "Missing $recompExe. Build the main project first."
    }

    $info = Assert-ReleaseClean -SubmodulePath "ps3recomp" -ExePath $recompExe -AllowDirtyBuild:$AllowDirty

    if (Test-Path -LiteralPath $pkgDir) { Remove-Item -Recurse -Force -LiteralPath $pkgDir }
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -Force -LiteralPath $zipPath }

    New-Item -ItemType Directory -Force (Join-Path $pkgDir "gamedata\trophies") | Out-Null
    New-Item -ItemType Directory -Force (Join-Path $pkgDir "vfs\dev_hdd0") | Out-Null
    New-Item -ItemType Directory -Force (Join-Path $pkgDir "vfs\dev_hdd1") | Out-Null
    New-Item -ItemType Directory -Force (Join-Path $pkgDir "vfs\game") | Out-Null

    Copy-Item -LiteralPath $recompExe -Destination $pkgDir -Force
    $launcherExe = Join-Path $LauncherBuildDir "MLB16Launcher.exe"
    if (Test-Path -LiteralPath $launcherExe) {
        Copy-Item -LiteralPath $launcherExe -Destination $pkgDir -Force
    }

    if (-not (Test-Path -LiteralPath "LICENSE")) {
        throw "Missing required document 'LICENSE'."
    }
    Copy-Item -LiteralPath "LICENSE" -Destination $pkgDir -Force
    $releaseReadme = if (Test-Path -LiteralPath "README_RELEASE.md") { "README_RELEASE.md" } else { "README.md" }
    if (-not (Test-Path -LiteralPath $releaseReadme)) {
        throw "Missing required document '$releaseReadme'."
    }
    Copy-Item -LiteralPath $releaseReadme -Destination (Join-Path $pkgDir "README.md") -Force
    foreach ($optDoc in @("recomplauncher.json", "RELEASE_NOTES.md", "THIRD_PARTY_NOTICES.md")) {
        if (Test-Path -LiteralPath $optDoc) {
            Copy-Item -LiteralPath $optDoc -Destination $pkgDir -Force
        }
    }
    if (Test-Path -LiteralPath "ps3recomp\LICENSE") {
        Copy-Item -LiteralPath "ps3recomp\LICENSE" -Destination (Join-Path $pkgDir "ps3recomp-LICENSE.txt") -Force
    }

    $trackedBats = @(& git ls-files "Play_MLB16*.bat" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $trackedBats.Count -gt 0) {
        foreach ($bat in $trackedBats) {
            if (Test-Path -LiteralPath $bat) {
                Copy-Item -LiteralPath $bat -Destination $pkgDir -Force
            }
        }
    } else {
        foreach ($bat in @("Play_MLB16.bat", "Play_MLB16_Online.bat")) {
            if (Test-Path -LiteralPath $bat) {
                Copy-Item -LiteralPath $bat -Destination $pkgDir -Force
            }
        }
    }

    # Include local online server scripts only (never server/content/ or server/profiles/)
    $bundledPythonLabel = "none (-SkipPythonEmbed)"
    if (Test-Path -LiteralPath "server") {
        $srvDst = Join-Path $pkgDir "server"
        New-Item -ItemType Directory -Force $srvDst | Out-Null
        Get-ChildItem -LiteralPath "server" -File -Filter "*.py" | Where-Object { $_.Name -notlike "test_*.py" } | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $srvDst -Force
        }
        $srvGitIgnore = Join-Path "server" ".gitignore"
        if (Test-Path -LiteralPath $srvGitIgnore) {
            Copy-Item -LiteralPath $srvGitIgnore -Destination $srvDst -Force
        }

        if (-not $SkipPythonEmbed) {
            $cacheDir = Join-Path $DistRoot ".cache"
            $pyZipName = "python-$PythonEmbedVersion-embed-amd64.zip"
            $pyZipPath = if ($PythonEmbedZip -and (Test-Path -LiteralPath $PythonEmbedZip)) {
                $PythonEmbedZip
            } else {
                Join-Path $cacheDir $pyZipName
            }
            if (-not (Test-Path -LiteralPath $pyZipPath)) {
                New-Item -ItemType Directory -Force $cacheDir | Out-Null
                $pyUrl = "https://www.python.org/ftp/python/$PythonEmbedVersion/$pyZipName"
                Write-Host "Downloading official Python embeddable runtime: $pyUrl" -ForegroundColor Cyan
                [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
                Invoke-WebRequest -Uri $pyUrl -OutFile $pyZipPath -UseBasicParsing
            }
            $pyDst = Join-Path $srvDst "python"
            New-Item -ItemType Directory -Force $pyDst | Out-Null
            Expand-Archive -LiteralPath $pyZipPath -DestinationPath $pyDst -Force
            Get-ChildItem -LiteralPath $pyDst -File -Filter "python*._pth" | ForEach-Object {
                $pthLines = @(Get-Content -LiteralPath $_.FullName)
                if ($pthLines -notcontains "..") {
                    $pthLines += ".."
                    Set-Content -LiteralPath $_.FullName -Value $pthLines -Encoding ascii
                }
            }
            $bundledPythonLabel = "$PythonEmbedVersion-embed-amd64"
            Write-Host "Bundled Python $PythonEmbedVersion embeddable into server\python\" -ForegroundColor Cyan
        }
    }
    if (Test-Path -LiteralPath "docs\ONLINE_SERVER.md") {
        $docsDst = Join-Path $pkgDir "docs"
        New-Item -ItemType Directory -Force $docsDst | Out-Null
        Copy-Item -LiteralPath "docs\ONLINE_SERVER.md" -Destination $docsDst -Force
    }

    $runtimeState = if ($info.SubDirty -or $info.SubMismatched) { "dirty (-AllowDirty)" } else { "clean" }
    $branchLabel  = if ($info.SubBranch) { $info.SubBranch } else { "detached" }
    $buildInfo = @(
        "Project: MLB16Recomp"
        "Version: $Version"
        "AppCommit: $($info.AppCommit)"
        "Runtime: ps3recomp @ $($info.SubShort) ($($info.SubFull))"
        "RuntimeBranch: $branchLabel"
        "RuntimeState: $runtimeState"
        "BundledPython: $bundledPythonLabel"
        "BuiltAtUTC: $((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))"
    )
    Set-Content -LiteralPath (Join-Path $pkgDir "BUILD_INFO.txt") -Value $buildInfo -Encoding utf8

    if (Test-Path -LiteralPath "RELEASE_NOTES.md") {
        $rn = Get-Content -LiteralPath "RELEASE_NOTES.md" -Raw
        if ($rn -notmatch [regex]::Escape($info.SubShort)) {
            Write-Warning "RELEASE_NOTES.md does not mention ps3recomp commit '$($info.SubShort)'. Suggested line: Runtime: ps3recomp @ $($info.SubShort)"
        }
    }

    & python -c @"
import os, sys, zipfile
root, zip_path = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for cur, dirs, files in os.walk(root):
        rel_dir = os.path.relpath(cur, root)
        if not dirs and not files and rel_dir != '.':
            zf.writestr(zipfile.ZipInfo(rel_dir.replace('\\', '/') + '/'), '')
        for f in sorted(files):
            fp = os.path.join(cur, f)
            zf.write(fp, os.path.relpath(fp, root).replace('\\', '/'))
print(f'Packaged {zip_path} ({os.path.getsize(zip_path)} bytes)')
"@ $pkgDir $zipPath
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    $sha = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLower()
    Write-Host "Runtime: ps3recomp @ $($info.SubShort) ($branchLabel, $runtimeState)" -ForegroundColor Cyan
    Write-Host "SHA256 : $sha" -ForegroundColor Green
} finally {
    Pop-Location
}
