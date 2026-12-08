param([string]$Distro='Ubuntu-24.04')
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
function LinuxGo([string[]]$Arguments) {
    Checked 'wsl' (@('-d',$Distro,'-u','root','--cd',$root,'--','env','PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','CGO_ENABLED=0','GOMAXPROCS=2','go')+$Arguments)
}
# Keep previous experiments replayable before replacing the local driver.
if (Test-Path -LiteralPath 'bin/bpfgo-faultload') {
    $driverHash=(Get-FileHash -Algorithm SHA256 bin/bpfgo-faultload).Hash.ToLowerInvariant()
    $archiveDir=Join-Path $PSScriptRoot ('bin/archive/'+$driverHash)
    New-Item -ItemType Directory -Force -Path $archiveDir | Out-Null
    $archiveDriver=Join-Path $archiveDir 'bpfgo-faultload'
    if (-not (Test-Path -LiteralPath $archiveDriver)) { Copy-Item -LiteralPath bin/bpfgo-faultload -Destination $archiveDriver }
    if ((Get-FileHash -Algorithm SHA256 $archiveDriver).Hash.ToLowerInvariant() -ne $driverHash) { throw 'Archived driver hash mismatch' }
}
New-Item -ItemType Directory -Force -Path bin/stage9 | Out-Null
LinuxGo @('test','-p','2','./...')
LinuxGo @('build','-p','2','-trimpath','-ldflags=-s -w','-o','bin/bpfgo-faultload','./cmd/faultload')
Copy-Item -LiteralPath bin/bpfgo-faultload -Destination bin/stage9/bpfgo-faultload
LinuxGo @('build','-p','2','-trimpath','-ldflags=-s -w','-o','bin/bpfgo-linux','.')
Checked 'wsl' @('-d',$Distro,'-u','root','--cd',$root,'--','python3','-m','unittest','discover','-s','experiments','-p','test_*.py')
Checked 'docker' @('build','-f','deploy/Dockerfile.kind','-t','bpfgo:stage9','.')
Checked 'docker' @('build','-f','deploy/Dockerfile.faultload','-t','bpfgo-faultload:stage9','.')
Checked 'kind' @('load','docker-image','bpfgo:stage9','bpfgo-faultload:stage9','--name','go-lab')
Checked 'wsl' @('-d',$Distro,'-u','root','--cd',$root,'--','env','PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','python3','-u','experiments/stage9.py')
