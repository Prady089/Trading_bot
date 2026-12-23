# Starts TradeBot (backend + app) and opens it in the browser. First run installs what it needs.
# Backend: http://localhost:8100   App: http://localhost:3000
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$api = 8100; $web = 3000
$work = Join-Path $env:LOCALAPPDATA "TradeBot"      # outside OneDrive: Python packages should not be synced
$py = Join-Path $work "venv\Scripts\python.exe"
New-Item -ItemType Directory -Force $work | Out-Null

function Test-Url($url) { try { (Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 3).Content } catch { "" } }
function Wait-Url($url, $match, $seconds, $log) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end) { if ((Test-Url $url) -match $match) { return }; Start-Sleep -Milliseconds 700 }
    throw "Nothing answered at $url. See the log: $log"
}
function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { throw "$what failed" } }

try {
    # 1. Python packages
    $req = Join-Path $root "backend\requirements.txt"
    $stamp = Join-Path $work "requirements.installed.txt"
    if (-not (Test-Path $py)) {
        Write-Host "First run: setting up Python..."
        py -3 -m venv (Join-Path $work "venv"); Assert-Ok "Creating the Python environment"
    }
    if (-not (Test-Path $stamp) -or (Get-FileHash $req).Hash -ne (Get-FileHash $stamp).Hash) {
        Write-Host "Installing Python packages (a few minutes, first time only)..."
        & $py -m pip install -q --disable-pip-version-check -r $req tzdata; Assert-Ok "Installing Python packages"
        Copy-Item $req $stamp -Force
    }

    # Real option prices (free, unofficial, for testing). Pinned to the version whose code was reviewed.
    $omcp = Join-Path $work "options-mcp"; $omcpVersion = "1.6.0"
    $omcpPkg = Join-Path $omcp "node_modules\indian-option-mcp\package.json"
    if (-not (Test-Path $omcpPkg) -or (Get-Content $omcpPkg -Raw | ConvertFrom-Json).version -ne $omcpVersion) {
        Write-Host "Installing the option price reader..."
        New-Item -ItemType Directory -Force $omcp | Out-Null
        cmd /c "npm install --prefix ""$omcp"" --ignore-scripts --no-fund --no-audit --save-exact indian-option-mcp@$omcpVersion"
        if ($LASTEXITCODE -ne 0) { Write-Host "Could not install it; option prices will be estimates." -ForegroundColor Yellow }
    }

    # 2. Backend
    if ((Test-Url "http://localhost:$api/api/health") -notmatch "server_time_ist") {
        Write-Host "Starting the trading server..."
        Start-Process $py "-m uvicorn app.api.main:app --port $api" -WorkingDirectory (Join-Path $root "backend") -WindowStyle Hidden `
            -RedirectStandardOutput "$work\backend.out.log" -RedirectStandardError "$work\backend.log"
        Wait-Url "http://localhost:$api/api/health" "server_time_ist" 90 "$work\backend.log"
    }

    # 3. App: built and run from a local copy, because Node is extremely slow reading packages from OneDrive
    if ((Test-Url "http://localhost:$web") -notmatch "TradeBot") {
        $src = Join-Path $root "frontend"; $fe = Join-Path $work "frontend"
        New-Item -ItemType Directory -Force $fe | Out-Null
        foreach ($d in "app", "components", "lib", "public") {
            robocopy "$src\$d" "$fe\$d" /MIR /NFL /NDL /NJH /NJS /NP /R:2 /W:1 | Out-Null
            if ($LASTEXITCODE -ge 8) { throw "Copying the app files failed" }
        }
        foreach ($f in "package.json", "package-lock.json", "next.config.mjs", "tsconfig.json", "next-env.d.ts") { Copy-Item "$src\$f" $fe -Force }
        Set-Location $fe
        $env:NEXT_PUBLIC_API_URL = "http://localhost:$api"; $env:NEXT_TELEMETRY_DISABLED = "1"
        $lock = (Get-FileHash "package-lock.json").Hash
        if ((Get-Content "installed.txt" -ErrorAction SilentlyContinue) -ne $lock) {
            Write-Host "Installing app packages (first time only)..."
            cmd /c "npm ci --no-fund --no-audit"; Assert-Ok "Installing app packages"
            Set-Content "installed.txt" $lock
        }
        $files = Get-ChildItem app, components, lib, public, package.json, package-lock.json, next.config.mjs -Recurse -File
        $version = ($files | Get-FileHash | ForEach-Object { $_.Hash }) -join ""
        if ((Get-Content "built.txt" -ErrorAction SilentlyContinue) -ne $version) {
            Write-Host "Building the app..."
            cmd /c "node node_modules\next\dist\bin\next build"; Assert-Ok "Building the app"
            Set-Content "built.txt" $version
        }
        Write-Host "Starting the app..."
        Start-Process node "node_modules\next\dist\bin\next start -p $web" -WorkingDirectory $fe -WindowStyle Hidden `
            -RedirectStandardOutput "$work\app.log" -RedirectStandardError "$work\app.err.log"
        Wait-Url "http://localhost:$web" "TradeBot" 60 "$work\app.err.log"
    }
    Write-Host "TradeBot is running: http://localhost:$web   (stop it with stop.bat)"
    Start-Process "http://localhost:$web"
} catch { Write-Host "Could not start: $_" -ForegroundColor Red; exit 1 }
