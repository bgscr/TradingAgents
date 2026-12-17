param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$ScriptDir = if ($PSScriptRoot) {
    $PSScriptRoot
}
else {
    Split-Path -Parent $MyInvocation.MyCommand.Path
}

$AppDir = (Resolve-Path -LiteralPath $ScriptDir).Path
# Keep the release-bound mainland workflow separate from the general CLI.
if ($args.Count -eq 0 -and -not $DryRun) {
    $routes = [System.Management.Automation.Host.ChoiceDescription[]]@(
        '&CLI (general analysis, configured models)',
        '&Full (bounded mainland research, DeepSeek)',
        'E&xit'
    )
    $routeChoice = $Host.UI.PromptForChoice(
        'TradingAgents', 'CLI defaults to OpenAI GPT-6.3 Astra. Full limits (60 calls / 20 min) apply only to Full.', $routes, 0
    )
    if ($routeChoice -notin 0, 1) { exit 0 }
}
if ($args.Count -eq 0 -and -not $DryRun -and $routeChoice -eq 1) {
    $symbol = Read-Host 'Mainland stock code with exchange (e.g. 000001.SZ); blank cancels'
    if ([string]::IsNullOrWhiteSpace($symbol)) { exit 0 }
    $symbol = $symbol.Trim().ToUpperInvariant()
    if ($symbol -cnotmatch '^[0-9]{6}[.](SH|SS|SZ)$') { throw 'Invalid mainland stock code or exchange.' }
    $choices = [System.Management.Automation.Host.ChoiceDescription[]]@('&Yes', '&No')
    $message = "Start latest bounded Full research for $symbol using DeepSeek? Up to 60 external attempts, 3 financial, 20 minutes."
    if ($Host.UI.PromptForChoice('Full research', $message, $choices, 1) -ne 0) { exit 0 }
    $args = @('-Full', '-Ticker', $symbol, '-Run', '-UseProjectEnv')
}
if ($args.Count -gt 0 -and $args[0] -ieq '-Full') {
    $options = @{ Full = $true; SessionMaxCalls = 60 }
    $seen = @{}
    $switches = @{'-CheckOnly'='CheckOnly'; '-UseProjectEnv'='UseProjectEnv'; '-Run'='Run'; '-CalendarOnly'='CalendarOnly'}
    $values = @{'-DecisionMode'='DecisionMode'; '-Ticker'='Ticker'; '-AnalysisDate'='AnalysisDate'; '-ExpectedTradingDate'='ExpectedTradingDate'; '-SessionMaxCalls'='SessionMaxCalls'}
    for ($n = 1; $n -lt $args.Count; $n++) {
        $flag = [string]$args[$n]
        if ($seen.ContainsKey($flag)) { throw "Duplicate Full option: $flag" }
        $seen[$flag] = $true
        if ($switches.ContainsKey($flag)) { $options[$switches[$flag]] = $true; continue }
        if (-not $values.ContainsKey($flag)) { throw "Unknown Full option: $flag" }
        if ($n + 1 -ge $args.Count -or ([string]$args[$n + 1]).StartsWith('-')) { throw "Missing value for $flag" }
        $n++
        $options[$values[$flag]] = [string]$args[$n]
    }
    if ([string]::IsNullOrWhiteSpace($options.Ticker)) { throw 'Full requires -Ticker (for example 600919.SH).' }
    [int]$cap = 0
    if (-not [int]::TryParse([string]$options.SessionMaxCalls, [ref]$cap) -or $cap -lt 1 -or $cap -gt 60) {
        throw 'SessionMaxCalls must be between 1 and 60.'
    }
    $options.SessionMaxCalls = $cap
    if ($DryRun) { $options.CheckOnly = $true }
    if ($options.Run -and ($options.CheckOnly -or -not $options.UseProjectEnv -or $options.ContainsKey('AnalysisDate'))) {
        throw '-Run requires -UseProjectEnv and automatic latest date; do not combine it with -CheckOnly or -DryRun.'
    }
    if (-not $options.CheckOnly -and -not $options.ContainsKey('AnalysisDate') -and -not $options.Run) {
        throw 'Add -Run -UseProjectEnv to start latest Full, or use -CheckOnly for an offline check.'
    }
    if ($options.CalendarOnly) {
        if (-not $options.Run -or $seen.ContainsKey('-SessionMaxCalls')) {
            throw '-CalendarOnly requires -Run and fixes the request budget at 1.'
        }
        $options.SessionMaxCalls = 1
    }
    if (-not $options.CalendarOnly -and -not $options.ContainsKey('AnalysisDate') -and -not $options.ContainsKey('DecisionMode')) {
        $options.DecisionMode = 'portfolio-research-v3'
    }
    $route = Join-Path $AppDir 'scripts/Start-MainlandAnalysis.ps1'
    if (-not (Test-Path -LiteralPath $route -PathType Leaf)) { throw 'This installation does not include the bounded mainland Full launcher.' }
    $LASTEXITCODE = 0
    & $route @options
    exit $LASTEXITCODE
}

$TradingAgentsExe = Join-Path $AppDir "tradingagents.exe"
$VenvActivate = Join-Path $AppDir ".venv\Scripts\Activate.ps1"
$VenvPython = Join-Path $AppDir ".venv\Scripts\python.exe"

