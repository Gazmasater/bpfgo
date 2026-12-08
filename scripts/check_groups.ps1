param(
    [string]$Kubeconfig = (Join-Path $PSScriptRoot '../../kind-go-lab/.kube/config'),
    [string]$URL = 'http://127.0.0.1:19464'
)
$ErrorActionPreference = 'Stop'
Set-Location (Join-Path $PSScriptRoot '..')
$utf8 = New-Object Text.UTF8Encoding($false)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$dir = Join-Path $PWD "results/groups-$stamp"
New-Item -ItemType Directory -Force $dir | Out-Null
$baseline = "groups-base-$stamp"
$skew = "groups-skew-$stamp"
function Kube {
    & kubectl --kubeconfig $Kubeconfig --request-timeout=30s @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed: $args" }
}
function Save($Name, $Value) {
    [IO.File]::WriteAllText((Join-Path $dir $Name),($Value | ConvertTo-Json -Depth 60),$utf8)
}
function Capture {
    $raw = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "$URL/groups").Content
    [IO.File]::AppendAllText((Join-Path $dir 'groups.jsonl'),$raw.Trim()+"`n",$utf8)
    return ($raw | ConvertFrom-Json)
}
function Incoming($Report) {
    return @($Report.groups[0].dependency_orbits | Where-Object direction -eq 'inbound')[0].comparisons[0]
}
function Wait-Phase([string]$Phase,[string]$State,[long]$MinimumSequence,[int]$Timeout) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    do {
        $report=Capture
        if ($report.reliable -and $report.window_sequence -ge $MinimumSequence) {
            $comparison=Incoming $report
            if ($comparison.state -eq $State -and $comparison.reference_median -gt 3) {
                Save "$Phase.json" $report
                $stats=Kube get --raw /api/v1/nodes/go-lab-control-plane/proxy/stats/summary | ConvertFrom-Json
                Save "$Phase-resources.json" @($stats.pods | Where-Object { $_.podRef.namespace -eq 'go-lab' })
                Write-Host "$Phase`: window=$($report.window_sequence), reference=$($comparison.reference_median) connections/s, state=$State"
                return $report
            }
        }
        Start-Sleep -Seconds 5
    } while ($timer.Elapsed.TotalSeconds -lt $Timeout)
    throw "Timed out waiting for $Phase ($State); evidence in $dir"
}
function Start-Load([string]$Name,[string]$Target,[int]$Seconds,[int]$Instances) {
    $job=@{
        apiVersion='batch/v1'; kind='Job'; metadata=@{name=$Name;namespace='go-lab'}
        spec=@{backoffLimit=0;activeDeadlineSeconds=($Seconds+45);ttlSecondsAfterFinished=86400;template=@{
            metadata=@{labels=@{app='group-loadgen'}}
            spec=@{restartPolicy='Never';automountServiceAccountToken=$false;securityContext=@{runAsNonRoot=$true;runAsUser=65532;seccompProfile=@{type='RuntimeDefault'}};containers=@(@{
                name='load';image='go-lab:stage1';imagePullPolicy='IfNotPresent'
                args=@('load','-url',$Target,'-rps','20','-duration',"${Seconds}s",'-warmup','0s','-expected-instances',"$Instances")
                resources=@{requests=@{cpu='50m';memory='32Mi'};limits=@{cpu='500m';memory='128Mi'}}
                securityContext=@{allowPrivilegeEscalation=$false;readOnlyRootFilesystem=$true;capabilities=@{drop=@('ALL')}}
            })}
        }}
    }
    Save "$Name.json" $job
    Kube apply -f (Join-Path $dir "$Name.json") | Out-Host
}
function Wait-Load([string]$Name) {
    $timer=[Diagnostics.Stopwatch]::StartNew()
    do {
        $job=Kube -n go-lab get job $Name -o json | ConvertFrom-Json
        if ($job.status.failed -gt 0) { throw "Load Job $Name failed" }
        if ($job.status.succeeded -gt 0) {
            $log=Kube -n go-lab logs "job/$Name"
            $result=($log -join "`n") | ConvertFrom-Json
            Save "$Name-summary.json" $result
            if ($result.errors -ne 0 -or $result.dropped -ne 0 -or $result.completed -ne $result.planned) { throw "Load $Name was incomplete" }
            return
        }
        $null=Capture
        Start-Sleep -Seconds 5
    } while ($timer.Elapsed.TotalSeconds -lt 320)
    throw "Job $Name timed out"
}

try {
    $initial=Capture
    if ($initial.groups.Count -ne 1 -or $initial.groups[0].group.permutations.Count -ne 6) { throw 'Expected the explicitly configured S3 group' }
    $pods=Kube -n go-lab get pods -l app=api -o json | ConvertFrom-Json
    $target=@($pods.items | Where-Object { $_.metadata.uid -eq $initial.groups[0].slots[2].pod_uid })[0]
    if (-not $target.status.podIP) { throw 'Target Pod IP unavailable' }
    Save 'target.json' @{pod=$target.metadata.name;pod_uid=$target.metadata.uid;pod_ip=$target.status.podIP;initial_window=$initial.window_sequence}
    Start-Load $baseline 'http://api:8080/api/items/1' 270 3
    $normal=Wait-Phase 'normal' 'normal' ($initial.window_sequence+2) 100
    Start-Load $skew "http://$($target.status.podIP):8080/api/items/1" 100 1
    $anomaly=Wait-Phase 'anomaly' 'anomalous' ($normal.window_sequence+2) 110
    $deviations=@((Incoming $anomaly).values | Where-Object state -eq 'anomalous')
    if ($deviations.Count -ne 1 -or $deviations[0].pod_uid -ne $target.metadata.uid) { throw 'Detector selected the wrong Pod(s)' }
    Wait-Load $skew
    $afterSkew=Capture
    $recovery=Wait-Phase 'recovery' 'normal' ($afterSkew.window_sequence+2) 100
    Wait-Load $baseline
    Save 'final-pods.json' (Invoke-RestMethod "$URL/pods")
    [IO.File]::WriteAllText((Join-Path $dir 'metrics.prom'),(Invoke-WebRequest -UseBasicParsing "$URL/metrics").Content,$utf8)
    Save 'verified.json' @{passed=$true;target=$target.metadata.name;target_uid=$target.metadata.uid;normal_window=$normal.window_sequence;anomaly_window=$anomaly.window_sequence;recovery_window=$recovery.window_sequence}
    Write-Output "Verified detector evidence: $dir"
} finally {
    # Only the two Jobs created by this invocation are removed; the API keeps running.
    & kubectl --kubeconfig $Kubeconfig -n go-lab delete job $baseline $skew --ignore-not-found=true | Out-Host
}
