$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

$pyExe = $null
$pyPrefix = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
  & py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" *> $null
  if ($LASTEXITCODE -eq 0) {
    $pyExe = "py"
    $pyPrefix = @("-3")
  }
}
if (-not $pyExe) {
  if (Get-Command python -ErrorAction SilentlyContinue) {
    & python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" *> $null
    if ($LASTEXITCODE -eq 0) {
      $pyExe = "python"
    }
  }
}
if (-not $pyExe) {
  [Console]::Error.WriteLine("Python 3.11+ nao encontrado ou versao inferior a 3.11. Instale Python 3.11 ou superior em https://www.python.org/downloads/ e marque 'Add python.exe to PATH'.")
  exit 1
}

$runner = Join-Path $scriptDir "run.py"
$invokeArgs = @()
$invokeArgs += $pyPrefix
$invokeArgs += $runner
foreach ($arg in $args) { $invokeArgs += $arg }
& $pyExe @invokeArgs
exit $LASTEXITCODE
