# A file to the console's SD card over USB: Windows shows a console that runs an MTP
# responder (DBI, haze) as a portable device; the shell copies to it.
# It says a word a line, which the caller puts in the user's language: found; replacing;
# copying; sent; or, with exit code 1: none, folder, kept, other, time.
# -List FILE: what this PC has sent, a line "console|name|size" each (the console as Windows names the device). A
# file there of the same name is replaced only when it is on that list with its size, as switch/ holds other homebrew
# too (an older line "console|name" without one is taken while the name has no line with a size); a file sent is
# added to it.
param([string]$File, [switch]$Check, [string]$List)
[Console]::OutputEncoding = [Text.Encoding]::UTF8
function Stop-With($word) { Write-Output $word; exit 1 }
$shell = New-Object -ComObject Shell.Application
$sd = $null
$console = $null
foreach ($dev in $shell.NameSpace(17).Items()) {
    if ($dev.Path -notmatch 'vid_057e') { continue }          # Nintendo's
    $console = $dev.Path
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
$dir = $switch                                                 # games go straight into switch/: sphaira lists only that
# the whole name, extension included (the shell may show it without one: then System.FileName still has it)
function Find-Sent { $dir.GetFolder.Items() | Where-Object { -not $_.IsFolder -and ($_.Name -eq $name -or $_.ExtendedProperty('System.FileName') -eq $name) } | Select-Object -First 1 }
$key = "$console|$name"
$lines = @(if ($List -and (Test-Path -LiteralPath $List)) { Get-Content -LiteralPath $List -Encoding UTF8 })
$old = Find-Sent
$known = $false
if ($old) {
    $sized = @($lines | Where-Object { $_.StartsWith("$key|") })
    $known = if ($sized.Count) { $sized -contains "$key|$([int64]$old.ExtendedProperty('System.Size'))" } else { $lines -contains $key }
}
if ($old -and -not $known) { Stop-With 'other' }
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
        if (++$quiet -ge 2) {
            if ($List -and -not ($lines -contains "$key|$size")) {  # (the game is there either way; unrecorded, it is
                try {                                                #  not replaced the next time, but refused)
                    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $List) -ErrorAction Stop | Out-Null
                    Add-Content -LiteralPath $List -Value "$key|$size" -Encoding UTF8 -ErrorAction Stop
                } catch { }
            }
            Write-Output 'sent'; exit 0
        }
    } else { $quiet = 0 }
}
Stop-With 'time'
