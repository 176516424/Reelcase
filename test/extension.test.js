/**
 * Reelcase 扩展集成测试 —— 在真实 VS Code 进程中通过 --extensionTestsPath 运行。
 * 不依赖 @vscode/test-electron / mocha，纯 Node assert。
 */
const assert = require('assert');
const vscode = require('vscode');
const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const RESULT_FILE = path.join(os.tmpdir(), 'tf-ext-test-result.json');

function dump(obj) {
  try {
    fs.writeFileSync(RESULT_FILE, JSON.stringify(obj, null, 2));
    return true;
  } catch (e) {
    console.error('dump failed', e);
    return false;
  }
}

const results = [];
function check(name, fn) {
  return Promise.resolve().then(fn).then(() => {
    results.push({ name, ok: true });
    console.log(`  ✅ ${name}`);
  }).catch((e) => {
    results.push({ name, ok: false, error: e.message });
    console.error(`  ❌ ${name}: ${e.message}`);
  });
}

// 无人值守宿主里通知/QuickPick 不会有人点击：扩展在 runAll 结尾用
// await showInformationMessage(...) 等待用户动作，不自动取消会把测试永久挂住。
// vscode API 对象在扩展与测试模块间共享，这里只短路通知类方法。
for (const key of ['showInformationMessage', 'showWarningMessage',
                   'showErrorMessage', 'showQuickPick']) {
  try {
    Object.defineProperty(vscode.window, key, {
      value: () => Promise.resolve(undefined), configurable: true, writable: true,
    });
  } catch (e) {
    console.error(`无法短路 ${key}: ${e.message}`);
  }
}

