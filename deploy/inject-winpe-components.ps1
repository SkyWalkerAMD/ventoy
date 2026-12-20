<#
.SYNOPSIS
    Inject WinPE-WMI, WinPE-Scripting, WinPE-NetFX, WinPE-PowerShell, and
    WinPE-StorageWMI into a copy of a Windows Server / Windows 11 ISO's boot.wim
    using Microsoft Windows ADK + WinPE Add-on (DISM).

.DESCRIPTION
    Windows PowerShell 5.1 compatible helper. Requires an elevated Windows host
    with Windows ADK and the matching WinPE Add-on installed. Never modifies the
    source ISO in place; writes a new ISO copy and logs installed packages.

.EXAMPLE
    .\inject-winpe-components.ps1 `
        -SourceIso "D:\ISO\Windows11.iso" `
        -OutputIso "D:\ISO\Windows11-WinPE-Ready.iso" `
        -DryRun
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SourceIso,

    [Parameter(Mandatory = $true)]
    [string]$OutputIso,

    [string]$WorkDir = "",

    [string]$WinPEOCsRoot = "",

    [string]$OscdimgPath = "",

    [string]$LangCode = "en-us",

    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Resolve-FullPath([string]$PathValue) {
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PathValue)
}

if (-not (Test-Path -LiteralPath $SourceIso -PathType Leaf)) {
    throw "Source ISO not found: $SourceIso"
}
$sourceFull = Resolve-FullPath $SourceIso
$outputFull = Resolve-FullPath $OutputIso
if ($sourceFull.Equals($outputFull, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "OutputIso must be a different path from SourceIso (never overwrite the original ISO)."
}
if (Test-Path -LiteralPath $outputFull) {
    throw "OutputIso already exists: $outputFull"
}
$outputParent = Split-Path -Path $outputFull -Parent
if (-not $outputParent -or -not (Test-Path -LiteralPath $outputParent -PathType Container)) {
    throw "OutputIso parent directory does not exist: $outputParent"
}

if (-not $DryRun) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Administrator privileges are required to mount and modify boot.wim."
    }
}

if (-not $WinPEOCsRoot) {
    $candidates = @(
        "C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Windows Preinstallation Environment\amd64\WinPE_OCs"
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c -PathType Container) {
            $WinPEOCsRoot = $c
            break
        }
    }
}
if (-not $OscdimgPath) {
    $candidates = @(
        "C:\Program Files (x86)\Windows Kits\10\Assessment and Deployment Kit\Deployment Tools\amd64\Oscdimg\oscdimg.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c -PathType Leaf) {
            $OscdimgPath = $c
            break
        }
    }
}

$requiredOCs = @(
    "WinPE-WMI",
    "WinPE-Scripting",
    "WinPE-NetFX",
    "WinPE-PowerShell",
    "WinPE-StorageWMI"
)

if (-not $WinPEOCsRoot -or -not (Test-Path -LiteralPath $WinPEOCsRoot -PathType Container)) {
    throw "Windows ADK WinPE_OCs directory not found. Install Windows ADK + WinPE Add-on or pass -WinPEOCsRoot."
}
foreach ($oc in $requiredOCs) {
    $cab = Join-Path $WinPEOCsRoot ($oc + ".cab")
    if (-not (Test-Path -LiteralPath $cab -PathType Leaf)) {
        throw "Missing required WinPE package cab: $cab"
    }
}
if (-not $OscdimgPath -or -not (Test-Path -LiteralPath $OscdimgPath -PathType Leaf)) {
    throw "oscdimg.exe not found. Install Windows ADK Deployment Tools or pass -OscdimgPath."
}

if (-not $WorkDir) {
    $outDrive = [System.IO.Path]::GetPathRoot($outputFull)
    $WorkDir = Join-Path $outDrive ("_tmp-winpe-inject-" + (Get-Date -Format "yyyyMMddHHmmss") + "-" + ([guid]::NewGuid().ToString("N").Substring(0, 8)))
}
$workFull = Resolve-FullPath $WorkDir
if (Test-Path -LiteralPath $workFull) {
    throw "WorkDir already exists: $workFull (refusing to overwrite or delete an existing directory; pass a new empty path)."
}

if ($DryRun) {
    Write-Host "DRY_RUN: SourceIso=$sourceFull"
    Write-Host "DRY_RUN: OutputIso=$outputFull"
    Write-Host "DRY_RUN: WorkDir=$workFull"
    Write-Host "DRY_RUN: WinPEOCsRoot=$WinPEOCsRoot"
    Write-Host "DRY_RUN: OscdimgPath=$OscdimgPath"
    Write-Host "DRY_RUN: Required OCs=$($requiredOCs -join ', ') (Lang=$LangCode)"
    Write-Host "DRY_RUN: Verified all required CAB files and oscdimg.exe exist. No files modified."
    exit 0
}

$isoRoot = Join-Path $workFull "iso"
$mountDir = Join-Path $workFull "mount"
$createdWorkDir = $false
$mounted = $null
$wimMounted = $false
$cleanupSafe = $true
try {
    New-Item -ItemType Directory -Path $workFull -ErrorAction Stop | Out-Null
    $createdWorkDir = $true
    New-Item -ItemType Directory -Path $isoRoot -Force | Out-Null
    New-Item -ItemType Directory -Path $mountDir -Force | Out-Null

    $mounted = Mount-DiskImage -ImagePath $sourceFull -PassThru
    $letter = $null
    for ($i = 0; $i -lt 10; $i++) {
        $vols = @($mounted | Get-Volume | Where-Object { $_.DriveLetter })
        if ($vols.Count -eq 1) {
            $letter = [string]$vols[0].DriveLetter
            break
        }
        if ($vols.Count -gt 1) {
            throw "Expected a single mounted volume for ISO, found $($vols.Count)."
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $letter -or $letter.Length -ne 1) {
        throw "Could not determine a single drive letter for mounted ISO: $sourceFull"
    }
    $drive = $letter + ":\"
    Write-Host "Copying ISO contents from $drive to $isoRoot ..."
    robocopy $drive $isoRoot /E /COPY:DAT /R:2 /W:2 /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed with exit code $LASTEXITCODE"
    }
    Dismount-DiskImage -ImagePath $sourceFull | Out-Null
    $mounted = $null

    $bootWim = Join-Path $isoRoot "sources\boot.wim"
    if (-not (Test-Path -LiteralPath $bootWim -PathType Leaf)) {
        throw "sources\boot.wim not found in source ISO."
    }
    Set-ItemProperty -LiteralPath $bootWim -Name IsReadOnly -Value $false

    $images = @(Get-WindowsImage -ImagePath $bootWim)
    if ($images.Count -lt 1) {
        throw "No images found inside $bootWim"
    }
    foreach ($img in $images) {
        $index = [int]$img.ImageIndex
        Write-Host "Mounting boot.wim index $index ($($img.ImageName)) ..."
        Mount-WindowsImage -ImagePath $bootWim -Index $index -Path $mountDir | Out-Null
        $wimMounted = $true
        foreach ($oc in $requiredOCs) {
            $cab = Join-Path $WinPEOCsRoot ($oc + ".cab")
            Write-Host "  Adding $oc (index $index) ..."
            Add-WindowsPackage -Path $mountDir -PackagePath $cab | Out-Null
            $langDir = Join-Path $WinPEOCsRoot $LangCode
            $langCab = Join-Path $langDir ($oc + "_" + $LangCode + ".cab")
            if (Test-Path -LiteralPath $langCab -PathType Leaf) {
                Add-WindowsPackage -Path $mountDir -PackagePath $langCab | Out-Null
            } else {
                Write-Warning "Language pack cab not found (continuing with base package): $langCab"
            }
        }
        $installed = @(Get-WindowsPackage -Path $mountDir | Where-Object { $_.PackageState -eq 'Installed' })
        foreach ($oc in $requiredOCs) {
            $hit = @($installed | Where-Object { $_.PackageName -like ($oc + "*") })
            if ($hit.Count -eq 0) {
                throw "Verification failed: $oc is not installed in boot.wim index $index"
            }
        }
        Write-Host "Saving and dismounting boot.wim index $index ..."
        Dismount-WindowsImage -Path $mountDir -Save | Out-Null
        $wimMounted = $false
    }

    $etfs = Join-Path $isoRoot "boot\etfsboot.com"
    $efisys = Join-Path $isoRoot "efi\microsoft\boot\efisys.bin"
    if (-not (Test-Path -LiteralPath $etfs -PathType Leaf) -or -not (Test-Path -LiteralPath $efisys -PathType Leaf)) {
        throw "Missing boot\etfsboot.com or efi\microsoft\boot\efisys.bin in ISO tree."
    }
    # Use Start-Process with an explicit ArgumentList string so PS 5.1 does not
    # strip embedded double quotes around paths containing spaces.
    $argLine = ('-m -o -u2 -udfver102 -bootdata:2#p0,e,b"{0}"#pEF,e,b"{1}" "{2}" "{3}"' -f $etfs, $efisys, $isoRoot, $outputFull)
    Write-Host "Building new bootable ISO at $outputFull ..."
    $proc = Start-Process -FilePath $OscdimgPath -ArgumentList $argLine -Wait -PassThru -NoNewWindow
    if ($proc.ExitCode -ne 0) {
        throw "oscdimg.exe failed with exit code $($proc.ExitCode)"
    }
    $hash = (Get-FileHash -LiteralPath $outputFull -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "WINPE_ISO_READY: $outputFull"
    Write-Host "SHA256: $hash"
}
finally {
    if ($wimMounted) {
        try {
            Dismount-WindowsImage -Path $mountDir -Discard | Out-Null
            $wimMounted = $false
        }
        catch {
            $cleanupSafe = $false
            Write-Warning "Failed to discard mounted WIM at $mountDir; leaving $workFull intact for manual cleanup: $_"
        }
    }
    if ($mounted) {
        Dismount-DiskImage -ImagePath $sourceFull -ErrorAction SilentlyContinue | Out-Null
    }
    if ($createdWorkDir -and $cleanupSafe -and (Test-Path -LiteralPath $workFull)) {
        Remove-Item -LiteralPath $workFull -Recurse -Force -ErrorAction SilentlyContinue
    }
}
