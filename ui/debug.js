/**
 * 单点调试配置构造与 Python 调试器探测（v0.22.0 / Debug 支持）。
 *
 * 零第三方依赖：直接复用 VS Code 已安装的 ms-python.debugpy 或 ms-python.python 扩展，
 * 启动 `python -m reelcase.blackbox.workbench debug <manifest> --case <name>`。
 */
const path = require('path');

function resolvePythonDebugType(vscodeApi) {
  const exts = vscodeApi && vscodeApi.extensions;
  if (!exts || typeof exts.getExtension !== 'function') {
    return { type: 'debugpy', installed: true };
  }
  if (exts.getExtension('ms-python.debugpy')) {
    return { type: 'debugpy', installed: true };
  }
  if (exts.getExtension('ms-python.python')) {
    return { type: 'python', installed: true };
  }
  return { type: 'debugpy', installed: false };
}

function buildDebugConfig({
  entryName,
  manifestPath,
  root,
  extRoot,
  pythonCommand,
  debugType = 'debugpy',
  stopOnCall = false,
  allowShaMismatch = false,
  existingPythonPath,
}) {
  const args = [
    'debug',
    manifestPath,
    '--case',
    String(entryName),
    '--root',
    root,
  ];
  if (allowShaMismatch) args.push('--allow-sha256-mismatch');
  if (stopOnCall) args.push('--stop-on-call');

  const resolvedExtRoot = extRoot || path.resolve(__dirname, '..');
  const existingPyPath = typeof existingPythonPath === 'string'
    ? existingPythonPath
    : (process.env.PYTHONPATH || '');
  const pythonPathEnv = existingPyPath
    ? `${resolvedExtRoot}${path.delimiter}${existingPyPath}`
    : resolvedExtRoot;
  return {
    name: `Reelcase Debug: ${entryName}`,
    type: debugType || 'debugpy',
    request: 'launch',
    module: 'reelcase.blackbox.workbench',
    args,
    cwd: root,
    console: 'integratedTerminal',
    justMyCode: false,
    subProcess: true,
    python: pythonCommand,
    env: {
      PYTHONPATH: pythonPathEnv,
      PYTHONUTF8: '1',
      PYTHONDONTWRITEBYTECODE: '1',
    },
  };
}

module.exports = {
  resolvePythonDebugType,
  buildDebugConfig,
};
