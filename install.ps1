<#
OpenDive installer for Windows 10/11. No administrator rights needed. Safe to run again (upgrades in place).

  Double-click "Install OpenDive.cmd", or in PowerShell:
    .\install.ps1                 install, add Start menu + desktop shortcuts, start the setup
    .\install.ps1 -Autostart      also start OpenDive when you sign in
    .\install.ps1 -NoLaunch       do not start it at the end
    .\install.ps1 -Uninstall      remove the shortcuts, the autostart entry and the .venv folder (settings are kept)
#>
param([switch]$Autostart, [switch]$NoLaunch, [switch]$Uninstall)

$ErrorActionPreference = "Stop"
$App = $PSScriptRoot
$Venv = Join-Path $App ".venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"
$VenvPythonW = Join-Path $Venv "Scripts\pythonw.exe"
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"

function Say($text) { Write-Host "==> $text" -ForegroundColor Cyan }

function Invoke-Native {
    # Runs a program and stops the installer if it fails. (Windows PowerShell turns stderr lines into errors otherwise.)
    param([string]$Exe, [string[]]$Arguments, [string]$Problem)
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $Exe @Arguments
    $code = $LASTEXITCODE
    $ErrorActionPreference = $old
    if ($code -ne 0) { throw "$Problem (exit code $code)" }
}

function Test-Python([string]$Exe, [string[]]$Pre) {
    # Full path of a 64-bit Python 3.11 - 3.13, or nothing. The Microsoft Store placeholder "python.exe" fails here too.
    $old = $ErrorActionPreference
    $ErrorActionPreference = "SilentlyContinue"
    $code = "import sys, venv; ok = (3, 11) <= sys.version_info[:2] <= (3, 13) and sys.maxsize > 2**32; print(sys.executable if ok else '')"
    $out = $null
    try { $out = & $Exe @Pre -c $code 2>$null } catch { }
    $ErrorActionPreference = $old
    if ($out) { return ($out | Select-Object -Last 1).Trim() }
}

function Find-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "3.13", "3.12", "3.11") {
            $p = Test-Python "py" @("-$v")
            if ($p) { return $p }
        }
    }
    foreach ($v in "313", "312", "311") {
        foreach ($base in "$env:LOCALAPPDATA\Programs\Python", $env:ProgramFiles) {
            $exe = Join-Path $base "Python$v\python.exe"
            if (Test-Path $exe) {
                $p = Test-Python $exe @()
                if ($p) { return $p }
            }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) { return Test-Python "python" @() }
}

function Stop-OpenDive {
    # Every copy, also an older one from another folder: only one OpenDive can run, and the old one would answer.
    Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" |
        Where-Object { $_.CommandLine -and $_.CommandLine -like "*-m opendive*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Get-ShortcutPaths {
    foreach ($name in "Programs", "DesktopDirectory") {
        $folder = [Environment]::GetFolderPath($name)
        if ($folder) { Join-Path $folder "OpenDive.lnk" }
    }
}

if ($Uninstall) {
    Say "Removing OpenDive"
    Stop-OpenDive
    Get-ShortcutPaths | Where-Object { Test-Path $_ } | ForEach-Object { Remove-Item $_ }
    Remove-ItemProperty -Path $RunKey -Name "OpenDive" -ErrorAction SilentlyContinue
    if (Test-Path $Venv) { Remove-Item $Venv -Recurse -Force }
    Write-Host "Done. Your settings and API key are still in $env:APPDATA\opendive; delete that folder to remove them too."
    exit 0
}

try {
    if ([Environment]::OSVersion.Version.Build -lt 19041) { throw "OpenDive needs Windows 10 version 2004 or newer, or Windows 11." }

    Say "Looking for Python"
    $python = Find-Python
    if (-not $python) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "Python 3.13 is missing. Install it from https://www.python.org/downloads/ and run this again."
        }
        Say "Installing Python 3.13 (for your user only)"
        Invoke-Native "winget" @("install", "--id", "Python.Python.3.13", "--exact", "--scope", "user", "--architecture", "x64",
            "--silent", "--accept-package-agreements", "--accept-source-agreements") "Python could not be installed"
        $python = Find-Python
        if (-not $python) { throw "Python was installed but not found. Close this window and run the installer again." }
    }
    Write-Host "    $python"

    Stop-OpenDive
    if ((Test-Path $VenvPython) -and -not (Test-Python $VenvPython @())) {
        Say "The old environment no longer works (Python was removed or updated): creating it again"
        Remove-Item $Venv -Recurse -Force
    }
    if (-not (Test-Path $VenvPython)) {
        Say "Creating OpenDive's own Python environment"
        Invoke-Native $python @("-m", "venv", $Venv) "The Python environment could not be created"
    }

    Say "Downloading OpenDive's components (a few minutes the first time)"
    Invoke-Native $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--upgrade", "pip") "pip could not be updated"
    Invoke-Native $VenvPython @("-m", "pip", "install", "--disable-pip-version-check", "--quiet", "--upgrade", "--editable", "$App[all]") "The components could not be installed"

    Say "Adding shortcuts"
    $shell = New-Object -ComObject WScript.Shell
    foreach ($path in Get-ShortcutPaths) {
        $s = $shell.CreateShortcut($path)
        $s.TargetPath = $VenvPythonW
        $s.Arguments = "-m opendive"
        $s.WorkingDirectory = $App
        $s.IconLocation = Join-Path $App "opendive\platforms\windows\opendive.ico"
        $s.Description = "Your computer, by voice"
        $s.Save()
    }
    # Pinned to the taskbar or started with Windows from an older folder: use this copy from now on
    $pinned = Join-Path $env:APPDATA "Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar"
    foreach ($file in Get-ChildItem $pinned -Filter "*.lnk" -ErrorAction SilentlyContinue) {
        $s = $shell.CreateShortcut($file.FullName)
        if ($s.Arguments -like "-m opendive*" -and $s.TargetPath -ne $VenvPythonW) {
            $s.TargetPath = $VenvPythonW
            $s.WorkingDirectory = $App
            $s.IconLocation = Join-Path $App "opendive\platforms\windows\opendive.ico"
            $s.Save()
        }
    }
    if ($Autostart -or (Get-ItemProperty -Path $RunKey -Name "OpenDive" -ErrorAction SilentlyContinue)) {
        Set-ItemProperty -Path $RunKey -Name "OpenDive" -Value "`"$VenvPythonW`" -m opendive --background"
    }

    Say "Done"
    if ($NoLaunch) {
        Write-Host "Start OpenDive from the Start menu."
    } else {
        Write-Host "OpenDive is starting. The first time it asks for your OpenAI API key."
        Start-Process -FilePath $VenvPythonW -ArgumentList "-m", "opendive" -WorkingDirectory $App
    }
} catch {
    Write-Host ""
    Write-Host "Installation failed: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
