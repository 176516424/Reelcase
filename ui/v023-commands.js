/**
 * v0.22 / v0.23 新增黑盒质量命令（变异自检、Git Diff 缺口、边界变体生成、Flaky 检测）。
 */
const path = require('path');

function registerV023Commands({
  vscode,
  context,
  bbCall,
  guardNotRunning,
  requireRoot,
  getRoot,
  getManifestPath,
  getEntries,
  output,
  refreshAll,
  errorText,
  mutantOverlay,
  fileBadges,
  executeByNames,
  registerCommand,
}) {
  const reg = registerCommand || ((name, fn) => vscode.commands.registerCommand(name, fn));
  const resolveEntryFromNode = async (node, placeHolder) => {
    const entries = getEntries();
    if (node && node._entry) return node._entry;
    if (node && typeof node.name === 'string') {
      const hit = entries.find((e) => e.name === node.name);
      if (hit) return hit;
    }
    if (node && typeof node.label === 'string') {
      const hit = entries.find((e) => e.name === node.label);
      if (hit) return hit;
    }
    if (!entries.length) {
      vscode.window.showInformationMessage('当前清单暂无可用 Case。');
      return null;
    }
    const pick = await vscode.window.showQuickPick(
      entries.map((e) => ({ label: e.name, description: e.symbol || e.path || '', entry: e })),
      { placeHolder },
    );
    return pick ? pick.entry : null;
  };

  context.subscriptions.push(
    reg('blackbox.mutateCheck', async (node) => {
      if (!guardNotRunning('变异自检')) return;
      if (!requireRoot()) return;
      try {
        const entry = node ? await resolveEntryFromNode(node, '选择要做变异自检的 Case') : null;
        const req = { manifest: getManifestPath(), root: getRoot() };
        if (entry) req.caseName = entry.name;
        const res = await bbCall('blackbox_mutate', req);
        if (mutantOverlay && typeof mutantOverlay.updateFromMutateResult === 'function') {
          mutantOverlay.updateFromMutateResult(res);
        }
        if (fileBadges && typeof fileBadges.setMutants === 'function') {
          fileBadges.setMutants(res);
        }
        const s = res.summary || { total: 0, killed: 0, survived: 0, score: 0 };
        const pct = Math.round((s.score || 0) * 100);
        output.appendLine(`[Mutate] 变异自检完成：击杀 ${s.killed}/${s.total} (${pct}%)，存活 ${s.survived}`);
        for (const t of res.targets || []) {
          for (const sv of t.survivors || []) {
            output.appendLine(`  [SURVIVED] ${t.symbol}:${sv.line} (${sv.kind}) ${sv.original} -> ${sv.mutated}`);
          }
        }
        output.show(true);
        if (s.total === 0) {
          vscode.window.showInformationMessage('未找到可变异的 ast_function Case。');
        } else if (s.survived === 0) {
          vscode.window.showInformationMessage(`变异自检全杀：${s.killed}/${s.total} (100%)，断言判别力良好。`);
        } else {
          vscode.window.showWarningMessage(
            `变异自检：击杀 ${s.killed}/${s.total} (${pct}%)，仍有 ${s.survived} 个存活变异体（详见输出面板）。`,
          );
        }
      } catch (err) {
        vscode.window.showErrorMessage(`变异自检失败：${errorText(err)}`);
      }
    }),

    reg('blackbox.diffTargets', async () => {
      if (!guardNotRunning('检查 Git 变更覆盖')) return;
      if (!requireRoot()) return;
      try {
        const res = await bbCall('blackbox_diff_targets', {
          manifest: getManifestPath(),
          root: getRoot(),
          base: 'HEAD',
        });
        const targets = res.targets || [];
        const s = res.summary || { total: 0, covered: 0, uncovered: 0 };
        output.appendLine(`[DiffTargets] Git 变更函数共 ${s.total} 个（已覆盖 ${s.covered}，未覆盖 ${s.uncovered}）`);
        if (!targets.length) {
          vscode.window.showInformationMessage('当前 Git 变更未涉及公开 Python 函数。');
          return;
        }
        const pick = await vscode.window.showQuickPick(
          targets.map((t) => ({
            label: `${t.status === 'uncovered' ? '$(warning)' : '$(check)'} ${t.class_name ? `${t.class_name}.` : ''}${t.symbol}`,
            description: `${t.path}:${t.start_line} (${t.status})`,
            target: t,
          })),
          { placeHolder: `Git 变更函数：${s.uncovered} 个未覆盖 / ${s.total} 个总计（选择以跳转源码）` },
        );
        if (pick && pick.target) {
          const full = path.join(getRoot(), pick.target.path);
          const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(full));
          const editor = await vscode.window.showTextDocument(doc);
          const pos = new vscode.Position(Math.max(0, (pick.target.start_line || 1) - 1), 0);
          editor.selection = new vscode.Selection(pos, pos);
          editor.revealRange(new vscode.Range(pos, pos));
        }
      } catch (err) {
        vscode.window.showErrorMessage(`Git 变更覆盖检查失败：${errorText(err)}`);
      }
    }),

    reg('blackbox.boundaryVariants', async (node) => {
      if (!guardNotRunning('生成边界变体')) return;
      if (!requireRoot()) return;
      try {
        const entry = await resolveEntryFromNode(node, '选择基准 Case 以推导边界变体');
        if (!entry) return;
        const preview = await bbCall('blackbox_boundary_variants', {
          manifest: getManifestPath(),
          root: getRoot(),
          caseName: entry.name,
          apply: false,
        });
        const variants = preview.variants || [];
        if (!variants.length) {
          vscode.window.showInformationMessage(`「${entry.name}」未推导出新的有效边界变体（可能缺少参数类型注解或已覆盖）。`);
          return;
        }
        output.appendLine(`[Boundary] 为「${entry.name}」推导出 ${variants.length} 个边界变体：`);
        for (const v of variants) {
          output.appendLine(`  ${v.name}: inputs=${JSON.stringify(v.inputs)} expect=${JSON.stringify(v.expect)}`);
        }
        output.show(true);
        const choice = await vscode.window.showInformationMessage(
          `为「${entry.name}」推导出 ${variants.length} 个有效边界 extends 变体，是否写入清单？`,
          '写入清单',
          '取消',
        );
        if (choice === '写入清单') {
          await bbCall('blackbox_boundary_variants', {
            manifest: getManifestPath(),
            root: getRoot(),
            caseName: entry.name,
            apply: true,
          });
          await refreshAll();
          vscode.window.showInformationMessage(`已写入 ${variants.length} 个边界变体到清单。`);
        }
      } catch (err) {
        vscode.window.showErrorMessage(`生成边界变体失败：${errorText(err)}`);
      }
    }),


    reg('blackbox.aiCreateCase', async (uriArg, symbolArg) => {
      if (!guardNotRunning('AI 创建 Case')) return;
      if (!requireRoot()) return;
      try {
        const editor = vscode.window.activeTextEditor;
        let filePath = uriArg && uriArg.fsPath ? uriArg.fsPath : (editor && editor.document ? editor.document.uri.fsPath : '');
        let symbol = typeof symbolArg === 'string' ? symbolArg : '';
        if (!filePath) {
          vscode.window.showWarningMessage('请先打开目标 Python 文件后再执行 AI 创建 Case。');
          return;
        }
        if (!symbol && editor && editor.document) {
          const text = editor.document.getText();
          const lineIdx = editor.selection ? editor.selection.active.line : 0;
          const lines = text.split(/\r?\n/);
          for (let i = lineIdx; i >= 0; i -= 1) {
            const m = lines[i].match(/^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(/);
            if (m) { symbol = m[1]; break; }
          }
        }
        if (!symbol) {
          symbol = await vscode.window.showInputBox({
            prompt: '输入要创建 Case 的函数或类方法名',
            placeHolder: '例如 checkout',
          }) || '';
        }
        if (!symbol.trim()) return;
        const instruction = await vscode.window.showInputBox({
          prompt: `为「${symbol}」描述业务场景（留空则由 AI 生成真实 Happy-Path）`,
          placeHolder: '例如：库存不足时抛出 OutOfStockError',
        });
        if (instruction === undefined) return;
        const res = await bbCall('blackbox_ai_create_case', {
          manifest: getManifestPath(),
          root: getRoot(),
          path: filePath,
          symbol: symbol.trim(),
          instruction: instruction.trim(),
        });
        if (res && res.created) {
          output.appendLine(`[AI Create] 已创建并通过回放验证：${res.name}（耗时 ${res.rounds} 轮）`);
          await refreshAll();
          vscode.window.showInformationMessage(`AI 已创建 Case「${res.name}」并验证通过。`);
        } else {
          output.appendLine(`[AI Create] 未通过回放验证：${(res && res.error) || '未知错误'}`);
          output.show(true);
          vscode.window.showWarningMessage(`AI 创建未通过验证（清单未改动）：${(res && res.error) || '未知错误'}`);
        }
      } catch (err) {
        vscode.window.showErrorMessage(`AI 创建 Case 失败：${errorText(err)}`);
      }
    }),

    reg('blackbox.refineCase', async (node) => {
      if (!guardNotRunning('AI 精修 Case')) return;
      if (!requireRoot()) return;
      try {
        const entry = await resolveEntryFromNode(node, '选择要 AI 精修的 Case');
        if (!entry) return;
        const instruction = await vscode.window.showInputBox({
          prompt: `为「${entry.name}」补充精修要求（留空则自动针对存活变异体补强断言/变体）`,
          placeHolder: '例如：收紧返回值断言或补充负值分支',
        });
        if (instruction === undefined) return;
        const res = await bbCall('blackbox_refine_case', {
          manifest: getManifestPath(),
          root: getRoot(),
          caseName: entry.name,
          instruction: instruction.trim(),
        });
        if (res && res.refined) {
          const b = res.mutation_before || {};
          const a = res.mutation_after || {};
          output.appendLine(
            `[AI Refine] 已精修「${res.name}」(${res.mode})：变异击杀 ${b.killed ?? '?'}/${b.total ?? '?'} -> ${a.killed ?? '?'}/${a.total ?? '?'}`,
          );
          await refreshAll();
          vscode.window.showInformationMessage(
            `AI 精修完成（${res.mode}）：「${res.name}」，变异击杀 ${b.killed ?? '?'}/${b.total ?? '?'} → ${a.killed ?? '?'}/${a.total ?? '?'}。`,
          );
        } else {
          vscode.window.showInformationMessage(`AI 精修未改动清单：${(res && res.reason) || '无需精修'}`);
        }
      } catch (err) {
        vscode.window.showErrorMessage(`AI 精修失败：${errorText(err)}`);
      }
    }),

    reg('blackbox.runChanged', async () => {
      if (!guardNotRunning('增量回放')) return;
      if (!requireRoot()) return;
      try {
        const res = await bbCall('blackbox_affected_entries', {
          manifest: getManifestPath(),
          root: getRoot(),
          base: 'HEAD',
        });
        const affected = Array.isArray(res.affected_names) ? res.affected_names : [];
        const uncovered = Array.isArray(res.uncovered_targets) ? res.uncovered_targets : [];
        output.appendLine(
          `[Git Diff 增量回放] 变更文件=${(res.changed_files || []).length} 受影响 Case=${affected.length} 未覆盖函数=${uncovered.length}`,
        );
        if (!affected.length) {
          const msg = uncovered.length
            ? `当前变更未命中已有 Case，但发现 ${uncovered.length} 个未覆盖的变更函数。`
            : '当前工作区相对 HEAD 无受影响的已有 Case。';
          void vscode.window.showInformationMessage(msg);
          return;
        }
        if (typeof executeByNames === 'function') {
          await executeByNames(affected);
        }
      } catch (err) {
        void vscode.window.showErrorMessage(`增量回放失败：${errorText(err)}`);
      }
    }),

    reg('blackbox.showFlaky', async () => {
      if (!guardNotRunning('Flaky 检测')) return;
      if (!requireRoot()) return;
      try {
        const res = await bbCall('blackbox_flaky', { root: getRoot(), window: 10 });
        const flaky = res.flaky || [];
        if (fileBadges && typeof fileBadges.setFlaky === 'function') {
          const entries = getEntries();
          const flakyPaths = flaky.map((f) => {
            const hit = entries.find((e) => e.name === f.name);
            return hit && hit.path ? (path.isAbsolute(hit.path) ? hit.path : path.join(getRoot(), hit.path)) : null;
          }).filter(Boolean);
          fileBadges.setFlaky(flakyPaths);
        }
        if (!flaky.length) {
          vscode.window.showInformationMessage('最近 10 次本地回放未检出 Flaky Case。');
          return;
        }
        output.appendLine(`[Flaky] 检出 ${flaky.length} 个不稳定 Case：`);
        for (const item of flaky) {
          const rate = Math.round((item.flaky_rate || 0) * 100);
          output.appendLine(`  [FLAKY] ${item.name}: ${item.passed_runs}过/${item.failed_runs}挂 (失败率 ${rate}%)`);
        }
        output.show(true);
        vscode.window.showWarningMessage(`检出 ${flaky.length} 个 Flaky Case（详见输出面板）。`);
      } catch (err) {
        vscode.window.showErrorMessage(`Flaky 检测失败：${errorText(err)}`);
      }
    }),
  );
}

module.exports = {
  registerV023Commands,
};
