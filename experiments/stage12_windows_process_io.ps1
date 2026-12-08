param([string]$OutputDirectory,[int]$Hours=10)
$ErrorActionPreference='Stop'
$stage12Directory=[System.IO.Path]::GetFullPath($OutputDirectory)
$stage12Output=Join-Path $stage12Directory 'windows-process-io.jsonl'
if(Test-Path -LiteralPath $stage12Output){throw 'Do not overwrite or duplicate the process IO collector'}
$stage12Deadline=(Get-Date).AddHours($Hours)
$stage12Timer=[System.Diagnostics.Stopwatch]::StartNew()
$stage12Source=Get-Content -Raw -LiteralPath $PSCommandPath
$stage12Source | Set-Content -LiteralPath (Join-Path $stage12Directory 'source-windows-process-io.ps1') -Encoding UTF8
@{utc=[DateTime]::UtcNow.ToString('o');period_seconds=15;purpose='Read-only Windows process IO counters added after the original nine holds and automatic maintenance, to scope any future IO episode. No process/service is stopped or reconfigured.';limitation='Process IOData/Read/Write counters include file, network and device IO. They are not exclusive physical-disk traffic. System and VM accounting may not attribute guest IO to an application.'} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stage12Directory 'windows-process-io-method.json') -Encoding UTF8
while ((Get-Date) -lt $stage12Deadline -and -not (Test-Path -LiteralPath (Join-Path $stage12Directory 'stop-windows-monitor'))) {
    $stage12Collection=[System.Diagnostics.Stopwatch]::StartNew()
    $stage12CpuStart=[System.Diagnostics.Process]::GetCurrentProcess().TotalProcessorTime.TotalSeconds
    try {
        $stage12Values=@(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process -OperationTimeoutSec 10 | Where-Object {$_.Name -ne '_Total' -and $_.IDProcess -ne 0} | Select-Object Name,IDProcess,ElapsedTime,IODataBytesPersec,IOReadBytesPersec,IOWriteBytesPersec,IOOtherBytesPersec,PercentProcessorTime,WorkingSetPrivate,PrivateBytes)
        @{utc=[DateTime]::UtcNow.ToString('o');elapsed=$stage12Timer.Elapsed.TotalSeconds;collection_seconds=$stage12Collection.Elapsed.TotalSeconds;collector_cpu_seconds=([System.Diagnostics.Process]::GetCurrentProcess().TotalProcessorTime.TotalSeconds-$stage12CpuStart);processes=$stage12Values} | ConvertTo-Json -Compress -Depth 4 | Add-Content -LiteralPath $stage12Output -Encoding UTF8
    } catch {
        @{utc=[DateTime]::UtcNow.ToString('o');elapsed=$stage12Timer.Elapsed.TotalSeconds;collection_seconds=$stage12Collection.Elapsed.TotalSeconds;error=$_.Exception.Message} | ConvertTo-Json -Compress | Add-Content -LiteralPath $stage12Output -Encoding UTF8
    }
    Start-Sleep -Seconds 15
}
