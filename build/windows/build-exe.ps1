# Build MultiBootUSB.exe (window) and mbusb-cli.exe (command line) with
# PyInstaller and pack the release folder.
#   -Payload  payload.zip from build/build-payload.sh (checked against its manifest)
#   -Work     working folder: dist\, release\ appear there
param([Parameter(Mandatory)][string]$Payload, [Parameter(Mandatory)][string]$Work)
$ErrorActionPreference = 'Stop'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$Work = (New-Item -ItemType Directory -Force $Work).FullName
$Payload = (Resolve-Path $Payload).Path
$version = (Get-Content (Join-Path $root 'VERSION') -Raw).Trim()

# The payload must be intact before it goes into the program.
Push-Location (Join-Path $root 'manager')
python -c "import sys; from mbusb_manager.core import payload as P; p = P.load(sys.argv[1]); print('payload', p.version)" $Payload
if ($LASTEXITCODE) { throw 'payload check failed' }
Pop-Location

$common = @('--noconfirm', '--clean', '--onefile', '--uac-admin',
  '--paths', (Join-Path $root 'manager'),
  '--add-data', "$Payload;.",
  '--add-data', "$(Join-Path $Work 'mbusb.png');.",
  # pictures of the Secure Boot first-boot guide (gui/sbguide.py)
  '--add-data', "$(Join-Path $root 'manager\mbusb_manager\gui\sbguide');mbusb_manager\gui\sbguide",
  '--icon', (Join-Path $Work 'mbusb.ico'),
  '--distpath', (Join-Path $Work 'dist'), '--workpath', (Join-Path $Work 'pyi'),
  '--specpath', (Join-Path $Work 'pyi'),
  '--exclude-module', 'tkinter', '--exclude-module', 'unittest', '--exclude-module', 'pytest')

python -m PyInstaller @common --windowed --name MultiBootUSB (Join-Path $root 'manager\launch_gui.py')
if ($LASTEXITCODE) { throw 'PyInstaller (GUI) failed' }
python -m PyInstaller @common --console --name mbusb-cli (Join-Path $root 'manager\launch_cli.py')
if ($LASTEXITCODE) { throw 'PyInstaller (CLI) failed' }

$rel = New-Item -ItemType Directory -Force (Join-Path $Work 'release')
$pkg = New-Item -ItemType Directory -Force (Join-Path $Work "MultiBootUSB-$version-win64")
Copy-Item (Join-Path $Work 'dist\MultiBootUSB.exe'), (Join-Path $Work 'dist\mbusb-cli.exe') $pkg
Copy-Item (Join-Path $root 'LICENSE') (Join-Path $pkg 'LICENSE.txt')
# README.txt: the user guide, UTF-8 with BOM so that Notepad opens it right
$guide = Get-Content (Join-Path $root 'docs\USER-GUIDE.md') -Raw -Encoding utf8
[IO.File]::WriteAllText((Join-Path $pkg 'README.txt'), $guide, (New-Object System.Text.UTF8Encoding $true))
$sums = Get-ChildItem $pkg -File | ForEach-Object { "{0}  {1}" -f (Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLower(), $_.Name }
[IO.File]::WriteAllLines((Join-Path $pkg 'SHA256SUMS.txt'), $sums)
Compress-Archive -Path "$pkg\*" -DestinationPath (Join-Path $rel "MultiBootUSB-$version-win64.zip") -Force
Get-ChildItem $rel, $pkg | Format-Table Name, Length
