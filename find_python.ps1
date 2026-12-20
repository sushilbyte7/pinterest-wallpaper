# Finds a real Python 3.9+ python.exe on this PC.
#
# Why this exists: Python can be installed but not on PATH, and Windows
# often puts a Microsoft Store stub named python.exe on PATH that is not
# real Python (running it just opens the Store). So we search in order:
#   1. python on PATH (all matches, Store stub rejected)
#   2. the py launcher (py -3)
#   3. registry: HKCU/HKLM SOFTWARE\Python\PythonCore\*\InstallPath
#   4. common install folders (per-user, Program Files, C:\Python3*)
#   5. Anaconda/Miniconda folders (user profile and C:\ProgramData)
#   6. last resort: any python.exe under %LOCALAPPDATA%\Programs
# Every candidate must actually run and report Python 3.9 or newer.
#
# Usage:
#   . .\find_python.ps1          # load functions (Find-Python etc.)
#   .\find_python.ps1 -PrintPath # print the found python.exe path,
#                                # or an explanation + exit code 1
param([switch]$PrintPath)

function Test-StoreStubPath {
    param([AllowEmptyString()][string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $false }
    $normalized = ($Path -replace '/', '\').ToLowerInvariant()
    return $normalized.Contains('\microsoft\windowsapps\')
}

function ConvertFrom-PythonVersionText {
    param([AllowEmptyString()][string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $m = [regex]::Match($Text, 'Python\s+(\d+)\.(\d+)(?:\.(\d+))?')
    if (-not $m.Success) { return $null }
    $patch = 0
    if ($m.Groups[3].Success) { $patch = [int]$m.Groups[3].Value }
    return [version]("$($m.Groups[1].Value).$($m.Groups[2].Value).$patch")
}

function Test-PythonCandidate {
    param([AllowEmptyString()][string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $false }
    if (Test-StoreStubPath $Path) { return $false }
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $output = $null
    $exitCode = 1
    try {
        $ErrorActionPreference = 'Continue'
        $output = (& $Path --version 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    } catch {
        return $false
    }
    if ($exitCode -ne 0) { return $false }
    $version = ConvertFrom-PythonVersionText $output
    if ($null -eq $version) { return $false }
    return ($version -ge [version]'3.9.0')
}

function Get-PythonCandidates {
    $candidates = New-Object System.Collections.Generic.List[string]
    $seen = @{}
    $add = {
        param([string]$Path)
        if ([string]::IsNullOrWhiteSpace($Path)) { return }
        $key = $Path.Trim().ToLowerInvariant()
        if (-not $seen.ContainsKey($key)) {
            $seen[$key] = $true
            $candidates.Add($Path.Trim())
        }
    }

    # 1. python on PATH (every match: the first may be the Store stub,
    #    a real install may be further down PATH).
    foreach ($cmd in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        & $add $cmd.Source
    }

    # 2. The py launcher: ask it where its Python 3 lives.
    $py = Get-Command py -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py -and -not (Test-StoreStubPath $py.Source)) {
        try {
            $ErrorActionPreference = 'Continue'
            # No Select-Object here: stopping the pipeline early can
            # leave $LASTEXITCODE unset, which would reject a good py.
            $out = @(& $py.Source -3 -c "import sys; print(sys.executable)" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $out.Count -gt 0) {
                & $add ([string]$out[0])
            }
        } catch {}
    }

    # 3. Registry: HKCU then HKLM (incl. 32-bit WOW6432Node view),
    #    newest version first.
    foreach ($coreKey in @(
        'HKCU:\SOFTWARE\Python\PythonCore',
        'HKLM:\SOFTWARE\Python\PythonCore',
        'HKCU:\SOFTWARE\WOW6432Node\Python\PythonCore',
        'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore'
    )) {
        $versionKeys = @(Get-ChildItem $coreKey -ErrorAction SilentlyContinue |
            Sort-Object {
                $m = [regex]::Match($_.PSChildName, '(\d+)\.(\d+)')
                if ($m.Success) { [version]("$($m.Groups[1].Value).$($m.Groups[2].Value)") }
                else { [version]'0.0' }
            } -Descending)
        foreach ($versionKey in $versionKeys) {
            $install = Get-ItemProperty -Path "Registry::$($versionKey.Name)\InstallPath" `
                -ErrorAction SilentlyContinue
            if (-not $install) { continue }
            if ($install.ExecutablePath) {
                & $add ([string]$install.ExecutablePath)
            } elseif ($install.'(default)') {
                & $add (Join-Path ([string]$install.'(default)') 'python.exe')
            }
        }
    }

    # 4. Common install folders, newest first. Join-Path chains (not
    #    backslash strings) so the same code also runs in tests on
    #    non-Windows PowerShell; on Windows the result is identical.
    $patterns = @()
    if ($env:LOCALAPPDATA) {
        $patterns += Join-Path (Join-Path (Join-Path (Join-Path $env:LOCALAPPDATA 'Programs') 'Python') 'Python3*') 'python.exe'
    }
    $patterns += 'C:\Program Files\Python3*\python.exe'
    $patterns += 'C:\Program Files (x86)\Python3*\python.exe'
    $patterns += 'C:\Python3*\python.exe'
    foreach ($pattern in $patterns) {
        $found = @(Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue |
            Sort-Object {
                $m = [regex]::Match($_.Directory.Name, 'Python(\d)(\d+)')
                if ($m.Success) { [version]("$($m.Groups[1].Value).$($m.Groups[2].Value)") }
                else { [version]'0.0' }
            } -Descending)
        foreach ($file in $found) { & $add $file.FullName }
    }

    # 5. Anaconda / Miniconda (base environment python.exe).
    $condaPaths = @()
    if ($env:USERPROFILE) {
        $condaPaths += Join-Path (Join-Path $env:USERPROFILE 'anaconda3') 'python.exe'
        $condaPaths += Join-Path (Join-Path $env:USERPROFILE 'miniconda3') 'python.exe'
    }
    $condaPaths += 'C:\ProgramData\anaconda3\python.exe'
    $condaPaths += 'C:\ProgramData\miniconda3\python.exe'
    foreach ($conda in $condaPaths) {
        & $add $conda
    }

    return $candidates
}

function Get-BroadPythonCandidates {
    # 6. Last resort only (recursive search can be slow, so Find-Python
    #    runs this only when nothing above worked): any python.exe
    #    anywhere under %LOCALAPPDATA%\Programs, shallowest first.
    if (-not $env:LOCALAPPDATA) { return @() }
    $programs = Join-Path $env:LOCALAPPDATA 'Programs'
    if (-not (Test-Path -LiteralPath $programs)) { return @() }
    $found = @(Get-ChildItem -Path $programs -Recurse -Filter 'python.exe' `
        -ErrorAction SilentlyContinue |
        Sort-Object @{ Expression = { $_.FullName.Split([char[]]@('\', '/')).Count } },
                    @{ Expression = { $_.FullName }; Descending = $true })
    return @($found | ForEach-Object { $_.FullName })
}

function Find-Python {
    foreach ($candidate in (Get-PythonCandidates)) {
        if (Test-PythonCandidate $candidate) { return $candidate }
    }
    foreach ($candidate in (Get-BroadPythonCandidates)) {
        if (Test-PythonCandidate $candidate) { return $candidate }
    }
    return $null
}

function Get-PythonNotFoundMessage {
    return @"
Python 3.9 or newer was not found on this PC.

Checked, in order:
  1. python on PATH (the Microsoft Store stub does not count)
  2. the py launcher (py -3)
  3. the registry (HKCU/HKLM SOFTWARE\Python\PythonCore)
  4. common folders: %LOCALAPPDATA%\Programs\Python, C:\Program Files\Python3*, C:\Python3*
  5. Anaconda/Miniconda folders in your user profile and C:\ProgramData
  6. any python.exe under %LOCALAPPDATA%\Programs

How to fix:
  - Open Command Prompt, run:  where python
    and tell Muse the exact output (even if it says it cannot find it).
  - Also check the Start menu: search for Python. If a "Python 3.x" app
    or folder shows up, tell Muse the exact name you see.
  - The clean fix: reinstall Python from https://www.python.org/downloads/
    and tick "Add python.exe to PATH" during install, then run
    install.bat again.
"@
}

if ($PrintPath) {
    $found = Find-Python
    if ($found) {
        Write-Output $found
        exit 0
    }
    Write-Output (Get-PythonNotFoundMessage)
    exit 1
}
