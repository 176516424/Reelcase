"""手动构造 VSIX 包（零 npm 依赖，替代 vsce）。

VSIX 本质是带特定 manifest 的 zip：
  extension.vsixmanifest
  [Content_Types].xml
  extension/*           扩展全部文件
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{name}" Version="{version}" Publisher="reelcase" />
    <DisplayName>Reelcase - Configurable AI Test Generator and Blackbox Workbench</DisplayName>
    <Description xml:space="preserve">Net-clean KeelTest recreation plus a general Python blackbox replay workbench: AST analysis, AI planning, generation, validation, pytest, triage, self-healing, scenario manifests, reference fingerprints and offline reports.</Description>
    <Tags>python,pytest,unit test,AI,test generator,blackbox,replay</Tags>
    <Categories>Testing,Programming Languages</Categories>
    <GalleryBannerTheme>dark</GalleryBannerTheme>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code" />
  </Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
  </Assets>
</PackageManifest>
"""

CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="vsixmanifest" ContentType="text/xml" />
  <Default Extension="json" ContentType="application/json" />
  <Default Extension="js" ContentType="application/javascript" />
  <Default Extension="py" ContentType="text/x-python" />
  <Default Extension="html" ContentType="text/html" />
  <Default Extension="md" ContentType="text/markdown" />
  <Default Extension="txt" ContentType="text/plain" />
  <Default Extension="xml" ContentType="text/xml" />
  <Default Extension="svg" ContentType="image/svg+xml" />
  <Default Extension="png" ContentType="image/png" />
  <Default Extension="yaml" ContentType="text/yaml" />
</Types>
"""

# 扩展运行时必需文件（相对 ROOT）
FILES = [
    "package.json", "extension.js", "blackbox-ui.js", "bridge.py",
    "media/panel.html", "media/dashboard.html", "media/blackbox.svg", "media/blackbox-icon.png",
    "schemas/workbench.schema.json", "schemas/refs.schema.json",
    "framework_config.json", "workbench.json", "refs.json",
    "workbench.glb-project.template.json",
    "templates/scenario_template.json", "templates/workbench_template.json",
]
DATA_TREES = ("ui", "examples", "examples_external", "cassettes")


def _python_files():
    for folder in (ROOT / "reelcase",):
        for f in sorted(folder.rglob("*.py")):
            if "__pycache__" in f.parts:
                continue
            yield f, f"extension/{f.relative_to(ROOT).as_posix()}"


def main() -> None:
    pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    name, version = pkg["name"], pkg["version"]
    out = ROOT.parent / f"{name}-{version}.vsix"
    assert name == "reelcase"
    missing = [rel for rel in FILES if not (ROOT / rel).is_file()]
    if missing:
        raise SystemExit(f"缺少打包文件：{missing}")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("extension.vsixmanifest", MANIFEST.format(name=name, version=version))
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        for rel in FILES:
            z.write(ROOT / rel, f"extension/{rel}")
        for source, target in _python_files():
            z.write(source, target)
        for tree in DATA_TREES:
            for f in sorted((ROOT / tree).rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    z.write(f, f"extension/{f.relative_to(ROOT).as_posix()}")
        readme = ROOT / "README.md"
        if readme.exists():
            z.write(readme, "extension/README.md")
        readme_zh = ROOT / "README.zh-CN.md"
        if readme_zh.exists():
            z.write(readme_zh, "extension/README.zh-CN.md")
        migration = ROOT / "BLACKBOX_MIGRATION.md"
        if migration.exists():
            z.write(migration, "extension/BLACKBOX_MIGRATION.md")
    print(f"VSIX 已生成：{out} ({out.stat().st_size} bytes)")
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        print(f"包内文件数：{len(names)}")
        for prefix in ("blackbox-ui.js", "reelcase/blackbox/", "schemas/", "examples/", "cassettes/"):
            print(f"  {prefix}: {sum(1 for n in names if prefix in n)}")


if __name__ == "__main__":
    main()
