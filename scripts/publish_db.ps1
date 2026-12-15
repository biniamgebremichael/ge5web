param(
    [switch]$SkipBuild,
    [switch]$SkipRollout,
    [string]$Project = "lomitec",
    [string]$Region = "us-central1",
    [string]$Service = "geez-customer-api",
    [string]$GcsUri = "gs://geezexperience/web_db/dictionary.db"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$DbPath = Join-Path $RepoRoot "api\data\dictionary.db"

if (-not $SkipBuild) {
    Write-Host "[1/3] Compiling thinned SQLite bundle..."
    python (Join-Path $RepoRoot "scripts\build_sqlite_bundle.py") --out $DbPath
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if (-not (Test-Path $DbPath)) {
    throw "Database file not found at $DbPath"
}

Write-Host "[2/3] Uploading $DbPath -> $GcsUri ..."
gcloud storage cp $DbPath $GcsUri --project=$Project
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not $SkipRollout) {
    $DbVersion = (Get-Date).ToUniversalTime().ToString("yyyyMMddHHmmss")
    Write-Host "[3/3] Rolling Cloud Run service $Service with DB_VERSION=$DbVersion ..."
    gcloud run services update $Service `
        --project=$Project `
        --region=$Region `
        --update-env-vars="USE_SQLITE=true,SQLITE_DB_PATH=/tmp/dictionary.db,GCS_DB_URI=$GcsUri,DB_VERSION=$DbVersion"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "Done."
