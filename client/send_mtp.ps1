# A file to the console's SD card over USB: Windows shows a console that runs an MTP
# responder (DBI, haze) as a portable device; the shell copies to it.
# It says a word a line, which the caller puts in the user's language: found; replacing;
# copying; sent; or, with exit code 1: none, folder, kept, time.
param([string]$File, [switch]$Check)
[Console]::OutputEncoding = [Text.Encoding]::UTF8
function Stop-With($word) { Write-Output $word; exit 1 }
$shell = New-Object -ComObject Shell.Application
$sd = $null
foreach ($dev in $shell.NameSpace(17).Items()) {
    if ($dev.Path -notmatch 'vid_057e') { continue }          # Nintendo's
    foreach ($store in $dev.GetFolder.Items()) {
        if (-not $store.IsFolder) { continue }
        $switch = $store.GetFolder.Items() | Where-Object { $_.Name -eq 'switch' -and $_.IsFolder } | Select-Object -First 1
        if ($switch) { $sd = $store; break }
    }
    if ($sd) { break }
}
if (-not $sd) { Stop-With 'none' }
Write-Output 'found'
if ($Check) { exit 0 }

$File = (Resolve-Path -LiteralPath $File).ProviderPath         # the shell wants a full path, and says nothing without
$name = [IO.Path]::GetFileName($File)
$size = (Get-Item -LiteralPath $File).Length
$dir = $switch.GetFolder.Items() | Where-Object { $_.Name -eq 'nds-nx' -and $_.IsFolder } | Select-Object -First 1
if (-not $dir) {
    $switch.GetFolder.NewFolder('nds-nx')
    for ($i = 0; $i -lt 20 -and -not $dir; $i++) {
        Start-Sleep -Milliseconds 500
        $dir = $switch.GetFolder.Items() | Where-Object { $_.Name -eq 'nds-nx' -and $_.IsFolder } | Select-Object -First 1
    }
    if (-not $dir) { Stop-With 'folder' }
}
function Find-Sent { $dir.GetFolder.Items() | Where-Object { -not $_.IsFolder -and ($_.Name -eq $name -or $_.Name -eq [IO.Path]::GetFileNameWithoutExtension($name)) } | Select-Object -First 1 }
$old = Find-Sent
if ($old) {                                                    # Windows asks whether to delete the old one
    Write-Output 'replacing'
    $old.InvokeVerb('delete')
    for ($i = 0; $i -lt 60 -and (Find-Sent); $i++) { Start-Sleep -Seconds 1 }
    if (Find-Sent) { Stop-With 'kept' }
}
Write-Output 'copying'
$dir.GetFolder.CopyHere($File, 16)
$quiet = 0
for ($i = 0; $i -lt 1800; $i++) {                              # up to half an hour
    Start-Sleep -Seconds 1
    $got = Find-Sent
    if ($got -and [int64]$got.ExtendedProperty('System.Size') -eq $size) {
        if (++$quiet -ge 2) { Write-Output 'sent'; exit 0 }
    } else { $quiet = 0 }
}
Stop-With 'time'
