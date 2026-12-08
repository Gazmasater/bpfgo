param([switch]$Live, [switch]$Stage6, [string]$Distro = 'Ubuntu-24.04')
$ErrorActionPreference = 'Stop'
if ($Live -and $Stage6) { throw 'Use -Stage6 for recorded-input comparison, or -Live for new capture.' }
Set-Location $PSScriptRoot
$env:PATH = (($env:PATH -split ';') | Where-Object { $_ -notmatch '^\\\\wsl(\.localhost|\$)\\Ubuntu\\' }) -join ';'
$env:WSL_UTF8 = '1'
function Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed ($LASTEXITCODE)" }
}
$root = (& wsl -d $Distro -u root -- wslpath -a $PSScriptRoot.Replace('\', '/')).Trim()
if ($LASTEXITCODE -ne 0) { throw 'WSL path conversion failed' }
function LinuxGo([string[]]$Arguments) {
    Checked 'wsl' (@('-d', $Distro, '-u', 'root', '--cd', $root, '--', 'env', 'PATH=/usr/local/go/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin', 'CGO_ENABLED=0', 'GOMAXPROCS=2', 'go') + $Arguments)
}
New-Item -ItemType Directory -Force bin, experiments/results | Out-Null
LinuxGo @('test', '-p', '2', './...')
LinuxGo @('build', '-trimpath', '-ldflags=-s -w', '-o', 'bin/analyzer', './cmd/analyzer')
if ($Stage6) { LinuxGo @('build', '-trimpath', '-ldflags=-s -w', '-o', 'bin/relations', './cmd/relations') }
if ($Live) {
    foreach ($name in @('faultguard', 'faultload')) { LinuxGo @('build', '-trimpath', '-ldflags=-s -w', '-o', "bin/bpfgo-$name", "./cmd/$name") }
}
Checked 'wsl' @('-d', $Distro, '-u', 'root', '--cd', "$root/experiments", '--', 'python3', '-m', 'unittest', 'test_compare.py')
$script = if ($Stage6) { 'experiments/stage6.py' } elseif ($Live) { 'experiments/live.py' } else { 'experiments/compare.py' }
Checked 'wsl' @('-d', $Distro, '-u', 'root', '--cd', $root, '--', 'python3', '-u', $script)
