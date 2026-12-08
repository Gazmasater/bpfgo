param(
    [ValidateSet('build', 'deploy', 'forward', 'status', 'snapshot', 'tcpcheck')]
    [string]$Action = 'status',
    [string]$Kubeconfig = (Join-Path $PSScriptRoot '../kind-go-lab/.kube/config'),
    [string]$Distro = 'Ubuntu-24.04',
    [int]$Port = 19464
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
# Discard stale PATH entries for an absent distro without changing user settings.
$env:PATH = (($env:PATH -split ';') | Where-Object { $_ -notmatch '^\\\\wsl(\.localhost|\$)\\Ubuntu\\' }) -join ';'
$env:WSL_UTF8 = '1'
$utf8 = New-Object Text.UTF8Encoding($false)
function Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed ($LASTEXITCODE)" }
}
function Kube { Checked 'kubectl' (@('--kubeconfig', $Kubeconfig) + $args) }
function LinuxGo {
    $linuxPath = (& wsl -d $Distro -u root -- wslpath -a $PSScriptRoot.Replace('\', '/')).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'WSL path conversion failed' }
    Checked 'wsl' (@('-d', $Distro, '-u', 'root', '--cd', $linuxPath, '--', 'env', 'PATH=/usr/local/go/bin:/usr/sbin:/usr/bin:/sbin:/bin', 'CGO_ENABLED=0', 'GOMAXPROCS=2', 'go') + $args)
}
New-Item -ItemType Directory -Force bin, results | Out-Null
switch ($Action) {
    'build' {
        LinuxGo generate ./...
        LinuxGo test -p 2 ./...
        LinuxGo build -p 2 -trimpath '-ldflags=-s -w' -o bin/bpfgo-linux .
        Checked 'docker' @('build', '-f', 'deploy/Dockerfile.kind', '-t', 'bpfgo:stage4', '.')
    }
    'deploy' {
        Checked 'kind' @('load', 'docker-image', 'bpfgo:stage4', '--name', 'go-lab')
        $config = & kubectl --kubeconfig $Kubeconfig -n go-lab create configmap bpfgo-groups --from-file=groups.json=deploy/groups.json --dry-run=client -o json
        if ($LASTEXITCODE -ne 0) { throw 'ConfigMap generation failed' }
        [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'bin/groups-configmap.json'), ($config -join "`n"), $utf8)
        Kube apply -f bin/groups-configmap.json
        Kube apply -f deploy/kubernetes.yaml
        Kube -n go-lab rollout restart daemonset/bpfgo
        Kube -n go-lab rollout status daemonset/bpfgo --timeout=120s
    }
    'forward' {
        Write-Output "Pod metrics: http://127.0.0.1:$Port/pods (keep this terminal open)"
        Kube -n go-lab port-forward --address 127.0.0.1 svc/bpfgo "${Port}:9464"
    }
    'status' {
        Kube -n go-lab get daemonset/bpfgo
        $data = Invoke-RestMethod "http://127.0.0.1:$Port/pods"
        $data.pods | Select-Object pod, phase, connect_established, accepted, connect_errors, connect_mean_ms, inbound_connections_per_second | Format-Table -AutoSize
        $data.health | Format-List
    }
    'snapshot' {
        $dir = Join-Path $PSScriptRoot ('results/snapshot-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
        New-Item -ItemType Directory -Path $dir | Out-Null
        foreach ($endpoint in @('pods', 'metrics', 'groups')) {
            $content = (Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$Port/$endpoint").Content
            $extension = if ($endpoint -eq 'metrics') { 'prom' } else { 'json' }
            [IO.File]::WriteAllText((Join-Path $dir "$endpoint.$extension"), $content, $utf8)
        }
        Kube -n go-lab get 'pods,services,endpointslices' -o json | Set-Content -Encoding UTF8 (Join-Path $dir 'kubernetes.json')
        Write-Output "Saved: $dir"
    }
    'tcpcheck' {
        LinuxGo build -p 2 -trimpath '-ldflags=-s -w' -o bin/tcpcheck-linux ./cmd/tcpcheck
        Checked 'docker' @('build', '-f', 'deploy/Dockerfile.tcpcheck', '-t', 'bpfgo-tcpcheck:stage2', '.')
        Checked 'kind' @('load', 'docker-image', 'bpfgo-tcpcheck:stage2', '--name', 'go-lab')
        Kube -n go-lab delete job tcpcheck --ignore-not-found=true
        Kube apply -f deploy/tcpcheck.yaml
        Kube -n go-lab wait --for=condition=complete job/tcpcheck --timeout=100s
        Kube -n go-lab logs job/tcpcheck
    }
}
