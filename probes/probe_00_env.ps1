[CmdletBinding()]
param(
    [string]$SearchRoot,
    [string]$ReportPath
)

$ErrorActionPreference = 'Stop'
if (-not $ReportPath) {
    $ReportPath = Join-Path $PSScriptRoot 'probe_00_env_report.txt'
}
if (-not $SearchRoot) {
    $programFiles = $env:ProgramW6432
    if (-not $programFiles) { $programFiles = $env:ProgramFiles }
    $SearchRoot = Join-Path $programFiles 'Autodesk'
}

function ConvertFrom-PeRva {
    param([long]$Rva, [object[]]$Sections, [long]$HeaderSize)

    if ($Rva -lt $HeaderSize) { return $Rva }
    foreach ($section in $Sections) {
        $relative = $Rva - $section.Address
        if ($relative -ge 0 -and $relative -lt $section.Size) {
            return $section.Offset + $relative
        }
    }
    throw 'PE address does not point to file data.'
}

function Get-PeInfo {
    param([string]$Path)

    $arch = 'unknown'
    $imports = [System.Collections.Generic.List[string]]::new()
    $failure = ''
    $stream = $null
    $reader = $null
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        $reader = [System.IO.BinaryReader]::new($stream)
        if ($reader.ReadUInt16() -ne 0x5A4D) { throw 'Missing DOS header.' }
        $stream.Position = 0x3C
        $peOffset = [long]$reader.ReadUInt32()
        $stream.Position = $peOffset
        if ($reader.ReadUInt32() -ne 0x4550) { throw 'Missing PE signature.' }
        $arch = switch ($reader.ReadUInt16()) {
            0x8664 { 'x64' }
            0x014C { 'x86' }
            0xAA64 { 'arm64' }
            default { 'unknown' }
        }
        $sectionCount = $reader.ReadUInt16()
        $stream.Position = $peOffset + 20
        $optionalSize = $reader.ReadUInt16()
        $optionalOffset = $peOffset + 24
        $stream.Position = $optionalOffset
        switch ($reader.ReadUInt16()) {
            0x10B { $directoryOffset = 96; $imageBaseOffset = 28; $is64 = $false }
            0x20B { $directoryOffset = 112; $imageBaseOffset = 24; $is64 = $true }
            default { throw 'Unknown PE optional header.' }
        }
        if ($optionalSize -lt $directoryOffset) { throw 'Truncated PE optional header.' }
        $stream.Position = $optionalOffset + $imageBaseOffset
        if ($is64) { $imageBase = $reader.ReadUInt64() } else { $imageBase = $reader.ReadUInt32() }
        $stream.Position = $optionalOffset + 60
        $headerSize = $reader.ReadUInt32()
        $stream.Position = $optionalOffset + $directoryOffset - 4
        $directoryCount = $reader.ReadUInt32()

        $sections = @(
            for ($i = 0; $i -lt $sectionCount; $i++) {
                $stream.Position = $optionalOffset + $optionalSize + 40 * $i + 12
                [pscustomobject]@{
                    Address = [long]$reader.ReadUInt32()
                    Size = [long]$reader.ReadUInt32()
                    Offset = [long]$reader.ReadUInt32()
                }
            }
        )

        # Data directories 1 and 13 contain normal and delay-load imports.
        foreach ($index in 1, 13) {
            if ($directoryCount -le $index -or $optionalSize -lt ($directoryOffset + 8 * ($index + 1))) {
                continue
            }
            $stream.Position = $optionalOffset + $directoryOffset + 8 * $index
            $tableRva = $reader.ReadUInt32()
            $tableSize = $reader.ReadUInt32()
            if ($tableRva -eq 0 -or $tableSize -eq 0) { continue }
            $table = ConvertFrom-PeRva $tableRva $sections $headerSize
            if ($index -eq 1) { $entrySize = 20; $nameOffset = 12 }
            else { $entrySize = 32; $nameOffset = 4 }
            $end = [Math]::Min($table + $tableSize, $stream.Length)
            for ($entry = $table; $entry + $entrySize -le $end; $entry += $entrySize) {
                $stream.Position = $entry
                $attributes = $reader.ReadUInt32()
                $stream.Position = $entry + $nameOffset
                $nameRva = [long]$reader.ReadUInt32()
                if ($nameRva -eq 0) { break }
                if ($index -eq 13 -and ($attributes -band 1) -eq 0) {
                    $nameRva -= [long]$imageBase
                    if ($nameRva -le 0) { throw 'Invalid delay-load import name address.' }
                }
                $stream.Position = ConvertFrom-PeRva $nameRva $sections $headerSize
                $bytes = $reader.ReadBytes(260)
                $length = [Array]::IndexOf([Array]$bytes, [byte]0)
                if ($length -le 0) { throw 'Invalid PE import name.' }
                $name = [System.Text.Encoding]::ASCII.GetString($bytes, 0, $length)
                if ($name -match '^python3[^\\/]*\.dll$') { $imports.Add($name) }
            }
        }
    } catch {
        $failure = $_.Exception.Message
    } finally {
        if ($reader) { $reader.Dispose() }
        elseif ($stream) { $stream.Dispose() }
    }
    [pscustomobject]@{ Architecture = $arch; Imports = $imports.ToArray(); Error = $failure }
}

