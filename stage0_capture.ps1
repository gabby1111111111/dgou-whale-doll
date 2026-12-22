param(
  [string]$Port = "",
  [int]$Seconds = 45,
  [string]$Sketch = "",
  [string]$OutDir = "",
  [string]$Cli = "E:\tools\arduino-cli\arduino-cli.exe"
)
# 阶段 0：编译烧录指定固件并抓串口日志（默认使用 stage0_build\A_sensor1_test；也可指定 firmware\stage0_board_selftest）
$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
if (-not $Sketch) {
  $Sketch = Join-Path $RepoRoot "stage0_build\A_sensor1_test"
}
if (-not $OutDir) {
  $OutDir = Join-Path $RepoRoot "stage0_logs"
}
$fqbn = "esp32:esp32:esp32s3:CDCOnBoot=cdc"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

if (-not $Port) {
  $boards = & $Cli board list --format json | ConvertFrom-Json
  $cand = $boards.detected_ports | Where-Object { $_.port.protocol -eq "serial" -and $_.port.address -ne "COM1" } | Select-Object -First 1
  if (-not $cand) { Write-Output "NO_BOARD: 没找到串口开发板（只有 COM1 或无设备）"; exit 2 }
  $Port = $cand.port.address
}
Write-Output "USING_PORT=$Port"
Write-Output "USING_SKETCH=$Sketch"

& $Cli compile --fqbn $fqbn --upload --port $Port $Sketch 2>&1 | Tee-Object -FilePath (Join-Path $OutDir "upload_$(Get-Date -Format yyyyMMdd_HHmmss).log")
if ($LASTEXITCODE -ne 0) { Write-Output "UPLOAD_FAILED exit=$LASTEXITCODE"; exit 3 }

$log = Join-Path $OutDir ("serial_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".log")
$sp = New-Object System.IO.Ports.SerialPort $Port, 115200, [System.IO.Ports.Parity]::None, 8, [System.IO.Ports.StopBits]::One
$sp.NewLine = "`n"
$sp.ReadTimeout = 500
$sp.Open()
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$writer = New-Object System.IO.StreamWriter($log, $false, (New-Object System.Text.UTF8Encoding($false)))
try {
  while ($sw.Elapsed.TotalSeconds -lt $Seconds) {
    try {
      $line = $sp.ReadLine().Trim()
      if ($line) {
        $ts = (Get-Date).ToString("HH:mm:ss.fff")
        $writer.WriteLine("$ts,$line"); $writer.Flush()
        Write-Output "$ts,$line"
      }
    } catch [System.TimeoutException] { }
  }
} finally {
  $sp.Close(); $writer.Close()
  Write-Output "LOG_SAVED=$log"
}