async function run() {
  console.log('=== Reelcase VS Code 扩展集成测试 ===');
  const ext = vscode.extensions.getExtension('reelcase.reelcase');
  assert(ext, '扩展 reelcase.reelcase 未找到');

  await check('扩展可激活且返回 API', async () => {
    const api = await ext.activate();
    assert(api && typeof api.callBridge === 'function', 'activate 未返回 callBridge API');
  });

  const api = await ext.activate();

  await check('全部命令已注册', async () => {
    const cmds = await vscode.commands.getCommands(true);
    for (const c of ['reelcase.generateTests', 'reelcase.analyze',
      'reelcase.demo', 'reelcase.configureAI', 'reelcase.showOutput',
      'reelcase.generateCaseForSelection',
      'blackbox.validateManifest', 'blackbox.runAll', 'blackbox.runEntry',
      'blackbox.runEntryByIndex', 'blackbox.registerRef', 'blackbox.openReport',
      'blackbox.refresh', 'blackbox.generateWorkbench', 'blackbox.openSource',
      'blackbox.generateCaseForSymbol']) {
      assert(cmds.includes(c), `命令未注册：${c}`);
    }
  });

  await check('Blackbox Workbench API 已暴露', async () => {
    assert(api.blackbox, 'activate 未返回 blackbox API');
    assert(typeof api.blackbox.entryCount === 'function', '缺少 entryCount');
  });

  await check('bridge ping 返回 Python 版本', async () => {
    const d = await api.callBridge({ cmd: 'ping' });
    assert(/^3\./.test(d.python), `python 版本异常：${d.python}`);
    // 单一来源：VSIX 身份以已安装包内的 package.json 为准，不锁死字面量，
    // 也不依赖 core 路 __version__ 的同步时机。
    const packagedVersion = JSON.parse(
      fs.readFileSync(path.join(ext.extensionPath, 'package.json'), 'utf8')).version;
    assert.strictEqual(d.version, packagedVersion,
      `ping 版本与已安装包不符：${d.version} != ${packagedVersion}`);
  });

  await check('config_get 返回预设列表', async () => {
    const d = await api.callBridge({ cmd: 'config_get' });
    assert(d.presets && d.presets.deepseek, '缺少 deepseek 预设');
    assert(d.presets.webbridge, '缺少 webbridge 预设');
    assert(Array.isArray(Object.keys(d.profiles)), 'profiles 非对象');
  });

  await check('analyze 静态分析 Python 源码', async () => {
    const ws = vscode.workspace.workspaceFolders[0];
    const uri = vscode.Uri.joinPath(ws.uri, 'fixtures', 'sample_calc.py');
    const d = await api.callBridge({ cmd: 'analyze', path: uri.fsPath });
    assert.strictEqual(d.lines > 0, true, '行数应为正');
    const names = (d.functions || []).map((f) => f.name);
    assert(names.includes('add') && names.includes('divide'), `函数提取失败：${names}`);
  });

  await check('demo 全流程通过（analyze→plan→generate→validate→pytest）', async () => {
    const d = await api.callBridge({ cmd: 'demo' });
    assert.strictEqual(d.returncode, 0, `demo 返回码 ${d.returncode}`);
    assert(d.log.includes('全链路打通'), 'demo 日志缺少成功标记');
  });

  await check('generate 闭环生成测试文件并 pytest 通过', async () => {
    const ws = vscode.workspace.workspaceFolders[0];
    const src = vscode.Uri.joinPath(ws.uri, 'fixtures', 'sample_calc.py');
    const out = vscode.Uri.joinPath(ws.uri, 'fixtures', 'sample_calc_reelcase_test.py').fsPath;
    const d = await api.callBridge({ cmd: 'generate', path: src.fsPath, output: out, rounds: 1 });
    assert(d && typeof d === 'object', 'generate 未返回对象');
    assert.strictEqual(d.ok, true, `generate 未通过：${d.error || ''}`);
    assert(d.passed >= 4, `通过数不足：${d.passed}`);
    assert(Array.isArray(d.source_bugs), 'source_bugs 非数组');
  });

  await check('blackbox_list 返回迁移后的场景清单', async () => {
    const extRoot = ext.extensionPath;
    const d = await api.callBridge({ cmd: 'blackbox_list', root: extRoot });
    assert(d.scenarios.includes('ex_ast_function'), '缺少 ex_ast_function 场景');
    assert(d.scenarios.includes('glb_upgrade_refs'), '缺少跨项目场景');
  });

  await check('blackbox_run_workbench 保持 stdout 契约', async () => {
    const extRoot = ext.extensionPath;
    const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tf-workbench-contract-'));
    const manifest = path.join(tempDir, 'workbench.json');
    try {
      // 使用内存构造的临时清单，不读取/运行扩展根目录的用户 workbench.json。
      // 这个包内场景唯一引用 examples/sample_target.py。
      fs.writeFileSync(manifest, JSON.stringify({
        schema_version: 'workbench-v1',
        name: 'stdout-contract-test',
        refs: [],
        entries: [{ name: 'bundled_ast_example', scenario: 'examples/ex_ast_function.json' }],
        options: { timeout: 30 },
      }, null, 2));
      const d = await api.callBridge({
        cmd: 'blackbox_run_workbench',
        root: extRoot,
        manifest,
      });
      assert.strictEqual(d.code, 0, `workbench 退出码 ${d.code}: ${d.stderr || ''}`);
      assert.strictEqual(typeof d.stdout, 'string', 'stdout 非字符串');
      assert(/^\[PASS\]\s+bundled_ast_example\b/m.test(d.stdout), 'stdout 缺少预期 [PASS] 行');
      assert(/汇总:\s*1\/1\s*通过/.test(d.stdout), `stdout 汇总不完整：${d.stdout}`);
    } finally {
      fs.rmSync(tempDir, { recursive: true, force: true });
    }
  });

  await check('blackbox_refs_status 为树视图提供只读状态', async () => {
    const path = require('path');
    const extRoot = ext.extensionPath;
    const d = await api.callBridge({
      cmd: 'blackbox_refs_status',
      root: extRoot,
      manifest: path.join(extRoot, 'workbench.json'),
    });
    assert.strictEqual(d.code, 0, `refs-status 退出码 ${d.code}`);
    const status = JSON.parse(d.stdout.trim().split('\n')[0]);
    assert.strictEqual(status.schema_version, 'refs-status-v1');
    assert(status.entries.length > 0, '入口为空');
  });

  await check('configureAI 面板可打开', async () => {
    await vscode.commands.executeCommand('reelcase.configureAI');
    // 面板打开后不应抛异常；稍后关闭
    await vscode.commands.executeCommand('workbench.action.closeActiveEditor');
  });

  // --------------------------------------------------------------------------
  // 新增 case 的隔离工作区准备：写入并打开 workbench.json，然后显式 refresh。
  // VS Code 给每个扩展独立的 vscode API 对象，测试侧无法通过包装另一个扩展的
  // createTreeView/setContext 来读取其内部状态；因此下面用扩展对外暴露的
  // bridge/API 与输出日志验证 TreeView 的数据源确实按清单加载了非空 children。
  // --------------------------------------------------------------------------
  const wsRoot = vscode.workspace.workspaceFolders[0].uri.fsPath;
  const manifestPath = path.join(wsRoot, 'workbench.json');
  const calcPath = path.join(wsRoot, 'fixtures', 'sample_calc.py');
  fs.copyFileSync(path.join(__dirname, 'fixtures', 'workbench.json'), manifestPath);
  fs.writeFileSync(path.join(wsRoot, 'refs.json'), JSON.stringify({
    schema_version: 'refs-v1',
    refs: [{
      id: 'e2e-sample-calc',
      path: calcPath,
      sha256: crypto.createHash('sha256').update(fs.readFileSync(calcPath)).digest('hex'),
    }],
  }, null, 2));
  const manifestDoc = await vscode.workspace.openTextDocument(vscode.Uri.file(manifestPath));
  await vscode.window.showTextDocument(manifestDoc, { preview: true });
  await vscode.commands.executeCommand('blackbox.refresh');
  const statusResult = await api.callBridge({
    cmd: 'blackbox_refs_status', root: wsRoot, manifest: manifestPath,
  });
  assert.strictEqual(statusResult.code, 0, `refs-status 退出码 ${statusResult.code}`);
  const treeStatus = JSON.parse(statusResult.stdout.trim().split(/\r?\n/)[0]);

  await check('24 个命令全部注册（package.json 单一来源）', async () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(ext.extensionPath, 'package.json'), 'utf8'));
    const contributed = pkg.contributes.commands.map((c) => c.command);
    assert(contributed.length >= 24, `清单命令数不足：${contributed.length}`);
    const registered = new Set(await vscode.commands.getCommands(true));
    const missing = contributed.filter((c) => !registered.has(c));
    assert.strictEqual(missing.length, 0, `命令未注册：${missing.join(', ')}`);
  });

  await check('blackbox.hasManifest 在打开 workbench.json 的工作区中生效', async () => {
    const editor = vscode.window.activeTextEditor;
    assert(editor, '没有活动编辑器');
    assert(/workbench\.json$/i.test(editor.document.uri.fsPath), '活动编辑器不是 workbench.json');
    assert(fs.existsSync(manifestPath), '工作区没有 workbench.json');
    assert.strictEqual(treeStatus.manifest_ok, true, '工作区清单未被识别为有效 manifest');
    const lines = api.blackbox.outputLines().join('\n');
    assert(/Workbench loaded: \d+ entries, \d+ refs from /.test(lines),
      `打开 workbench.json 后工作台未按清单加载：${lines.slice(-400)}`);
  });

  await check('TreeView blackboxEntries 数据源提供非空 children', async () => {
    assert(Array.isArray(treeStatus.entries) && treeStatus.entries.length > 0,
      'blackboxEntries children 为空');
    const labels = treeStatus.entries.map((e) => e.name);
    assert(labels.some((label) => String(label).includes('e2e_')),
      `children 不含预期条目：${labels}`);
    assert(api.blackbox.entryCount() > 0, '测试树（同一份 entries 数据）为空');
  });

  await check('TreeView blackboxRefs 数据源提供非空 children', async () => {
    assert(Array.isArray(treeStatus.refs) && treeStatus.refs.length > 0,
      'blackboxRefs children 为空');
    assert(treeStatus.refs.every((r) => r.status === 'ok'),
      `引用未处于同步状态：${JSON.stringify(treeStatus.refs)}`);
  });

  // 这两个命令内部会 await showInformationMessage(...)；无人值守宿主不会有人
  // 点击通知，所以周期性清理通知，让这些 Thenable 正常 resolve。
  const notificationCleaner = setInterval(() => {
    try {
      Promise.resolve(vscode.commands.executeCommand('notifications.clearAll'))
        .then(undefined, () => {});
    } catch (_) { /* 宿主不支持该命令时忽略 */ }
  }, 200);

  await check('blackbox.runAll 可通过 executeCommand 直接调用且不抛异常', async () => {
    await vscode.commands.executeCommand('blackbox.runAll');
    const lines = api.blackbox.outputLines().join('\n');
    assert(/\[PASS\]|汇总:/.test(lines), `回放输出缺少结果汇总：${lines.slice(-400)}`);
    assert(api.blackbox.lastRunStatus.size > 0, 'runAll 未产生任何条目回放状态');
  });

  await check('blackbox.showSnapshotDiff 无基线时复用原生 vscode.diff', async () => {
    // runAll 首跑会按 expect.snapshot 建立金母版；本 check 要验证“无基线”路径。
    fs.rmSync(path.join(wsRoot, 'snapshots', 'e2e_snapshot_case.snapshot.json'), { force: true });
    const diffs = api.blackbox.snapshotDiffsRef();
    const before = diffs.size;
    await vscode.commands.executeCommand('blackbox.showSnapshotDiff', { name: 'e2e_snapshot_case' });
    assert(diffs.size >= before + 2, `虚拟 diff 文档未生成（${before} -> ${diffs.size}）`);
    const keys = [...diffs.keys()].join(' ');
    assert(keys.includes('/baseline/') && keys.includes('/actual/'),
      `未生成 vscode.diff 左右两侧文档：${keys}`);
    assert([...diffs.values()].some((text) => String(text).includes('基线缺失')),
      '未标记“基线缺失，首跑尚未建立”');
  });
  clearInterval(notificationCleaner);

  const failed = results.filter((r) => !r.ok);
  const summary = {
    total: results.length,
    passed: results.length - failed.length,
    failed: failed.length,
    results,
    finishedAt: new Date().toISOString(),
  };
  console.log(`\n=== 结果：${summary.passed}/${summary.total} 通过 ===`);
  if (failed.length) {
    failed.forEach((f) => console.error(`  FAIL ${f.name}: ${f.error}`));
  }
  const saved = dump(summary);
  if (failed.length || !saved) process.exitCode = 1;
  return summary;
}

// VS Code 的测试宿主在部分版本/启动方式下可能不传播 extensionTestsPath
// 模块的异步失败，因此同时写结果 JSON、设置 process.exitCode，并在意外异常时
// 也尽最大努力保存可供外部脚本检查的失败记录。
async function runWithFailureCapture() {
  try {
    return await run();
  } catch (e) {
    const result = {
      total: results.length + 1,
      passed: results.filter((r) => r.ok).length,
      failed: results.filter((r) => !r.ok).length + 1,
      results: [...results, { name: 'integration test harness', ok: false, error: e.message }],
      finishedAt: new Date().toISOString(),
    };
    console.error(`❌ integration test harness: ${e.stack || e.message}`);
    dump(result);
    process.exitCode = 1;
    return result;
  }
}

module.exports = { run: runWithFailureCapture };