function Get-ModuleSummary {
    param([System.IO.FileInfo]$Module, [System.IO.FileInfo[]]$Dlls)

    $pe = Get-PeInfo $Module.FullName
    $evidence = [System.Collections.Generic.List[string]]::new()
    $versions = @(
        foreach ($name in $pe.Imports) {
            if ($name -match '^python(3\d+t?)(?<debug>_d)?\.dll$') {
                $evidence.Add("PE import: $name")
                'cp' + $Matches[1] + $Matches['debug']
            }
        }
        if ($Module.Name -match '\.cp(3\d+t?)(?<debug>d)?[-.]') {
            $evidence.Add("file tag: cp$($Matches[1])$($Matches['debug'])")
            if ($Matches['debug']) { 'cp' + $Matches[1] + '_d' }
            else { 'cp' + $Matches[1] }
        }
    )
    $versions = @($versions | Sort-Object -Unique)
    if ($pe.Error) { $evidence.Add("PE read: $($pe.Error)") }
    $adjacent = @(
        foreach ($dll in $Dlls) {
            if ($dll.DirectoryName -eq $Module.DirectoryName -and $dll.Name -match '^python(3\d+t?)(_d)?\.dll$') {
                'cp' + $Matches[1] + $Matches[2]
            }
        }
    )
    $adjacent = @($adjacent | Sort-Object -Unique)
    if ($versions.Count -gt 1) {
        $abi = "ABI=conflict $($versions -join ', ')"
    } elseif ($versions.Count -eq 1) {
        $abi = "ABI=$($versions[0])"
    } elseif ($adjacent.Count -eq 1) {
        $abi = "ABI candidate=$($adjacent[0])"
        $evidence.Add('same-directory DLL')
    } else {
        $abi = 'ABI=unknown'
        if ($adjacent.Count -gt 1) { $evidence.Add("same-directory DLLs: $($adjacent -join ', ')") }
    }
    if ($pe.Imports -contains 'python3.dll') { $evidence.Add('PE import: python3.dll (stable ABI)') }
    if ($evidence.Count) { $abi += " ($($evidence -join '; '))" }
    "$($Module.FullName) | arch=$($pe.Architecture) | $abi"
}

function Add-Category {
    param([string]$Title, [string[]]$Entries, [int]$Limit)

    $lines.Add("$Title [$($Entries.Count)]")
    foreach ($entry in ($Entries | Select-Object -First $Limit)) { $lines.Add("  $entry") }
    if ($Entries.Count -gt $Limit) { $script:omitted += $Entries.Count - $Limit }
}

$lines = [System.Collections.Generic.List[string]]::new()
$lines.Add('Alias Model Diff | M0a environment probe')
$os = $null
try { $os = Get-CimInstance -ClassName Win32_OperatingSystem } catch {}
if ($os) {
    $lines.Add("OS: $($os.Caption) | version=$($os.Version) | build=$($os.BuildNumber) | arch=$($os.OSArchitecture)")
} else {
    $lines.Add("OS: $([Environment]::OSVersion.VersionString) | 64-bit=$([Environment]::Is64BitOperatingSystem)")
}
try {
    $memoryBytes = (Get-CimInstance -ClassName Win32_ComputerSystem).TotalPhysicalMemory
    $lines.Add(('RAM: {0:0.0} GiB' -f ($memoryBytes / 1GB)))
} catch {
    $lines.Add('RAM: unavailable')
}
$lines.Add("Autodesk root: $SearchRoot")

