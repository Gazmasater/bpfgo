param([string]$Distro='Ubuntu-24.04', [ValidateSet('pilot','ramp','control')][string]$Experiment='pilot')
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$env:PATH=(($env:PATH -split ';') | Where-Object { $_ -notmatch '^\\\\wsl(\.localhost|\$)\\Ubuntu\\' }) -join ';'
$env:WSL_UTF8='1'
function Checked([string]$Exe,[string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed ($LASTEXITCODE)" }
}
$root=(& wsl -d $Distro -u root -- wslpath -a $PSScriptRoot.Replace('\','/')).Trim()
if ($LASTEXITCODE -ne 0) { throw 'WSL path conversion failed' }
$lab=Join-Path (Split-Path $PSScriptRoot -Parent) 'kind-go-lab'
$linuxLab=(& wsl -d $Distro -u root -- wslpath -a $lab.Replace('\','/')).Trim()
function LinuxGo([string]$Directory,[string[]]$Arguments) {
    Checked 'wsl' (@('-d',$Distro,'-u','root','--cd',$Directory,'--','env','PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','CGO_ENABLED=0','GOMAXPROCS=2','go')+$Arguments)
}
LinuxGo $root @('test','-p','2','./...')
LinuxGo $linuxLab @('test','./cmd/lab')
LinuxGo $linuxLab @('build','-trimpath','-ldflags=-s -w','-o','bin/lab','./cmd/lab')
Checked 'docker' @('build','-f',"$lab/Dockerfile.local",'-t','go-lab:stage7',$lab)
Checked 'kind' @('load','docker-image','go-lab:stage7','--name','go-lab')
foreach ($name in @('faultload','metricsprobe','faultguard')) {
    LinuxGo $root @('build','-trimpath','-ldflags=-s -w','-o',"bin/bpfgo-$name","./cmd/$name")
}
Checked 'wsl' @('-d',$Distro,'-u','root','--cd',$root,'--','python3','-m','unittest','discover','-s','experiments','-p','test_*.py')
$runArguments=@('-d',$Distro,'-u','root','--cd',$root,'--','env','PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','python3','-u','experiments/overload_live.py')
if ($Experiment -eq 'ramp') { $runArguments += @('--plan','experiments/overload-long-plan.json') }
if ($Experiment -eq 'control') { $runArguments += @('--plan','experiments/overload-negative-plan.json') }
Checked 'wsl' $runArguments
