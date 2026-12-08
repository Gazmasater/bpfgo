param([string]$OutputDirectory,[string]$Segment='',[int]$Hours=6)
$ErrorActionPreference='Stop'
$stage12Directory=[System.IO.Path]::GetFullPath($OutputDirectory)
$stage12Deadline=(Get-Date).AddHours($Hours)
$stage12Timer=[System.Diagnostics.Stopwatch]::StartNew()
$stage12PressureFile=Join-Path $stage12Directory ('windows-pressure'+$Segment+'.jsonl')
while ((Get-Date) -lt $stage12Deadline -and -not (Test-Path -LiteralPath (Join-Path $stage12Directory 'stop-windows-monitor'))) {
    try {
        $stage12MemoryCounters=Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory | Select-Object AvailableMBytes,CommittedBytes,CommitLimit,PagesInputPersec,PagesOutputPersec,PageReadsPersec,PageWritesPersec,CacheBytes,PoolNonpagedBytes
        $stage12DiskCounters=Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk -Filter "Name='_Total'" | Select-Object Name,CurrentDiskQueueLength,AvgDiskQueueLength,DiskBytesPersec,DiskReadBytesPersec,DiskWriteBytesPersec,DiskReadsPersec,DiskWritesPersec,PercentDiskTime
        @{utc=[DateTime]::UtcNow.ToString('o');elapsed=$stage12Timer.Elapsed.TotalSeconds;memory=$stage12MemoryCounters;disk=$stage12DiskCounters} | ConvertTo-Json -Compress -Depth 4 | Add-Content -Encoding UTF8 -LiteralPath $stage12PressureFile
    } catch {
        @{utc=[DateTime]::UtcNow.ToString('o');error=$_.Exception.Message} | ConvertTo-Json -Compress | Add-Content -Encoding UTF8 -LiteralPath $stage12PressureFile
    }
    Start-Sleep -Seconds 15
}