$folders = [System.Collections.Generic.Stack[System.IO.DirectoryInfo]]::new()
$pyds = [System.Collections.Generic.List[System.IO.FileInfo]]::new()
$dlls = [System.Collections.Generic.List[System.IO.FileInfo]]::new()
$executables = [System.Collections.Generic.List[System.IO.FileInfo]]::new()
$examples = [System.Collections.Generic.List[System.IO.FileInfo]]::new()
$apiFolders = [System.Collections.Generic.List[System.IO.DirectoryInfo]]::new()
$installFolders = [System.Collections.Generic.List[System.IO.DirectoryInfo]]::new()
$scanErrors = 0
$skippedLinks = 0
$root = $null
try {
    $root = Get-Item -LiteralPath $SearchRoot -Force
    if ($root -isnot [System.IO.DirectoryInfo]) { throw 'Autodesk root is not a directory.' }
    if ($root.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'Autodesk root is a reparse point.' }
    $folders.Push($root)
} catch {
    $lines.Add("WARN: Cannot scan Autodesk root. $($_.Exception.Message)")
}
while ($folders.Count) {
    $folder = $folders.Pop()
    try { $children = Get-ChildItem -LiteralPath $folder.FullName -Force }
    catch { $scanErrors++; continue }
    foreach ($child in $children) {
        if ($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            $skippedLinks++
            continue
        }
        if ($child.PSIsContainer) {
            $folders.Push($child)
            if ($child.Name -eq 'python_api') { $apiFolders.Add($child) }
            if ($folder.FullName -eq $root.FullName -and $child.Name -match '^Alias') {
                $installFolders.Add($child)
            }
            continue
        }
        switch -Wildcard ($child.Name) {
            'alias_api_om*.pyd' {
                $pyds.Add($child)
                $install = $folder
                while ($install.Parent -and $install.Parent.FullName -ne $root.FullName -and $install.FullName -ne $root.FullName) {
                    $install = $install.Parent
                }
                $installFolders.Add($install)
            }
            'python3*.dll' { $dlls.Add($child) }
            'python*.exe' { $executables.Add($child) }
            'open_model.py' { $examples.Add($child) }
        }
    }
}
$lines.Add("Scan: $scanErrors unreadable directories, $skippedLinks reparse points skipped")
if (-not $pyds.Count) { $lines.Add('WARN: No OpenModel .pyd found under this root.') }

$omitted = 0
$targetOrder = @{ Expression = { $_.FullName -notmatch '[\\/]Alias[^\\/]*2027' } }
$primaryModuleOrder = @{ Expression = { $_.Name -ne 'alias_api_om.pyd' } }
$orderedPyds = @($pyds | Sort-Object -Property $targetOrder, $primaryModuleOrder, FullName)
$moduleDirs = @($orderedPyds | ForEach-Object { $_.DirectoryName })
$dllOrder = @{ Expression = { $_.DirectoryName -notin $moduleDirs } }
$orderedDlls = @($dlls | Sort-Object -Property $dllOrder, $targetOrder, FullName)

Add-Category 'Alias installs' @($installFolders | Sort-Object -Property $targetOrder, FullName -Unique | ForEach-Object FullName) 4
$moduleSummaries = @(foreach ($module in ($orderedPyds | Select-Object -First 6)) {
    Get-ModuleSummary $module $orderedDlls
})
$lines.Add("OpenModel modules [$($orderedPyds.Count)]")
foreach ($summary in $moduleSummaries) { $lines.Add("  $summary") }
$omitted += $orderedPyds.Count - $moduleSummaries.Count
Add-Category 'Python DLLs' @($orderedDlls | ForEach-Object FullName) 5
Add-Category 'Python executables' @($executables | Sort-Object -Property $targetOrder, FullName | ForEach-Object FullName) 4
Add-Category 'OpenModel examples' @($examples | Sort-Object -Property $targetOrder, FullName | ForEach-Object FullName) 3
Add-Category 'Python API directories' @($apiFolders | Sort-Object -Property $targetOrder, FullName | ForEach-Object FullName) 3
if ($omitted) { $lines.Add("Omitted $omitted result(s) to fit the report.") }

$encoding = [System.Text.UTF8Encoding]::new($false)
for ($i = 0; $i -lt $lines.Count; $i++) {
    $lines[$i] = $lines[$i] -replace '[\r\n]', ' '
}
if ($encoding.GetByteCount(($lines -join "`r`n") + "`r`n") -gt 16KB) {
    for ($i = 0; $i -lt $lines.Count; $i++) {
        $line = $lines[$i]
        if ($line.Length -gt 130) {
            $lines[$i] = $line.Substring(0, 60) + ' ... ' + $line.Substring($line.Length - 65)
        }
    }
    $lines.Add('Long report lines abbreviated to fit the UTF-8 byte limit.')
}
try {
    [System.IO.File]::WriteAllLines($ReportPath, $lines, $encoding)
} catch {
    try {
        $ReportPath = Join-Path ([System.IO.Path]::GetTempPath()) 'probe_00_env_report.txt'
        [System.IO.File]::WriteAllLines($ReportPath, $lines, $encoding)
    } catch {
        $lines | Write-Output
        Write-Error "Could not save the environment report. $($_.Exception.Message)"
        exit 1
    }
}
$lines | Write-Output
Write-Output "Report saved: $ReportPath"
