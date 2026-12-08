param([string]$Distro = 'Ubuntu-24.04')
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$env:PATH = (($env:PATH -split ';') | Where-Object { $_ -notmatch '^\\\\wsl(\.localhost|\$)\\Ubuntu\\' }) -join ';'
$env:WSL_UTF8 = '1'
function Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed ($LASTEXITCODE)" }
}
$root = (& wsl -d $Distro -u root -- wslpath -a $PSScriptRoot.Replace('\', '/')).Trim()
if ($LASTEXITCODE -ne 0) { throw 'WSL path conversion failed' }
function LinuxGo([string]$Directory, [string[]]$Arguments) {
    Checked 'wsl' (@('-d', $Distro, '-u', 'root', '--cd', $Directory, '--', 'env', 'PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', 'CGO_ENABLED=0', 'GOMAXPROCS=2', 'go') + $Arguments)
}
New-Item -ItemType Directory -Force bin, results | Out-Null
LinuxGo "$root/../kind-go-lab" @('test', '-p', '2', './...')
LinuxGo "$root/../kind-go-lab" @('build', '-trimpath', '-ldflags=-s -w', '-o', 'bin/lab', './cmd/lab')
Checked 'docker' @('build', '-f', '../kind-go-lab/Dockerfile.local', '-t', 'go-lab:stage4', '../kind-go-lab')
Checked 'kind' @('load', 'docker-image', 'go-lab:stage4', '--name', 'go-lab')
& "$PSScriptRoot/monitor.ps1" build -Distro $Distro
& "$PSScriptRoot/monitor.ps1" deploy -Distro $Distro
foreach ($name in @('faultguard', 'faultload')) {
    LinuxGo $root @('build', '-trimpath', '-ldflags=-s -w', '-o', "bin/bpfgo-$name", "./cmd/$name")
}
Checked 'wsl' @('-d', $Distro, '-u', 'root', '--cd', "$root/scripts", '--', 'python3', '-m', 'unittest', 'test_analyze_faults.py')
Checked 'wsl' @('-d', $Distro, '-u', 'root', '--cd', $root, '--', 'python3', '-u', 'scripts/fault_experiment.py')
