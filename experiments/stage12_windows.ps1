param([string]$OutputDirectory,[string]$Segment='',[int]$Hours=6)
$ErrorActionPreference='Stop'
$stage12Output = [System.IO.Path]::GetFullPath($OutputDirectory)
$stage12Limit = (Get-Date).AddHours($Hours)
$stage12Stem = 'windows-host' + $Segment
$stage12Watch = [System.Diagnostics.Stopwatch]::StartNew()
$stage12Os = Get-CimInstance Win32_OperatingSystem
@{ captured_utc=[DateTime]::UtcNow.ToString('o'); os=$stage12Os.Caption; total_memory_kb=$stage12Os.TotalVisibleMemorySize; wslconfig=(Get-Content -Raw -LiteralPath 'C:\Users\admin\.wslconfig'); processors=[Environment]::ProcessorCount } | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $stage12Output ($stage12Stem + '.json'))
while ((Get-Date) -lt $stage12Limit -and -not (Test-Path -LiteralPath (Join-Path $stage12Output 'stop-windows-monitor'))) {
    $stage12Processes = @(Get-Process | Where-Object { $_.ProcessName -match 'vmmem|com\.docker|wslservice' } | ForEach-Object { @{name=$_.ProcessName; id=$_.Id; cpu_seconds=$_.CPU; working_set=$_.WorkingSet64; private_bytes=$_.PrivateMemorySize64; handles=$_.HandleCount; threads=$_.Threads.Count} })
    $stage12Memory = Get-CimInstance Win32_OperatingSystem
    $stage12Cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
    @{utc=[DateTime]::UtcNow.ToString('o'); elapsed=$stage12Watch.Elapsed.TotalSeconds; free_physical_kb=$stage12Memory.FreePhysicalMemory; free_virtual_kb=$stage12Memory.FreeVirtualMemory; cpu_percent=$stage12Cpu.PercentProcessorTime; processes=$stage12Processes} | ConvertTo-Json -Depth 5 -Compress | Add-Content -Encoding UTF8 -LiteralPath (Join-Path $stage12Output ($stage12Stem + '.jsonl'))
    Start-Sleep -Seconds 5
}
