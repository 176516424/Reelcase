/**
 * Blackbox Workbench 兼容入口（零 npm 依赖）。
 *
 * 具体实现按职责拆分至 ui/ 子模块（config / run-contract / editor-ux / activate），
 * 本文件保持原有导出契约不变。
 */
const {
  DEFAULT_CONFIG,
  loadConfig,
  isValidBasename,
  isValidPythonCommand,
  configureRedaction,
  redactOutput,
} = require('./ui/config');
const {
  parseRunOutput,
  resolveRunDir,
  listRunDirs,
} = require('./ui/run-contract');
const {
  findSymbolLine,
  entryStateKey,
  listDefs,
  isTestLikeFile,
  uncoveredDefs,
  buildCodeLenses,
  buildReportBanner,
  injectReportBanner,
} = require('./ui/editor-ux');
const {
  findRoot,
  activateBlackbox,
} = require('./ui/activate');
const {
  buildDebugConfig,
  resolvePythonDebugType,
} = require('./ui/debug');

module.exports = {
  DEFAULT_CONFIG,
  loadConfig,
  isValidBasename,
  isValidPythonCommand,
  configureRedaction,
  redactOutput,
  parseRunOutput,
  resolveRunDir,
  listRunDirs,
  findRoot,
  findSymbolLine,
  entryStateKey,
  listDefs,
  isTestLikeFile,
  uncoveredDefs,
  buildCodeLenses,
  buildReportBanner,
  injectReportBanner,
  activateBlackbox,
  buildDebugConfig,
  resolvePythonDebugType,
};
