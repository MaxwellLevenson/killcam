# Builds dist\Killcam\Killcam.exe (plus dist\Killcam.zip to hand out): Python, OpenCV, NumPy,
# ffmpeg and the UI in one folder, so it runs on a Windows PC with nothing installed.
# Run from the repo root:  .\packaging\build.ps1
# Not "Stop": Windows PowerShell 5.1 would treat PyInstaller's log lines on stderr as errors.
# Each step checks $LASTEXITCODE instead.
Set-Location (Split-Path $PSScriptRoot -Parent)

$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -q -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE) { throw "pip install failed" }

& $py -m PyInstaller --noconfirm --clean --onedir --console --name Killcam `
    --distpath dist --workpath build --specpath build `
    --paths . `
    --add-data "$PWD\vod_analyzer\ui.html;vod_analyzer" `
    --add-data "$PWD\vod_analyzer\ocr.ps1;vod_analyzer" `
    --add-data "$PWD\vod_analyzer\assets;vod_analyzer\assets" `
    --collect-data imageio_ffmpeg `
    --exclude-module tkinter --exclude-module matplotlib `
    packaging\killcam.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }

# Killcam's license and the licenses of everything bundled, next to Killcam.exe.
Copy-Item LICENSE.md dist\Killcam\LICENSE.md
Copy-Item "packaging\Setup Killcam.cmd" "dist\Killcam\Setup Killcam.cmd"
& $py packaging\notices.py dist\Killcam\THIRD-PARTY-NOTICES.txt
if ($LASTEXITCODE) { throw "notices failed" }

Compress-Archive -Path dist\Killcam -DestinationPath dist\Killcam.zip -Force
$size = (Get-ChildItem dist\Killcam -Recurse | Measure-Object Length -Sum).Sum / 1MB
"Built dist\Killcam\Killcam.exe ({0:N0} MB unpacked, {1:N0} MB zipped)" -f $size, ((Get-Item dist\Killcam.zip).Length / 1MB)
