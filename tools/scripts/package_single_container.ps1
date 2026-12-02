[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Image,
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$OutputDirectory = "dist/single-container",
    [switch]$KeepDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "../.."))
$output = if ([IO.Path]::IsPathRooted($OutputDirectory)) {
    [IO.Path]::GetFullPath($OutputDirectory)
} else {
    [IO.Path]::GetFullPath((Join-Path $root $OutputDirectory))
}
$safeVersion = $Version -replace '[^A-Za-z0-9_.-]', '-'
if (-not $safeVersion) { throw "Invalid bundle version." }
$name = "ragflow-single-container-$safeVersion-amd64"
$stage = [IO.Path]::GetFullPath((Join-Path $output $name))
$archive = Join-Path $output "$name.tar.gz"
$outputPrefix = $output.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
if (-not $stage.StartsWith($outputPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Unsafe staging path: $stage"
}
if ((Test-Path -LiteralPath $stage) -or (Test-Path -LiteralPath $archive) -or (Test-Path -LiteralPath "$archive.sha256")) {
    throw "The selected bundle output already exists: $name"
}

$imageIds = @(& docker image inspect $Image --format '{{.Id}}')
if ($LASTEXITCODE -ne 0 -or $imageIds.Count -ne 1 -or -not $imageIds[0]) { throw "Image is unavailable: $Image" }
$imageId = $imageIds[0].Trim()
New-Item -ItemType Directory -Path $stage -Force | Out-Null
& docker image save --output (Join-Path $stage "image.tar") $Image
if ($LASTEXITCODE -ne 0) { throw "docker image save failed." }

$source = Join-Path $root "docker/single-container"
Copy-Item -LiteralPath (Join-Path $source "load-and-run.sh") -Destination $stage
Copy-Item -LiteralPath (Join-Path $source "README.md") -Destination $stage
[IO.File]::WriteAllText((Join-Path $stage "image.txt"), "$Image`n", [Text.UTF8Encoding]::new($false))
$commitLines = @(& git -C $root rev-parse HEAD)
if ($LASTEXITCODE -ne 0 -or $commitLines.Count -ne 1) { throw "Unable to read the source commit." }
$commit = $commitLines[0].Trim()
$statusLines = @(& git -C $root status --porcelain)
if ($LASTEXITCODE -ne 0) { throw "Unable to read the source status." }
$dirty = $statusLines.Count -gt 0
$manifest = [ordered]@{
    created_at_utc = [DateTime]::UtcNow.ToString("o")
    source_commit = $commit
    source_dirty = $dirty
    image = $Image
    image_id = $imageId
    platform = "linux/amd64"
    components = @("ragflow", "zhisheng", "seafile", "ollama", "mysql", "valkey", "elasticsearch", "silo")
    ollama_models_included = $false
}
[IO.File]::WriteAllText((Join-Path $stage "manifest.json"), (($manifest | ConvertTo-Json -Depth 4) + "`n"), [Text.UTF8Encoding]::new($false))

$lines = foreach ($file in (Get-ChildItem -LiteralPath $stage -File | Sort-Object Name)) {
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    "$hash  $($file.Name)"
}
[IO.File]::WriteAllText((Join-Path $stage "SHA256SUMS"), (($lines -join "`n") + "`n"), [Text.UTF8Encoding]::new($false))

$tar = Join-Path $env:SystemRoot "System32/tar.exe"
if (-not (Test-Path -LiteralPath $tar)) { $tar = (Get-Command tar -ErrorAction Stop).Source }
& $tar -czf $archive -C $output $name
if ($LASTEXITCODE -ne 0) { throw "Bundle compression failed." }
$archiveHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$archive.sha256", "$archiveHash  $name.tar.gz`n", [Text.ASCIIEncoding]::new())

if (-not $KeepDirectory) {
    $resolvedStage = [IO.Path]::GetFullPath((Resolve-Path -LiteralPath $stage).Path)
    if (-not $resolvedStage.StartsWith($outputPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove an unexpected staging path: $resolvedStage"
    }
    Remove-Item -LiteralPath $resolvedStage -Recurse -Force
}
Write-Host "Archive: $archive"
Write-Host "SHA256:  $archiveHash"
