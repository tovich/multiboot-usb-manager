# Stage 4 test on a real Windows (GitHub Actions runner, administrator).
#
# For each layout (MBR + exFAT, GPT + NTFS) a 2 GB VHD is created and
# attached with diskpart; then, only through mbusb-cli.exe / MultiBootUSB.exe:
#   1. the runner's system disk is refused, also with the right --confirm;
#   2. the VHD is refused while MBUSB_TEST_VHD is not set (it is not USB);
#   3. with MBUSB_TEST_VHD = this VHD: a wrong --confirm is refused, the right
#      one prepares the disk; Windows sees an MBUSB volume with the chosen FS;
#   4. memtest.iso is added (SHA256 checked), listed, "check" finds nothing,
#      "update" keeps the image, "check" again;
#   5. a 1 GiB image is copied (copy_check.py): progress at once, one piece;
#   6. the GUI self test lists the disk as MultiBoot USB with the image.
# The VHDs are detached and kept in -Out: they are booted in QEMU afterwards
# (tests/vm/test_vhd_boot.py) to prove that what Windows wrote boots.
param([Parameter(Mandatory)][string]$Cli, [Parameter(Mandatory)][string]$Gui,
      [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$Cli = (Resolve-Path $Cli).Path
$Gui = (Resolve-Path $Gui).Path
New-Item -ItemType Directory -Force $Out | Out-Null
$Out = (Resolve-Path $Out).Path
$failed = 0
function Check([string]$name, [bool]$ok, [string]$detail = '') {
  if ($ok) { Write-Host "  [PASS] $name" } else { Write-Host "  [FAIL] $name $detail"; $script:failed++ }
}
function RunCli([string[]]$a) {
  $o = & $Cli @a 2>&1 | Out-String
  return @{ code = $LASTEXITCODE; out = $o }
}
function Invoke-Diskpart([string]$text) {
  $f = Join-Path $Out 'dp.txt'
  Set-Content -Path $f -Value $text -Encoding ascii
  diskpart.exe /s $f | Out-String
}

# --- memtest.iso (official zip, SHA256 from tests/isos.lock)
$zip = Join-Path $Out 'mt86plus.zip'
Invoke-WebRequest -UseBasicParsing 'https://memtest.org/download/v9.00/mt86plus_9.00_x86_64.iso.zip' -OutFile $zip
if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLower() -ne '55d378c0d7d2e1a99edb6a1ff4bd5c78c179801b1f7cfe5893786c397bc19702') { throw 'memtest zip checksum' }
Expand-Archive $zip -DestinationPath (Join-Path $Out 'mt') -Force
$iso = Join-Path $Out 'mt\memtest.iso'
if ((Get-FileHash $iso -Algorithm SHA256).Hash.ToLower() -ne 'b9aacd5a9bff97ebc9ef69856e0feac7c8fe10f3300d180c1a1684612acd4651') { throw 'memtest.iso checksum' }

# --- safety on the real system disk (must never be accepted)
Remove-Item Env:\MBUSB_TEST_VHD -ErrorAction SilentlyContinue
$sys = Get-Disk | Where-Object { $_.IsBoot -or $_.IsSystem } | Select-Object -First 1
$r = RunCli @('disks', '--all', '--json')
Write-Host $r.out
Check 'disks --json works' ($r.code -eq 0) "$($r.code)"
$list = $r.out | ConvertFrom-Json
$me = $list | Where-Object { $_.number -eq $sys.Number }
Check "system disk $($sys.Number) listed as refused" ($me -and $me.refused.Count -gt 0) $r.out
Write-Host "    reasons: $($me.refused -join '; ')"
$r = RunCli @('prepare', '--disk', "$($sys.Number)", '--confirm', "$($sys.Number)")
Check 'prepare of the system disk refused (exit 3)' ($r.code -eq 3) "$($r.code) $($r.out)"
Check 'system disk still has its partitions' ((Get-Partition -DiskNumber $sys.Number).Count -ge 1)

foreach ($spec in @(@{ name = 'mbr-exfat'; scheme = 'mbr'; fs = 'exfat'; wfs = 'exFAT' },
                    @{ name = 'gpt-ntfs'; scheme = 'gpt'; fs = 'ntfs'; wfs = 'NTFS' })) {
  Write-Host "== $($spec.name)"
  $vhd = Join-Path $Out "mbusb-$($spec.name).vhd"
  if (Test-Path $vhd) { Remove-Item $vhd }
  Invoke-Diskpart "create vdisk file=`"$vhd`" maximum=2048 type=expandable`nselect vdisk file=`"$vhd`"`nattach vdisk" | Out-Null
  Start-Sleep 3
  $d = Get-Disk | Where-Object { $_.Location -eq $vhd }
  Check 'VHD attached' ($null -ne $d)
  $n = $d.Number

  Remove-Item Env:\MBUSB_TEST_VHD -ErrorAction SilentlyContinue
  $r = RunCli @('prepare', '--disk', "$n", '--confirm', "$n")
  Check 'VHD refused without MBUSB_TEST_VHD (not USB)' ($r.code -eq 3) "$($r.code) $($r.out)"

  $env:MBUSB_TEST_VHD = $vhd
  $r = RunCli @('prepare', '--disk', "$n", '--confirm', "$($n + 1)", '--scheme', $spec.scheme, '--fs', $spec.fs)
  Check 'wrong --confirm refused' ($r.code -eq 3) "$($r.code) $($r.out)"
  $r = RunCli @('prepare', '--disk', "$n", '--confirm', "$n", '--scheme', $spec.scheme, '--fs', $spec.fs)
  Write-Host $r.out
  Check 'prepare' ($r.code -eq 0) "$($r.code)"
  $vol = Get-Partition -DiskNumber $n | Get-Volume -ErrorAction SilentlyContinue | Where-Object { $_.FileSystemLabel -eq 'MBUSB' }
  Check "Windows sees volume MBUSB ($($spec.wfs))" ($vol -and $vol.FileSystem -eq $spec.wfs) "$($vol | Out-String)"
  $esp = Get-Partition -DiskNumber $n | Where-Object { $_.Size -eq 128MB }
  Check 'MBUSB-EFI has no drive letter' ($esp -and -not ($esp.DriveLetter -match '[A-Z]')) "$($esp | Out-String)"
  $style = (Get-Disk -Number $n).PartitionStyle
  Check "partition style $($spec.scheme)" ("$style" -eq $spec.scheme.ToUpper()) "$style"

  $r = RunCli @('add', '--disk', "$n", $iso)
  Write-Host $r.out
  Check 'add memtest.iso' ($r.code -eq 0 -and $r.out -match 'b9aacd5a9bff97ebc9ef69856e0feac7c8fe10f3300d180c1a1684612acd4651')
  $r = RunCli @('ls', '--disk', "$n")
  Write-Host $r.out
  Check 'ls shows the image in Diagnostics' ($r.out -match '/ISO/Diagnostics/memtest.iso\s+\[diagnostics\]')
  $r = RunCli @('check', '--disk', "$n")
  Check 'check: OK' ($r.code -eq 0) $r.out
  $r = RunCli @('update', '--disk', "$n")
  Check 'update boot files' ($r.code -eq 0) $r.out
  $r = RunCli @('check', '--disk', "$n")
  Check 'check after update: OK' ($r.code -eq 0) $r.out
  $r = RunCli @('ls', '--disk', "$n")
  Check 'image kept after update' ($r.out -match 'memtest.iso')

  # copy of a large image: progress at once, one piece (tests/windows/copy_check.py)
  python (Join-Path $PSScriptRoot 'copy_check.py') ($vol.DriveLetter + ':\')
  Check 'large image copy (copy_check.py)' ($LASTEXITCODE -eq 0) "$LASTEXITCODE"

  # settings for the QEMU boot test: no timer, menu on the serial port, console=ttyS0
  $root = ($vol.DriveLetter + ':\')
  $ini = "[menu]`ntimeout = 0`n[debug]`nserial = yes`n"
  [IO.File]::WriteAllText((Join-Path $root 'multiboot\config\settings.ini'), $ini)
  $img = "[/ISO/Diagnostics/memtest.iso]`nparams = console=ttyS0,115200`n"
  [IO.File]::WriteAllText((Join-Path $root 'multiboot\config\images.ini'), $img)

  $shot = Join-Path $Out "gui-$($spec.name)"
  $p = Start-Process -FilePath $Gui -ArgumentList '--selftest', $shot -Wait -PassThru
  $txt = Get-Content "$shot.txt" -Raw -ErrorAction SilentlyContinue
  Write-Host $txt
  Check 'GUI self test exit code 0' ($p.ExitCode -eq 0) "$($p.ExitCode)"
  Check 'GUI shows the drive as MultiBoot USB with the image' ($txt -match 'MultiBoot USB 0' -and $txt -match 'memtest.iso')
  Check 'GUI has all Secure Boot guide pictures' ($txt -match 'sbguide 8/8 pictures')

  Remove-Item Env:\MBUSB_TEST_VHD
  Invoke-Diskpart "select vdisk file=`"$vhd`"`ndetach vdisk" | Out-Null
}

Remove-Item -Recurse -Force (Join-Path $Out 'mt'), $zip, (Join-Path $Out 'dp.txt') -ErrorAction SilentlyContinue
if ($failed) { Write-Host "FAILED: $failed check(s)"; exit 1 }
Write-Host 'ALL PASSED'