function Ensure-Directory {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Get-ConfiguredRuntimePath {
    param(
        [Parameter(Mandatory = $true)][string]$EnvironmentName,
        [Parameter(Mandatory = $true)][string]$DefaultPath
    )

    $ConfiguredPath = [Environment]::GetEnvironmentVariable(
        $EnvironmentName,
        [EnvironmentVariableTarget]::Process
    )
    if ([string]::IsNullOrWhiteSpace($ConfiguredPath)) {
        return $DefaultPath
    }
    return $ConfiguredPath
}

function Set-PortableTradingAgentsEnvironment {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [switch]$CreateDirectories
    )

    $ReportsDir = Get-ConfiguredRuntimePath `
        -EnvironmentName "TRADINGAGENTS_RESULTS_DIR" `
        -DefaultPath (Join-Path $Root "reports\runs")
    $CacheDir = Get-ConfiguredRuntimePath `
        -EnvironmentName "TRADINGAGENTS_CACHE_DIR" `
        -DefaultPath (Join-Path $Root "data\cache")
    $MemoryLogPath = Get-ConfiguredRuntimePath `
        -EnvironmentName "TRADINGAGENTS_MEMORY_LOG_PATH" `
        -DefaultPath (Join-Path $Root "data\memory\trading_memory.md")
    $MemoryDir = Split-Path -Parent $MemoryLogPath
    $LogsDir = Join-Path $Root "logs"

    if ($CreateDirectories) {
        Ensure-Directory $ReportsDir
        Ensure-Directory $CacheDir
        if (-not [string]::IsNullOrWhiteSpace($MemoryDir)) {
            Ensure-Directory $MemoryDir
        }
        Ensure-Directory $LogsDir
    }

    $env:TRADINGAGENTS_RESULTS_DIR = $ReportsDir
    $env:TRADINGAGENTS_CACHE_DIR = $CacheDir
    $env:TRADINGAGENTS_MEMORY_LOG_PATH = $MemoryLogPath
}

function Get-DevelopmentRuntimeConfiguration {
    param(
        [Parameter(Mandatory = $true)][string]$Root
    )

    $PythonLauncher = if (Test-Path -LiteralPath $VenvPython -PathType Leaf) {
        $VenvPython
    }
    else {
        "python"
    }
    $ConfigCode = @'
from tradingagents.default_config import DEFAULT_CONFIG
print(DEFAULT_CONFIG["results_dir"])
print(DEFAULT_CONFIG["data_cache_dir"])
print(DEFAULT_CONFIG["memory_log_path"])
'@
    $EncodedConfigCode = [Convert]::ToBase64String(
        [Text.Encoding]::UTF8.GetBytes($ConfigCode)
    )
    $BootstrapCode = "import sys,base64;exec(base64.b64decode(sys.argv[1]))"

    Push-Location -LiteralPath $Root
    try {
        $Configuration = @(
            & $PythonLauncher -c $BootstrapCode $EncodedConfigCode
        )
        if ($LASTEXITCODE -ne 0) {
            throw "Unable to resolve development runtime configuration."
        }
        if ($Configuration.Count -ne 3) {
            throw "Development runtime configuration returned an unexpected result."
        }
        return @(
            "TRADINGAGENTS_RESULTS_DIR=$($Configuration[0])",
            "TRADINGAGENTS_CACHE_DIR=$($Configuration[1])",
            "TRADINGAGENTS_MEMORY_LOG_PATH=$($Configuration[2])"
        )
    }
    finally {
        Pop-Location
    }
}

if (Test-Path -LiteralPath $TradingAgentsExe -PathType Leaf) {
    Set-PortableTradingAgentsEnvironment -Root $AppDir

    if ($DryRun) {
        Write-Host "Mode=portable"
        Write-Host "ProjectDir=$AppDir"
        Write-Host "AppDir=$AppDir"
        Write-Host "Launcher=$TradingAgentsExe"
        Write-Host "TRADINGAGENTS_RESULTS_DIR=$env:TRADINGAGENTS_RESULTS_DIR"
        Write-Host "TRADINGAGENTS_CACHE_DIR=$env:TRADINGAGENTS_CACHE_DIR"
        Write-Host "TRADINGAGENTS_MEMORY_LOG_PATH=$env:TRADINGAGENTS_MEMORY_LOG_PATH"
        exit 0
    }

    Set-PortableTradingAgentsEnvironment -Root $AppDir -CreateDirectories
    Set-Location -LiteralPath $AppDir

    Write-Host "Starting TradingAgents portable release..." -ForegroundColor Green
    & $TradingAgentsExe @args
    exit $LASTEXITCODE
}

$env:TRADINGAGENTS_PROJECT_ROOT = $AppDir

if ($DryRun) {
    Write-Host "Mode=development"
    Write-Host "ProjectDir=$AppDir"
    Write-Host "AppDir=$AppDir"
    Write-Host "VenvActivate=$VenvActivate"
    Write-Host "Launcher=tradingagents"
    Write-Host "Command=$VenvPython -m cli.main"
    Get-DevelopmentRuntimeConfiguration -Root $AppDir |
        ForEach-Object { Write-Host $_ }
    exit 0
}

if (-not (Test-Path -LiteralPath $VenvActivate -PathType Leaf)) {
    Write-Host "Virtual environment does not exist: $VenvActivate" -ForegroundColor Red
    Write-Host "Run first: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e ." -ForegroundColor Yellow
    exit 1
}

Set-Location -LiteralPath $AppDir
. $VenvActivate

Write-Host "Starting TradingAgents development environment..." -ForegroundColor Green

# Select the entry before launching. A failed analysis must never be started again.
& $VenvPython -m cli.main @args
exit $LASTEXITCODE
