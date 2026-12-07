/** Blackbox 回放输出解析与报告目录解析。 */
const fs = require('fs');
const path = require('path');
const { DEFAULT_CONFIG } = require('./config');

// --------------------------------------------------------------- run contract
const HEAD_LINE = /^\[(PASS|FAIL)\]\s+(.+)$/;
const RUN_DIR = /\s{2,}run_dir=(.+)$/;
const CHECK_LINE = /^\s{2,}\[(PASS|FAIL)\]\s+([^:]+):\s*(.*)$/;
const REF_CHECK = /^\s{2,}ref_check:\s*(.*)$/;
const SUMMARY = /^汇总:\s*(\d+)\/(\d+)\s*通过/;

/** 解析 workbench.py run 的 stdout 契约（唯一进度契约，不做二次加工）。 */
function parseRunOutput(stdout) {
  const results = [];
  let current;
  let summary;
  for (const line of String(stdout).split(/\r?\n/)) {
    const head = HEAD_LINE.exec(line);
    if (head) {
      let rest = head[2].trim();
      let runDir;
      const dirMatch = RUN_DIR.exec(rest);
      if (dirMatch) {
        runDir = dirMatch[1].trim();
        rest = rest.slice(0, dirMatch.index).trim();
      }
      let reason;
      if (head[1] === 'FAIL') {
        const separator = rest.indexOf(': ');
        if (separator >= 0) {
          reason = rest.slice(separator + 2).trim();
          rest = rest.slice(0, separator).trim();
        }
      }
      current = {
        index: results.length,
        name: rest,
        status: head[1] === 'PASS' ? 'pass' : 'fail',
        runDir,
        reason,
        checks: [],
      };
      results.push(current);
      continue;
    }
    const check = CHECK_LINE.exec(line);
    if (check && current) {
      current.checks.push({
        status: check[1] === 'PASS' ? 'pass' : 'fail',
        name: check[2].trim(),
        detail: check[3].trim(),
      });
      continue;
    }
    const refCheck = REF_CHECK.exec(line);
    if (refCheck && current) {
      current.refCheck = refCheck[1].trim();
      continue;
    }
    const sum = SUMMARY.exec(line);
    if (sum) summary = { passed: Number(sum[1]), total: Number(sum[2]) };
  }
  return { results, summary };
}

function resolveRunDir(root, runDir, reportsDir = DEFAULT_CONFIG.reportsDir) {
  const base = path.resolve(root, reportsDir);
  const target = path.resolve(base, runDir);
  if (!path.isAbsolute(runDir)) {
    const relative = path.relative(base, target);
    if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) {
      throw new Error(`Illegal run directory: ${runDir}`);
    }
  }
  return target;
}

function listRunDirs(root, reportsDir = DEFAULT_CONFIG.reportsDir) {
  const base = path.resolve(root, reportsDir);
  let names;
  try {
    names = fs.readdirSync(base);
  } catch {
    return [];
  }
  const runs = [];
  for (const name of names) {
    const html = path.join(base, name, 'report.html');
    try {
      const stat = fs.statSync(html);
      if (stat.isFile()) runs.push({ name, mtime: stat.mtimeMs });
    } catch {
      // 无 report.html 的目录不是可打开报告。
    }
  }
  return runs.sort((a, b) => b.mtime - a.mtime);
}

function latestRunDir(root, reportsDir = DEFAULT_CONFIG.reportsDir) {
  const runs = listRunDirs(root, reportsDir);
  return runs.length ? runs[0].name : undefined;
}


module.exports = {
  parseRunOutput,
  resolveRunDir,
  listRunDirs,
  latestRunDir,
};
