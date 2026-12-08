param([string]$Distro='Ubuntu-24.04', [string]$Plan='experiments/stage10-plan.json', [string]$RestoreOnly='', [string]$ReportOnly='')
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
function Linux([string]$Directory,[string[]]$Arguments) {
    Checked 'wsl' (@('-d',$Distro,'-u','root','--cd',$Directory,'--','env','PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','GOMAXPROCS=2')+$Arguments)
}
if ($RestoreOnly) { Linux $root @('python3','-u','experiments/stage10.py','--restore-only',$RestoreOnly); exit }
if ($ReportOnly) { Checked 'python' @('experiments/stage10_report.py',$ReportOnly); exit }
# Preserve the verified measurement binaries/images: build only the optional API.
foreach ($tag in @('bpfgo:stage9','bpfgo-faultload:stage9')) {
    Checked 'docker' @('image','inspect',$tag,'--format','{{.Id}}')
}
Linux $root @('python3','-m','unittest','discover','-s','experiments','-p','test_stage10.py')
Linux $root @('env','CGO_ENABLED=0','go','build','-p','2','-trimpath','-ldflags=-s -w','-o','bin/stage10/stage10clock','./cmd/stage10clock')
Checked 'docker' @('build','-f','deploy/Dockerfile.stage10clock','-t','bpfgo-faultload:stage10-clock','.')
$labRoot=$root+'/../kind-go-lab'
Linux $labRoot @('env','CGO_ENABLED=1','CC=clang','go','test','-race','-p','2','./...')
Linux $labRoot @('env','CGO_ENABLED=0','go','build','-p','2','-trimpath','-ldflags=-s -w','-o','bin/stage10/lab','./cmd/lab')
Checked 'docker' @('build','-f','../kind-go-lab/Dockerfile.stage10','-t','go-lab:stage10','../kind-go-lab')
Checked 'kind' @('load','docker-image','go-lab:stage10','bpfgo:stage9','bpfgo-faultload:stage10-clock','--name','go-lab')
Linux $root @('python3','-u','experiments/stage10.py','--plan',$Plan)
