# Lists the HF Courier zips in your Downloads folder and installs the one you choose over this
# HF Courier folder. Settings, roster and received files are kept (they live in your user folder).
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Get-Ver([string]$text) {
    if ($text -match '(?m)^VERSION = "([^"]+)"') { return $Matches[1] } else { return "?" }
}
function Ver-Key([string]$v) {
    $n = [regex]::Matches($v, '\d+') | ForEach-Object { [int]$_.Value }
    return ($n | ForEach-Object { $_.ToString("D5") }) -join "."
}

$installed = "?"
$hp = Join-Path $here "hfcourier.py"
if (Test-Path $hp) { $installed = Get-Ver (Get-Content -Raw $hp) }

$zips = Get-ChildItem -Path (Join-Path $env:USERPROFILE "Downloads") -Filter "HFCourier*.zip" -ErrorAction SilentlyContinue
if (-not $zips) { Write-Host "No HF Courier zip found in your Downloads folder."; exit 1 }
$list = @()
foreach ($z in $zips) {
    $v = "?"
    try {
        $a = [System.IO.Compression.ZipFile]::OpenRead($z.FullName)
        $e = $a.Entries | Where-Object { $_.Name -eq "hfcourier.py" } | Select-Object -First 1
        if ($e) { $r = New-Object System.IO.StreamReader($e.Open()); $v = Get-Ver ($r.ReadToEnd()); $r.Close() }
        $a.Dispose()
    } catch { }
    $list += [pscustomobject]@{ Ver = $v; Key = (Ver-Key $v); Zip = $z }
}
$list = $list | Sort-Object Key -Descending
Write-Host ""
Write-Host "Installed now: HF Courier $installed"
Write-Host ""
for ($i = 0; $i -lt $list.Count; $i++) {
    $mark = ""
    if ($list[$i].Ver -eq $installed) { $mark = "  (installed)" }
    Write-Host ("  {0}) {1,-12} {2}  {3:yyyy-MM-dd HH:mm}{4}" -f ($i + 1), $list[$i].Ver, $list[$i].Zip.Name, $list[$i].Zip.LastWriteTime, $mark)
}
Write-Host ""
$ans = Read-Host "Which one to install? (number, Enter = cancel)"
if (-not $ans) { Write-Host "Nothing installed."; exit 0 }
$idx = [int]$ans - 1
if ($idx -lt 0 -or $idx -ge $list.Count) { Write-Host "No such number."; exit 1 }
$pick = $list[$idx]
if ($installed -ne "?" -and (Ver-Key $pick.Ver) -lt (Ver-Key $installed)) {
    $ok = Read-Host "$($pick.Ver) is OLDER than the installed $installed. Install it anyway? (y/N)"
    if ($ok -notmatch '^[yY]') { Write-Host "Nothing installed."; exit 0 }
}
Write-Host "Installing $($pick.Zip.Name) into $here"
$tmp = Join-Path $env:TEMP ("hfcourier_update_" + [guid]::NewGuid())
Expand-Archive -Path $pick.Zip.FullName -DestinationPath $tmp -Force
$src = Get-ChildItem -Path $tmp -Recurse -Filter "hfcourier.py" | Select-Object -First 1
if (-not $src) { Write-Host "That zip does not contain hfcourier.py"; exit 1 }
Get-ChildItem -Path $src.DirectoryName -Force | Where-Object { $_.Name -ne ".venv" -and $_.Name -ne ".python.txt" } |
    ForEach-Object { Copy-Item -Path $_.FullName -Destination $here -Recurse -Force }
Remove-Item -Recurse -Force $tmp
Write-Host "HF Courier is now version $(Get-Ver (Get-Content -Raw $hp))"
