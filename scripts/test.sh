#!/usr/bin/env bash
# 一键验证 Reelcase；不安装 npm 包，也不读写调用者的 HOME。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

say() { printf '\n==> %s\n' "$*"; }

say "Python unittest"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -m unittest discover -s test -p 'test_*.py'

say "Node tests"
node --test test/audit.test.js test/dashboard.test.js test/blackbox-activation.test.js test/blackbox-ui.test.js test/contracts.test.js

say "Blackbox compatibility verification"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -m reelcase.blackbox.verify_compat

say "Validate default and external-project workbench manifests"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -m reelcase.blackbox.workbench validate
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -m reelcase.blackbox.workbench validate workbench.glb-project.template.json

say "Run default portable workbench"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -m reelcase.blackbox.workbench run

say "Build VSIX"
PYTHONDONTWRITEBYTECODE=1 python3 build_vsix.py

if [[ "${SKIP_VSCODE_INTEGRATION:-0}" == "1" ]]; then
  say "SKIP: VS Code integration explicitly disabled (SKIP_VSCODE_INTEGRATION=1)"
  exit 0
fi

require_integration="${REQUIRE_VSCODE_INTEGRATION:-0}"
vs_code_bin="${VS_CODE_BIN:-}"
if [[ -n "$vs_code_bin" ]]; then
  if [[ ! -x "$vs_code_bin" ]]; then
    echo "ERROR: VS_CODE_BIN must name an executable direct VS Code/Electron binary: $vs_code_bin" >&2
    exit 2
  fi
else
  # Prefer the actual Electron executable, not /usr/bin/code or another CLI wrapper.
  for candidate in /usr/share/code/code /usr/lib/code/code /opt/visual-studio-code/code; do
    if [[ -x "$candidate" ]]; then
      vs_code_bin="$candidate"
      break
    fi
  done
fi

is_direct_binary=0
if [[ -n "$vs_code_bin" ]]; then
  file_description="$(file -b "$vs_code_bin" 2>/dev/null || true)"
  case "$file_description" in
    ELF\ *|Mach-O\ *|PE32+\ executable*) is_direct_binary=1 ;;
  esac
fi

have_display=0
if [[ -n "${DISPLAY:-}" ]]; then
  have_display=1
elif command -v xvfb-run >/dev/null 2>&1; then
  have_display=1
elif command -v Xvfb >/dev/null 2>&1; then
  have_display=1
fi

if [[ "$is_direct_binary" != 1 || "$have_display" != 1 ]]; then
  reason=()
  [[ "$is_direct_binary" == 1 ]] || reason+=("direct VS Code/Electron binary not found (set VS_CODE_BIN to override; the 'code' CLI wrapper is not used)")
  [[ "$have_display" == 1 ]] || reason+=("no DISPLAY and neither xvfb-run nor Xvfb is available")
  if [[ "$require_integration" == "1" ]]; then
    printf 'ERROR: required VS Code integration cannot run: %s\n' "${reason[*]}" >&2
    exit 2
  fi
  printf 'SKIP: VS Code integration: %s. Set VS_CODE_BIN and provide DISPLAY or Xvfb, or use REQUIRE_VSCODE_INTEGRATION=1 to make this fatal.\n' "${reason[*]}"
  exit 0
fi

RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/reelcase-test.XXXXXX")"
MOCK_PID=""
XVFB_PID=""
cleanup() {
  if [[ -n "$XVFB_PID" ]] && kill -0 "$XVFB_PID" 2>/dev/null; then
    kill "$XVFB_PID" 2>/dev/null || true
    wait "$XVFB_PID" 2>/dev/null || true
  fi
  if [[ -n "$MOCK_PID" ]] && kill -0 "$MOCK_PID" 2>/dev/null; then
    kill "$MOCK_PID" 2>/dev/null || true
    wait "$MOCK_PID" 2>/dev/null || true
  fi
  if [[ "${KEEP_TEST_ARTIFACTS:-0}" == "1" ]]; then
    printf 'Integration artifacts retained at %s\n' "$RUN_DIR"
  else
    rm -rf "$RUN_DIR"
  fi
}
trap cleanup EXIT INT TERM

# Extract the just-built VSIX into an isolated extension directory. The integration
# test module stays in the source tree; the extension under test is the packaged VSIX.
EXT_COPY="$RUN_DIR/extension-package"
WORKSPACE="$RUN_DIR/workspace"
mkdir -p "$EXT_COPY" "$WORKSPACE/fixtures" "$RUN_DIR/tmp" "$RUN_DIR/home" \
  "$RUN_DIR/user-data" "$RUN_DIR/extensions"
