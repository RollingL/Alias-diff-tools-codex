$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = 'Select a representative Alias .wire model'
$dialog.Filter = 'Alias model (*.wire)|*.wire'
$dialog.CheckFileExists = $true
try {
    if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 0 }
    $model = $dialog.FileName
} finally {
    $dialog.Dispose()
}

$exe = Join-Path $PSScriptRoot 'amd_probe\amd_probe.exe'
$out = Join-Path $PSScriptRoot 'probe_out'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw 'amd_probe.exe is missing. Extract the complete ZIP before running the probe.'
}
& $exe --real-wire $model --out $out --checks P01 P02 P09 P10 P12 P15 P16 P17 P18 P19
exit $LASTEXITCODE
