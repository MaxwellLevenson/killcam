# Builds dist\Killcam\Killcam.exe (plus dist\Killcam.zip to hand out): Python, OpenCV, NumPy,
# ffmpeg and the UI in one folder, so it runs on a Windows PC with nothing installed.
# Run from the repo root:  .\packaging\build.ps1   (-Dist <folder> to build somewhere other than dist)
# Not "Stop": Windows PowerShell 5.1 would treat PyInstaller's log lines on stderr as errors.
# Each step checks $LASTEXITCODE instead.
param([string]$Dist = "dist")
Set-Location (Split-Path $PSScriptRoot -Parent)

$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -q -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE) { throw "pip install failed" }

& $py -m PyInstaller --noconfirm --clean --onedir --console --name Killcam `
    --distpath $Dist --workpath build --specpath build `
    --paths . `
    --add-data "$PWD\vod_analyzer\ui.html;vod_analyzer" `
    --add-data "$PWD\vod_analyzer\ocr.ps1;vod_analyzer" `
    --add-data "$PWD\vod_analyzer\assets;vod_analyzer\assets" `
    --collect-data imageio_ffmpeg `
    --exclude-module tkinter --exclude-module matplotlib `
    packaging\killcam.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

# Killcam's license and the licenses of everything bundled, next to Killcam.exe.
Copy-Item LICENSE.md $Dist\Killcam\LICENSE.md
Copy-Item "packaging\Setup Killcam.cmd" "$Dist\Killcam\Setup Killcam.cmd"
& $py packaging\notices.py $Dist\Killcam\THIRD-PARTY-NOTICES.txt
if ($LASTEXITCODE) { throw "notices failed" }

Compress-Archive -Path $Dist\Killcam -DestinationPath $Dist\Killcam.zip -Force
$size = (Get-ChildItem $Dist\Killcam -Recurse | Measure-Object Length -Sum).Sum / 1MB
"Built $Dist\Killcam\Killcam.exe ({0:N0} MB unpacked, {1:N0} MB zipped)" -f $size, ((Get-Item $Dist\Killcam.zip).Length / 1MB)

# The installer, dist\KillcamSetup.exe (Inno Setup: winget install JRSoftware.InnoSetup).
$version = (& $py -c "import vod_analyzer; print(vod_analyzer.__version__)").Trim()
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup not found: winget install JRSoftware.InnoSetup" }
& $iscc /Q "/DAppVersion=$version" "/DDistDir=$((Resolve-Path $Dist).Path)" packaging\killcam.iss
if ($LASTEXITCODE) { throw "Inno Setup failed" }
"Built $Dist\KillcamSetup.exe, version $version ({0:N0} MB)" -f ((Get-Item $Dist\KillcamSetup.exe).Length / 1MB)