# Resolve the artifact from the single source of truth (package.json). build_vsix.py
# writes <name>-<version>.vsix next to the project root, so never hardcode a version.
vsix_path="$(PYTHONDONTWRITEBYTECODE=1 python3 - "$ROOT" <<'PY'
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
print(root.parent / f"{pkg['name']}-{pkg['version']}.vsix")
PY
)"
python3 - "$vsix_path" "$EXT_COPY" <<'PY'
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
PY
cp "$ROOT/test/fixtures/sample_calc.py" "$WORKSPACE/fixtures/sample_calc.py"

# The isolated project config has exactly one profile and points only to localhost.
mkdir -p "$EXT_COPY/.reelcase" "$RUN_DIR/home/.reelcase"
cat > "$EXT_COPY/.reelcase/config.json" <<'JSON'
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
JSON
cp "$EXT_COPY/.reelcase/config.json" "$RUN_DIR/home/.reelcase/config.json"

say "Start local-only mock AI"
PYTHONDONTWRITEBYTECODE=1 python3 "$ROOT/test/mock_ai_server.py" \
  >"$RUN_DIR/mock-ai.log" 2>&1 &
MOCK_PID=$!
for _ in $(seq 1 50); do
  if grep -q 'Mock AI server on http://127.0.0.1:8765/v1' "$RUN_DIR/mock-ai.log"; then
    break
  fi
  if ! kill -0 "$MOCK_PID" 2>/dev/null; then
    cat "$RUN_DIR/mock-ai.log" >&2
    echo "ERROR: local mock AI did not start (port 8765 may already be occupied)." >&2
    exit 1
  fi
  sleep 0.1
done
if ! grep -q 'Mock AI server on http://127.0.0.1:8765/v1' "$RUN_DIR/mock-ai.log"; then
  cat "$RUN_DIR/mock-ai.log" >&2
  echo "ERROR: timed out waiting for local mock AI startup." >&2
  exit 1
fi

export HOME="$RUN_DIR/home"
export XDG_CONFIG_HOME="$RUN_DIR/home/.config"
export TMPDIR="$RUN_DIR/tmp"
export PYTHONDONTWRITEBYTECODE=1
result_file="$TMPDIR/tf-ext-test-result.json"
rm -f "$result_file"

say "Real VS Code integration via direct Electron binary: $vs_code_bin"
vscode_args=(
  --no-sandbox
  --disable-gpu
  --disable-updates
  --disable-workspace-trust
  --skip-welcome
  --skip-release-notes
  "--user-data-dir=$RUN_DIR/user-data"
  "--extensions-dir=$RUN_DIR/extensions"
  "--extensionDevelopmentPath=$EXT_COPY"
  "--extensionTestsPath=$ROOT/test/extension.test.js"
  "$WORKSPACE"
)
set +e
if [[ -n "${DISPLAY:-}" ]]; then
  timeout 300s "$vs_code_bin" "${vscode_args[@]}" >"$RUN_DIR/vscode.log" 2>&1
  vscode_status=$?
elif command -v xvfb-run >/dev/null 2>&1; then
  xvfb-run -a -s '-screen 0 1280x800x24' timeout 300s \
    "$vs_code_bin" "${vscode_args[@]}" >"$RUN_DIR/vscode.log" 2>&1
  vscode_status=$?
else
  display_number=$((90 + $$ % 900))
  while [[ -S "/tmp/.X11-unix/X$display_number" ]]; do
    display_number=$((display_number + 1))
  done
  Xvfb ":$display_number" -screen 0 1280x800x24 -nolisten tcp \
    >"$RUN_DIR/xvfb.log" 2>&1 &
  XVFB_PID=$!
  for _ in $(seq 1 50); do
    [[ -S "/tmp/.X11-unix/X$display_number" ]] && break
    if ! kill -0 "$XVFB_PID" 2>/dev/null; then
      cat "$RUN_DIR/xvfb.log" >&2
      echo "ERROR: Xvfb failed to start." >&2
      exit 1
    fi
    sleep 0.1
  done
  if [[ ! -S "/tmp/.X11-unix/X$display_number" ]]; then
    cat "$RUN_DIR/xvfb.log" >&2
    echo "ERROR: timed out waiting for Xvfb." >&2
    exit 1
  fi
  DISPLAY=":$display_number" timeout 300s "$vs_code_bin" "${vscode_args[@]}" \
    >"$RUN_DIR/vscode.log" 2>&1
  vscode_status=$?
fi
set -e

# VS Code's test host has not consistently propagated extensionTestsPath failures;
# the JSON is therefore an independent, mandatory assertion regardless of exit code.
python3 - "$result_file" <<'PY'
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
print(f"Integration JSON: {passed}/{total} checks passed")
PY
json_status=$?
if [[ "$json_status" != 0 || "$vscode_status" != 0 ]]; then
  echo "ERROR: VS Code integration failed (process exit $vscode_status; JSON check exit $json_status)." >&2
  cat "$RUN_DIR/vscode.log" >&2
  exit 1
fi

say "All available checks passed"
