$ErrorActionPreference='Stop'
$workspace=(Resolve-Path -LiteralPath 'F:/量化git项目').Path.TrimEnd('\')
$local=Join-Path $workspace 'qlib/local'
$receipt=Join-Path $local 'audits/minute_retirement_20261107'
$archiveReport=Join-Path $receipt 'archive_inventory.json'
$verifyReport=Join-Path $receipt 'daily_verification.json'
if(-not (Test-Path -LiteralPath $archiveReport)){throw '压缩包覆盖尚未验收'}
$verification=Get-Content -LiteralPath $verifyReport -Raw | ConvertFrom-Json
if(-not $verification.minute_loader_unused -or -not $verification.minute_execution_rejected){throw '独立日线未通过验收'}
$archives=Get-Content -LiteralPath $archiveReport -Raw | ConvertFrom-Json
foreach($item in $archives.retained){
 $file=Get-Item -LiteralPath $item.path
 if($file.Length -ne $item.size){throw "压缩包大小已变动 $($item.path)"}
}
$targets=@()
foreach($freq in @('1min','5min')){
 $base=(Resolve-Path -LiteralPath (Join-Path $workspace "历史数据/A股分钟行情/$freq")).Path.TrimEnd('\')
 foreach($folder in Get-ChildItem -LiteralPath $base -Directory){
  if($folder.Name -notmatch '^\d{4}$'){continue}
  $resolved=(Resolve-Path -LiteralPath $folder.FullName).Path.TrimEnd('\')
  if(([IO.Path]::GetDirectoryName($resolved)) -ne $base){throw '解压目录越界'}
  if($folder.Attributes -band [IO.FileAttributes]::ReparsePoint){throw '解压目录是链接'}
  if(Get-ChildItem -LiteralPath $resolved -Recurse -Force -Attributes ReparsePoint){throw '解压目录包含链接'}
  $targets+= $resolved
 }
}
foreach($relative in @('data/cn_1min_history','data/web_smoke_5min')){
 $path=Join-Path $local $relative
 if(Test-Path -LiteralPath $path){
  $resolved=(Resolve-Path -LiteralPath $path).Path.TrimEnd('\')
  $expected=(Join-Path $local $relative).Replace('/','\').TrimEnd('\')
  if($resolved -ne $expected -or -not $resolved.StartsWith($workspace+'\',[StringComparison]::OrdinalIgnoreCase)){throw '派生数据库路径越界'}
  if((Get-Item -LiteralPath $resolved).Attributes -band [IO.FileAttributes]::ReparsePoint){throw '派生数据库是链接'}
  $targets+= $resolved
 }
}
$old=Join-Path $local 'data/cn_1min_history'
if(Test-Path -LiteralPath $old){
 foreach($name in @('source.json','build_progress.json')){
  Copy-Item -LiteralPath (Join-Path $old $name) -Destination (Join-Path $receipt ('retired_'+$name)) -Force
 }
 $quality=Join-Path $old 'audit'
 foreach($file in Get-ChildItem -LiteralPath $quality -Recurse -File | Where-Object Name -In @('summary.json','legend.json','plan.json','repair_verification.json')){
  $relative=$file.FullName.Substring($old.Length+1)
  $dest=Join-Path (Join-Path $receipt 'retired_metadata') $relative
  New-Item -ItemType Directory -Force -Path ([IO.Path]::GetDirectoryName($dest)) | Out-Null
  Copy-Item -LiteralPath $file.FullName -Destination $dest -Force
 }
}
$state=Invoke-RestMethod 'http://127.0.0.1:8765/api/state'
if($state.data_source.feature_provider.class -ne 'DailyFeatureProvider'){throw '网页当前数据源不是独立日线库'}
if($state.jobs | Where-Object status -eq 'running'){throw '仍有运行中的任务'}
$listener=Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object -First 1
$owner=Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
$server=Join-Path $local 'web/server.py'
if(-not $owner.CommandLine.Replace('/','\').Contains($server.Replace('/','\'))){throw '服务进程不属于当前项目'}
$log=[ordered]@{started=(Get-Date).ToString('s');targets=$targets;removed=@();removed_bytes=0;archives=@($archives.retained).Count}
$log | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $receipt 'deletion.json') -Encoding utf8
Stop-Process -Id $owner.ProcessId
try {
 foreach($path in $targets){
  $bytes=(Get-ChildItem -LiteralPath $path -Recurse -File | Measure-Object -Property Length -Sum).Sum
  Remove-Item -LiteralPath $path -Recurse -Force
  if(Test-Path -LiteralPath $path){throw "目录删除失败 $path"}
  $log.removed+= $path
  $log.removed_bytes+= [long]$bytes
  $log | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $receipt 'deletion.json') -Encoding utf8
  Write-Output "Removed $path"
 }
 foreach($item in $archives.retained){
  $file=Get-Item -LiteralPath $item.path
  if($file.Length -ne $item.size){throw "压缩包变动 $($item.path)"}
 }
 $log['completed']=(Get-Date).ToString('s')
 $log['archive_preservation_verified']=$true
 $log | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $receipt 'deletion.json') -Encoding utf8
}
finally {
 $python=Join-Path $workspace 'qlib/.venv/Scripts/python.exe'
 Start-Process -FilePath $python -ArgumentList @(('"' + $server + '"'),'--port','8765') -WorkingDirectory $local -WindowStyle Hidden -RedirectStandardOutput (Join-Path $local 'web/server.log') -RedirectStandardError (Join-Path $local 'web/server-error.log')
}
Write-Output ('Deleted GB '+[math]::Round($log.removed_bytes/1e9,2))




