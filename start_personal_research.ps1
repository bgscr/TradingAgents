[CmdletBinding(DefaultParameterSetName = 'Check')]
param(
    [string] $Ticker,
    [switch] $PreparedData,
    [switch] $Basic,
    [switch] $SkipNews,
    [switch] $SkipAnalysisEvidence,
    [switch] $ReplayArchivalMedia,
    [string] $MediaRunId,
    [string] $MediaPacketSha256,
    [switch] $SupplementEvidence,
    [ValidatePattern('^[0-9a-f]{32}\.[0-9a-f]{64}$')] [string] $SupplementTicket,
    [ValidatePattern('^[0-9a-f]{64}$')] [string] $SupplementReplaySha256,
    [ValidatePattern('^[0-9a-f]{64}$')] [string] $SupplementOriginalsSha256,
    [switch] $SkipMargin,
    [switch] $SkipRatio,
    [switch] $FetchEastmoneyRatio,
    [ValidateRange(0, 2147483647)] [int] $TusharePoints,
    [Parameter(ParameterSetName = 'Check')] [switch] $CheckOnly,
    [Parameter(Mandatory, ParameterSetName = 'Research')] [switch] $Run
)

$ErrorActionPreference = 'Stop'
function Assert-LocalPath([string] $Path) {
    $root = [IO.Path]::GetPathRoot($Path)
    if ($root -notmatch '^[A-Za-z]:[\\/]$' -or ([IO.DriveInfo]::new($root)).DriveType -ne 'Fixed') {
        throw '需要本机固定磁盘上的 Python 虚拟环境和项目。'
    }
    $cursor = $root
    foreach ($part in $Path.Substring($root.Length).Split([char[]]'\/')) {
        if ($part -eq '..') { throw '路径必须指向本机目录。' }
        if (-not $part) { continue }
        $cursor = Join-Path $cursor $part
        if (Test-Path -LiteralPath $cursor) {
            if ((Get-Item -Force -LiteralPath $cursor).Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw '当前入口要求直接使用本机目录。'
            }
        }
    }
}
$mediaSelected = $ReplayArchivalMedia -or $PSBoundParameters.ContainsKey('MediaRunId') -or $PSBoundParameters.ContainsKey('MediaPacketSha256')
if ($mediaSelected) {
    $extra = @($PSBoundParameters.Keys | Where-Object { $_ -notin @('Ticker', 'ReplayArchivalMedia', 'MediaRunId', 'MediaPacketSha256') })
    if (-not $ReplayArchivalMedia -or [string]::IsNullOrWhiteSpace($Ticker) -or $extra.Count -or
        $MediaRunId -cnotmatch '\A[0-9a-f]{32}\z' -or $MediaPacketSha256 -cnotmatch '\A[0-9a-f]{64}\z') {
        [Console]::Error.WriteLine('Archival media replay requires only a ticker, run ID and reviewed packet digest.')
        exit 2
    }
}
if ([string]::IsNullOrWhiteSpace($Ticker)) {
    $Ticker = Read-Host '沪深 A 股股票代码'
}
$python = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
Assert-LocalPath $python
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    if (-not $env:VIRTUAL_ENV) {
        [Console]::Error.WriteLine('请先按安装说明创建或激活项目 Python 虚拟环境。')
        exit 2
    }
    $python = Join-Path $env:VIRTUAL_ENV 'Scripts/python.exe'
    Assert-LocalPath $python
}
$mode = if ($Run) { '--run' } else { '--check-only' }
$entry = Join-Path $PSScriptRoot 'scripts/personal_full.py'
Assert-LocalPath $entry
if ($mediaSelected) {
    & $python -I -B $entry --ticker $Ticker --replay-archival-media --media-run-id $MediaRunId --media-packet-sha256 $MediaPacketSha256
    exit $LASTEXITCODE
}
$selection = @()
if ($PreparedData) { $selection += '--prepared-data' }
if ($Basic) { $selection += '--basic' }
if ($SupplementEvidence) { $selection += '--supplement-evidence' }
if ($PSBoundParameters.ContainsKey('SupplementTicket')) { $selection += @('--supplement-ticket', $SupplementTicket) }
if ($PSBoundParameters.ContainsKey('SupplementReplaySha256')) {
    $selection += @('--supplement-replay-sha256', $SupplementReplaySha256)
}
if ($PSBoundParameters.ContainsKey('SupplementOriginalsSha256')) {
    $selection += @('--supplement-originals-sha256', $SupplementOriginalsSha256)
}
if ($SkipAnalysisEvidence) { $selection += '--skip-analysis-evidence' }
if ($SkipNews) { $selection += '--skip-news' }
if ($SkipMargin) { $selection += '--skip-margin' }
if ($SkipRatio) { $selection += '--skip-ratio' }
if ($FetchEastmoneyRatio) { $selection += '--fetch-eastmoney-ratio' }
if ($PSBoundParameters.ContainsKey('TusharePoints')) {
    $selection += @('--tushare-points', $TusharePoints.ToString([Globalization.CultureInfo]::InvariantCulture))
}
if (-not $Run) {
    & $python -I -B $entry --ticker $Ticker $mode @selection
    exit $LASTEXITCODE
}
# The supervisor also bounds stalls before Python can check its session deadline.
$start = [System.Diagnostics.ProcessStartInfo]::new()
$start.FileName = $python
$start.UseShellExecute = $false
foreach ($item in (@('-I', '-B', $entry, '--ticker', $Ticker, $mode) + $selection)) {
    $start.ArgumentList.Add($item)
}
$limitMs = 1200000L
$seconds = 0
if ([int]::TryParse($env:TRADINGAGENTS_ANALYSIS_TIMEOUT_SECONDS, [ref]$seconds) -and $seconds -gt 0 -and $seconds -lt 1200) {
    $limitMs = [long]$seconds * 1000
}
$clock = [System.Diagnostics.Stopwatch]::StartNew()
$child = [System.Diagnostics.Process]::Start($start)
try {
    $remaining = [Math]::Max(0L, $limitMs - $clock.ElapsedMilliseconds)
    if (-not $child.WaitForExit([int]$remaining)) {
        try { $child.Kill($true) } catch [System.InvalidOperationException] {
            if (-not $child.HasExited) { throw }
        }
        [Console]::Error.WriteLine('{"status":"personal_deadline_exceeded","usage":"inspect_local_records"}')
        exit 124
    }
    exit $child.ExitCode
} finally {
    $child.Dispose()
}
