/**
 * Problems 诊断面板、灯泡 QuickFix 与快照虚拟文档提供器（从 activate.js 抽离）。
 */

function setupDiagnosticsAndSnapshot({
  vscode,
  context,
  normalizePath,
  hasValidManifest,
}) {
  const diagCollection = vscode.languages.createDiagnosticCollection('Reelcase');
  context.subscriptions.push(diagCollection);

  const clearDiagnostics = () => {
    diagCollection.clear();
  };

  const groupDiagnosticsByPath = (runEntryInfo) => {
    const byPath = new Map();
    for (const info of runEntryInfo || []) {
      if (!info.path || info.status === 'pass') continue;
      const line = info.line || 1;
      const diag = new vscode.Diagnostic(
        new vscode.Range(line - 1, 0, line - 1, 200),
        `Case「${info.name}」回放失败：${info.detail || info.status}`,
        vscode.DiagnosticSeverity.Error,
      );
      diag.source = 'Reelcase';
      diag.code = info.name;
      const key = normalizePath(info.path);
      let bucket = byPath.get(key);
      if (!bucket) {
        bucket = { uri: vscode.Uri.file(info.path), diags: [] };
        byPath.set(key, bucket);
      }
      bucket.diags.push(diag);
    }
    return byPath;
  };

  const setDiagnosticsFromRun = (runEntryInfo) => {
    clearDiagnostics();
    const byPath = groupDiagnosticsByPath(runEntryInfo);
    for (const { uri, diags } of byPath.values()) diagCollection.set(uri, diags);
  };

  context.subscriptions.push(
    vscode.languages.registerCodeActionsProvider(
      { language: 'python' },
      {
        provideCodeActions(document, range, codeActionContext) {
          if (!hasValidManifest()) return [];
          const actions = [];
          for (const diag of codeActionContext.diagnostics || []) {
            if (diag.source !== 'Reelcase' || !diag.code) continue;
            const name = String(diag.code);
            const mk = (title, command, arg) => {
              const action = new vscode.CodeAction(title, vscode.CodeActionKind.QuickFix);
              action.command = { command, title, arguments: [arg] };
              return action;
            };
            actions.push(mk(`Reelcase: 采纳实际输出 (Re-bless)「${name}」`, 'blackbox.blessCase', { name }));
            actions.push(mk(`Reelcase: AI 修桩「${name}」`, 'blackbox.healStub', { name }));
            actions.push(mk(`Reelcase: AI 编辑 Case「${name}」`, 'blackbox.editCase', { name }));
            actions.push(mk('Reelcase: AI 分诊全部失败项', 'blackbox.triageFailures', undefined));
            actions.push(mk(`Reelcase: 单点调试此失败 Case「${name}」`, 'blackbox.debugEntry', { name }));
          }
          return actions;
        },
      },
      { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] },
    ),
  );

  const snapshotDiffs = new Map();
  const snapshotProvider = vscode.workspace.registerTextDocumentContentProvider(
    'reelcase-snapshot',
    { provideTextDocumentContent: (uri) => snapshotDiffs.get(uri.path) || '' },
  );
  context.subscriptions.push(snapshotProvider);

  return {
    diagCollection,
    clearDiagnostics,
    setDiagnosticsFromRun,
    snapshotDiffs,
  };
}

module.exports = {
  setupDiagnosticsAndSnapshot,
};
