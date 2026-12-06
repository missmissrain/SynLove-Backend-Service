# 后台业务启动入口。参数Python使用现有依赖环境；ExistingNodeConfig仅首次复用中转连接配置。
param(
  [string]$Python = "python",
  [Parameter(Mandatory=$true)][string]$AgentRoot,
  [string]$ExistingNodeConfig,
  [string]$RssHubEntry,
  [switch]$DirectOnly
)
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$serviceRoot = Split-Path $PSScriptRoot -Parent
$sharedRoot = (Resolve-Path -LiteralPath $AgentRoot).Path
if (-not (Test-Path -LiteralPath (Join-Path $sharedRoot "kernel\transport\ServiceTransport.py") -PathType Leaf)) {
  throw "AgentRoot 缺少共享 kernel/transport/ServiceTransport.py"
}
# 显式共享源码传给宿主及所有Worker，不根据相邻目录猜测安装版本。
$pathEntries = @($sharedRoot, $env:PYTHONPATH) | Where-Object { $_ }
$env:PYTHONPATH = $pathEntries -join [IO.Path]::PathSeparator

$setupArgs = @((Join-Path $serviceRoot "businessRuntime\BackendSetup.py"))
if ($ExistingNodeConfig) { $setupArgs += @("--existing-node-config", $ExistingNodeConfig) }
& $Python @setupArgs
if ($LASTEXITCODE -ne 0) { throw "后台配置初始化失败" }
$runArgs = @((Join-Path $serviceRoot "businessRuntime\BackendSupervisor.py"),
  "--config", (Join-Path $serviceRoot "businessRuntime\config\serviceConfig.json"))
if (-not $DirectOnly) {
  $runArgs += @("--relay-config", (Join-Path $serviceRoot "relayNode\config\node.json"))
}
if ($RssHubEntry) { $runArgs += @("--rsshub-entry", $RssHubEntry) }
& $Python @runArgs
exit $LASTEXITCODE
