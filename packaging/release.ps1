# Builds Killcam and publishes it as a GitHub release, tagged v<version> from vod_analyzer\__init__.py.
# Bump __version__ first: the app's "Update now" compares it with the latest release's tag.
# Run from the repo root:  .\packaging\release.ps1   (needs gh, logged in)
# -Dist <folder> builds somewhere other than dist (e.g. while OBS still holds files in an old dist).
param([string]$Dist = "dist")
Set-Location (Split-Path $PSScriptRoot -Parent)

$version = (& .\.venv\Scripts\python.exe -c "import vod_analyzer; print(vod_analyzer.__version__)").Trim()
$tag = "v$version"
gh release view $tag *> $null
if ($LASTEXITCODE -eq 0) { throw "Release $tag already exists: bump __version__ in vod_analyzer\__init__.py first." }

& .\packaging\build.ps1 -Dist $Dist
if (-not $?) { throw "Build failed" }

# KillcamSetup.exe must keep that name: "Update now" in the app looks for it in the latest release.
gh release create $tag "$Dist\KillcamSetup.exe" "$Dist\Killcam.zip" --title "Killcam $version" --generate-notes --target main
if ($LASTEXITCODE) { throw "gh release create failed" }
"Released $tag"
