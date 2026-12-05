#Requires -Version 5.1
# Windows real-VS-Code-host E2E orchestration (equivalent to scripts/test.sh Linux/Xvfb path).
# Never pollute the user's real VS Code config or the system %TEMP%: all artifacts live
# in an isolated run dir. ASCII-only source so Windows PowerShell 5.1 parses it reliably.
$ErrorActionPreference = 'Stop'

function Say([string]$message) { Write-Host "`n==> $message" }
function Quote-Arg([string]$arg) { return '"' + $arg.Replace('"', '\"') + '"' }
function Write-Utf8NoBom([string]$path, [string]$text) {
  [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
}

$ROOT = Split-Path -Parent $PSScriptRoot
$exitCode = 0
$runDir = $null
$mockProc = $null
$resultFile = $null
$vscodeLogPath = $null

try {
  # ---------------------------------------------------------------- 1. Python
  $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
  if (-not $pythonCommand) { throw 'python not found on PATH' }
  $pythonExe = $pythonCommand.Source

  # ------------------------------------------------------------- 2. run dir
  $origTemp = $env:TEMP
  if (-not $origTemp) { $origTemp = [System.IO.Path]::GetTempPath().TrimEnd('\') }
  $runDir = Join-Path $origTemp ('reelcase-e2e-' + [guid]::NewGuid().ToString('N'))
  $extPackage = Join-Path $runDir 'extension-package'
  $workspace = Join-Path $runDir 'workspace'
  $userData = Join-Path $runDir 'user-data'
  $extensions = Join-Path $runDir 'extensions'
  $homeDir = Join-Path $runDir 'home'
  $tmp = Join-Path $runDir 'tmp'
  $logs = Join-Path $runDir 'logs'
  foreach ($dir in @($extPackage, $workspace, $userData, $extensions, $homeDir, $tmp, $logs,
                     (Join-Path $workspace 'fixtures'), (Join-Path $homeDir '.reelcase'))) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
  }

  # Isolation must be in place before any child process starts.
  $env:HOME = $homeDir
  $env:TEMP = $tmp
  $env:TMP = $tmp
  $env:TMPDIR = $tmp
  $env:XDG_CONFIG_HOME = Join-Path $homeDir '.config'
  $env:PYTHONUTF8 = '1'
  $env:PYTHONIOENCODING = 'utf-8'
  $env:PYTHONDONTWRITEBYTECODE = '1'
  $resultFile = Join-Path $env:TEMP 'tf-ext-test-result.json'
  $vscodeLogPath = Join-Path $logs 'vscode.log'
  Write-Host "Run dir: $runDir"
  Write-Host "Result JSON: $resultFile"

  # ------------------------------------------------------------- 3. VSIX
  Say 'Build VSIX'
  & $pythonExe (Join-Path $ROOT 'build_vsix.py')
  if ($LASTEXITCODE -ne 0) { throw "build_vsix.py failed (exit $LASTEXITCODE)" }

  $pkg = Get-Content (Join-Path $ROOT 'package.json') -Raw -Encoding UTF8 | ConvertFrom-Json
  $vsixName = $pkg.name.ToString() + '-' + $pkg.version.ToString() + '.vsix'
  $vsix = Join-Path (Split-Path -Parent $ROOT) $vsixName
  if (-not (Test-Path -LiteralPath $vsix -PathType Leaf)) { throw "Built VSIX not found: $vsix" }

  $extractPy = @'
import pathlib
import sys
import zipfile

vsix, target = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
if not vsix.is_file():
    raise SystemExit(f"Built VSIX not found: {vsix}")
with zipfile.ZipFile(vsix) as archive:
    for info in archive.infolist():
        if not info.filename.startswith("extension/") or info.is_dir():
            continue
        relative = pathlib.PurePosixPath(info.filename[len("extension/"):])
        if ".." in relative.parts:
            raise SystemExit(f"Unsafe path in VSIX: {info.filename}")
        output = target.joinpath(*relative.parts)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(archive.read(info))
print(f"VSIX extracted to {target}")
'@
  $extractPy | & $pythonExe - $vsix $extPackage
  if ($LASTEXITCODE -ne 0) { throw 'VSIX extraction failed (unsafe path check included)' }

  # --------------------------------------------------- 4/5. workspace & config
  Copy-Item -LiteralPath (Join-Path $ROOT 'test/fixtures/sample_calc.py') `
    -Destination (Join-Path $workspace 'fixtures/sample_calc.py') -Force
  # Blackbox replay needs the framework config; copy only into the isolated workspace.
  Copy-Item -LiteralPath (Join-Path $ROOT 'framework_config.json') `
    -Destination (Join-Path $workspace 'framework_config.json') -Force

  $configJson = @'
{
  "active": "mock",
  "profiles": {
    "mock": {
      "name": "mock",
      "base_url": "http://127.0.0.1:8765/v1",
      "model": "local-integration-mock",
      "api_key": "local-only",
      "planner_model": "local-integration-mock",
      "generator_model": "local-integration-mock",
      "triage_model": "local-integration-mock",
      "timeout": 10
    }
  }
}
'@
  foreach ($configTarget in @((Join-Path $extPackage '.reelcase/config.json'),
                              (Join-Path $homeDir '.reelcase/config.json'))) {
    New-Item -ItemType Directory -Path (Split-Path -Parent $configTarget) -Force | Out-Null
    Write-Utf8NoBom $configTarget $configJson
  }

  # ------------------------------------------------------------- 6. mock AI
  Say 'Start local-only mock AI'
  $mockLog = Join-Path $logs 'mock-ai.log'
  $mockErrLog = Join-Path $logs 'mock-ai.err.log'
  # Start-Process is unusable here: the host environment has duplicate Path/PAth
  # keys and Start-Process throws ArgumentException. Launch through cmd.exe so
  # stdout/stderr land in files that we can poll from this script.
  $mockScript = Join-Path $ROOT 'test/mock_ai_server.py'
  $mockPsi = [System.Diagnostics.ProcessStartInfo]::new()
  $mockPsi.FileName = 'cmd.exe'
  $mockPsi.Arguments = '/d /c ""' + $pythonExe + '" "' + $mockScript + '" > "' + $mockLog + '" 2> "' + $mockErrLog + '""'
  $mockPsi.WorkingDirectory = $ROOT
  $mockPsi.UseShellExecute = $false
  $mockProc = [System.Diagnostics.Process]::Start($mockPsi)
  $marker = 'Mock AI server on http://127.0.0.1:8765/v1'
  $ready = $false
  for ($i = 0; $i -lt 100; $i++) {
    if ($mockProc.HasExited) {
      $errText = Get-Content -LiteralPath $mockErrLog -Raw -ErrorAction SilentlyContinue
      throw "mock AI exited early: $errText"
    }
    $content = Get-Content -LiteralPath $mockLog -Raw -ErrorAction SilentlyContinue
    if ($content -and $content.Contains($marker)) { $ready = $true; break }
    Start-Sleep -Milliseconds 100
  }
  if (-not $ready) {
    $outText = Get-Content -LiteralPath $mockLog -Raw -ErrorAction SilentlyContinue
    throw "Timed out waiting for mock AI (port 8765 may be occupied): $outText"
  }

  # ------------------------------------------------------------- 8. VS Code
  $codeExe = $env:VS_CODE_BIN
  if (-not $codeExe) {
    $codeExe = 'C:\Users\Administrator\AppData\Local\Programs\Microsoft VS Code\Code.exe'
  }
  if (-not (Test-Path -LiteralPath $codeExe -PathType Leaf)) {
    throw "VS Code binary not found (override with VS_CODE_BIN): $codeExe"
  }
  $codeExe = (Resolve-Path -LiteralPath $codeExe).Path

  Remove-Item -LiteralPath $resultFile -Force -ErrorAction SilentlyContinue

  $testJs = Join-Path $ROOT 'test/extension.test.js'
  $vscodeArgs = @(
    '--no-sandbox',
    '--disable-gpu',
    '--disable-updates',
    '--disable-workspace-trust',
    '--skip-welcome',
    '--skip-release-notes',
    "--user-data-dir=$userData",
    "--extensions-dir=$extensions",
    "--extensionDevelopmentPath=$extPackage",
    "--extensionTestsPath=$testJs",
    $workspace
  )
  $argLine = ($vscodeArgs | ForEach-Object { Quote-Arg $_ }) -join ' '
  # This host exports ELECTRON_RUN_AS_NODE=1 and a NODE_OPTIONS shim. With those
  # set, Code.exe behaves as plain Node and rejects every Electron/IDE flag
  # ("bad option: --no-sandbox"). Remove them so the real GUI host starts.
  $env:ELECTRON_RUN_AS_NODE = $null
  $env:NODE_OPTIONS = $null
  Say "Real VS Code integration via direct Electron binary: $codeExe"

  $psi = [System.Diagnostics.ProcessStartInfo]::new()
  $psi.FileName = $codeExe
  $psi.Arguments = $argLine
  $psi.WorkingDirectory = $ROOT
  $psi.UseShellExecute = $false
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  # The isolated env vars were set on $env:* earlier; the child inherits them.

  $vsc = [System.Diagnostics.Process]::Start($psi)
  $outTask = $vsc.StandardOutput.ReadToEndAsync()
  $errTask = $vsc.StandardError.ReadToEndAsync()
  $exited = $vsc.WaitForExit(300000)
  if (-not $exited) {
    try { Stop-Process -Id $vsc.Id -Force -ErrorAction SilentlyContinue } catch { }
    $vsc.WaitForExit(5000) | Out-Null
    $timedOutOut = $outTask.Result
    $timedOutErr = $errTask.Result
    Write-Utf8NoBom $vscodeLogPath ($timedOutOut + "`n" + $timedOutErr)
    throw "VS Code did not exit within 300 s and was force-stopped; log: $vscodeLogPath"
  }
  $vsc.WaitForExit() | Out-Null
  $vscodeOut = $outTask.Result
  $vscodeErr = $errTask.Result
  $vscodeStatus = $vsc.ExitCode
  Write-Utf8NoBom $vscodeLogPath ($vscodeOut + "`n" + $vscodeErr)

  # ------------------------------------------------ 9/10. mandatory JSON check
  $validatePy = @'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
if not path.is_file():
    raise SystemExit(f"ERROR: integration result JSON was not written: {path}")
try:
    data = json.loads(path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    raise SystemExit(f"ERROR: invalid integration result JSON {path}: {exc}")
results = data.get("results")
if not isinstance(results, list):
    raise SystemExit("ERROR: integration result JSON has no results array")
total, passed, failed = data.get("total"), data.get("passed"), data.get("failed")
if not all(isinstance(value, int) for value in (total, passed, failed)):
    raise SystemExit("ERROR: integration result JSON has invalid summary counters")
if total != len(results) or passed + failed != total:
    raise SystemExit("ERROR: integration summary counters do not match results")
if failed != 0 or passed != total or any(item.get("ok") is not True for item in results):
    bad = [item for item in results if item.get("ok") is not True]
    raise SystemExit(f"ERROR: integration checks failed ({passed}/{total}); {bad}")
if total < 18:
    raise SystemExit(f"ERROR: expected at least 18 integration checks, got {total}")
print(f"Integration JSON: {passed}/{total} checks passed")
'@
  $validatePy | & $pythonExe - $resultFile
  $jsonStatus = $LASTEXITCODE
  if ($jsonStatus -ne 0 -or $vscodeStatus -ne 0) {
    Write-Host '--- VS Code log (tail) ---'
    if (Test-Path -LiteralPath $vscodeLogPath) {
      Get-Content -LiteralPath $vscodeLogPath -Tail 60
    }
    throw "VS Code integration failed (process exit $vscodeStatus; JSON check exit $jsonStatus)."
  }

  Say 'All available checks passed'
} catch {
  Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
  $exitCode = 1
} finally {
  if ($null -ne $mockProc) {
    try {
      if (-not $mockProc.HasExited) {
        # Kill cmd.exe and its python child as a tree.
        & taskkill /PID $mockProc.Id /T /F | Out-Null
      }
    } catch { }
  }
  if ($runDir -and (Test-Path -LiteralPath $runDir)) {
    if ($env:KEEP_TEST_ARTIFACTS -eq '1') {
      Write-Host "Integration artifacts retained at $runDir"
    } else {
      Remove-Item -LiteralPath $runDir -Recurse -Force -ErrorAction SilentlyContinue
    }
  }
}

exit $exitCode
