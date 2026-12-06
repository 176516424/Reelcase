"""生成跨项目实用性验证矩阵（workbench.json + refs.json + README.md）。

用法：python cross_project/build_matrix.py
源文件只读：仅计算 SHA256 并登记绝对路径，不修改任何被测试项目。
路径变更或源码改动后重跑本脚本即可刷新指纹。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

WORK = Path(r"G:\code\Zero Touch")
OUT = Path(__file__).resolve().parent

# 场景矩阵：每个条目是一次真实项目代码块的回放
# project / scene 仅用于 README 分组说明；其余字段是 workbench.json entry 原生字段
CASES = [
    # ---------- 01_GCP ----------
    dict(project="01_GCP", scene="纯函数·字符串拼接", name="gcp_joinurl_basic",
         path="01_GCP/ZeroTouch-CntralAgent/Agent.py", kind="ast_function", symbol="joinUrl",
         inputs={"pathList": ["/api/", "v1/", "certs/"]},
         expect={"return": {"equals": "api/v1/certs"}, "logs_none": ["Traceback"]}),
    dict(project="01_GCP", scene="边界·空输入", name="gcp_joinurl_empty",
         extends="gcp_joinurl_basic",
         inputs={"pathList": []},
         expect={"return": {"equals": ""}, "logs_none": ["Traceback"]}),
    # 异常场景写独立条目：extends 无法把父条目的 expect.return 清空（scene schema 要求 return 至少含一个断言键）
    dict(project="01_GCP", scene="异常分支·类型错误", name="gcp_joinurl_none_raises",
         path="01_GCP/ZeroTouch-CntralAgent/Agent.py", kind="ast_function", symbol="joinUrl",
         inputs={"pathList": None},
         expect={"raises": "TypeError", "logs_none": ["Traceback"]}),

    # ---------- 03_AWS ----------
    dict(project="03_AWS", scene="字符串解析·元组返回", name="aws_parse_arn",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="parse_arn",
         inputs={"arn": "arn:aws:acm:ap-east-1:123456789012:certificate/abc"},
         expect={"return": {"contains": "123456789012"}, "logs_none": ["Traceback"]}),
    dict(project="03_AWS", scene="金母版快照·首次建基线", name="aws_parse_arn_snapshot",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="parse_arn",
         inputs={"arn": "arn:aws:acm:ap-east-1:123456789012:certificate/abc"},
         expect={"snapshot": True, "logs_none": ["Traceback"]}),
    dict(project="03_AWS", scene="畸形输入·异常分支", name="aws_parse_arn_malformed",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="parse_arn",
         inputs={"arn": "not-an-arn"},
         expect={"raises": "IndexError", "logs_none": ["Traceback"]}),
    dict(project="03_AWS", scene="字符串处理·分隔符", name="aws_extract_secret_name",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="extract_secret_name_from_arn",
         inputs={"arn": "arn:aws:secretsmanager:ap-east-1:123456789012:secret:zt-prod-cert-abc123"},
         expect={"return": {"equals": "zt-prod-cert"}, "logs_none": ["Traceback"]}),
    dict(project="03_AWS", scene="标准库导入·base64", name="aws_base64_to_string",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="base64_to_string",
         inputs={"base64_string": "aGVsbG8="},
         expect={"return": {"equals": "hello"}, "logs_none": ["Traceback"]}),
    dict(project="03_AWS", scene="递归函数·嵌套结构", name="aws_get_nested_value",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="get_nested_value",
         inputs={"data": {"a": {"b": [{"target": "found"}]}}, "key": "target"},
         expect={"return": {"equals": "found"}, "logs_none": ["Traceback"]}),

    # ---------- 04_GLB ----------
    dict(project="04_GLB", scene="类型注解·版本解析", name="glb_version_tuple",
         path="04_GLB/glb-agent-version-upgrader/config.py", kind="ast_function", symbol="version_tuple",
         inputs={"version": "1.2.3"},
         expect={"return": {"type": "tuple"}, "logs_none": ["Traceback"]}),
    dict(project="04_GLB", scene="边界·非数字版本", name="glb_version_tuple_invalid",
         extends="glb_version_tuple",
         inputs={"version": "v2-0-1"},
         expect={"return": {"type": "NoneType"}, "logs_none": ["Traceback"]}),
    dict(project="04_GLB", scene="字符串清洗·大小写", name="glb_short_digest16",
         path="04_GLB/glb-certificate-renewal-master_new/version-upgrader-service/src/state.py",
         kind="ast_function", symbol="short_digest16",
         inputs={"digest": "sha256:ABCDEF0123456789abcdef0123456789"},
         expect={"return": {"equals": "abcdef0123456789"}, "logs_none": ["Traceback"]}),
    dict(project="04_GLB", scene="模块级常量·dict 构造", name="glb_merge_labels",
         path="04_GLB/glb-certificate-renewal-master_new/version-upgrader-service/src/state.py",
         kind="ast_function", symbol="merge_service_labels", include_refs=True,
         inputs={"service_obj": {"labels": {"team": "sre"}}, "highest_seq": 5,
                 "highest_digest": "sha256:AAAABBBBCCCCDDDD1111222233334444", "phase": "idle"},
         expect={"return": {"equals": {"team": "sre", "zt-upgrader-highest-seq": "5",
                                       "zt-upgrader-highest-dgst": "aaaabbbbccccdddd",
                                       "zt-upgrader-phase": "idle"}},
                 "logs_none": ["Traceback"]}),
    dict(project="04_GLB", scene="extends 变体·可选参数", name="glb_merge_labels_with_last",
         extends="glb_merge_labels",
         inputs={"last_seq": 12, "last_digest": "sha256:1111222233334444aaaabbbbccccdddd"},
         expect={"return": {"equals": {"team": "sre", "zt-upgrader-highest-seq": "5",
                                       "zt-upgrader-highest-dgst": "aaaabbbbccccdddd",
                                       "zt-upgrader-last-seq": "12",
                                       "zt-upgrader-last-dgst": "1111222233334444",
                                       "zt-upgrader-phase": "idle"}},
                 "logs_none": ["Traceback"]}),

    # ---------- 05_Tools ----------
    # 动态构造的模块常量需 deps.factory 显式注入（AST 抽取只带字面量顶层赋值）
    dict(project="05_Tools", scene="动态常量注入·脱敏归一化", name="tools_normalize",
         path="05_Tools/zerotouch_issue_manager/app/dedup.py", kind="ast_function", symbol="normalize",
         inputs={"value": "Renewal for 10.0.0.1 at 2026-12-05T10:00:00Z"},
         deps={"VARIABLE_PATTERNS": {"kind": "factory",
                                     "module": "examples/cross_project_fakes.py",
                                     "factory": "make_variable_patterns"}},
         expect={"return": {"equals": "renewal for <ip> at <time>"}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="边界·普通文本归一化", name="tools_normalize_plain",
         extends="tools_normalize",
         inputs={"value": "  Certificate_Renewal  "},
         expect={"return": {"equals": "certificate_renewal"}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="多分支·阈值判定 exact", name="tools_classification_exact",
         path="05_Tools/zerotouch_issue_manager/app/dedup.py", kind="ast_function", symbol="classification",
         inputs={"score": 0.95, "exact_threshold": 0.9, "possible_threshold": 0.6},
         expect={"return": {"equals": "exact_duplicate"}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="多分支·阈值判定 possible", name="tools_classification_possible",
         extends="tools_classification_exact",
         inputs={"score": 0.7},
         expect={"return": {"equals": "possible_duplicate"}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="多分支·阈值判定 unique", name="tools_classification_unique",
         extends="tools_classification_exact",
         inputs={"score": 0.3},
         expect={"return": {"equals": "unique"}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="通配符匹配·DNS", name="tools_dns_match_wildcard",
         path="05_Tools/zero-touch-prod-checker-v1.1.0/src/ztcheck/certificate.py",
         kind="ast_function", symbol="_dns_match",
         inputs={"pattern": "*.example.com", "hostname": "api.example.com"},
         expect={"return": {"equals": True}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="通配符匹配·不匹配", name="tools_dns_match_mismatch",
         extends="tools_dns_match_wildcard",
         inputs={"hostname": "api.example.org"},
         expect={"return": {"equals": False}, "logs_none": ["Traceback"]}),
    dict(project="05_Tools", scene="确定性哈希·可复现断言", name="tools_payload_hash",
         path="05_Tools/zerotouch_issue_manager/app/dedup.py", kind="ast_function", symbol="payload_hash",
         inputs={"payload": {"b": 2, "a": 1}},
         expect={"return": {"equals": hashlib.sha256(
             b'{"a":1,"b":2}').hexdigest()}, "logs_none": ["Traceback"]}),

    # ---------- 框架自身（reelcase-vscode 内置核心，夹具指向自身，不再依赖 09 旧副本）----------
    dict(project="09_框架", scene="JSON 序列化·多行文本", name="fw_pretty_text",
         path="reelcase-vscode/reelcase/blackbox/assertions.py", kind="ast_function", symbol="_pretty_text",
         inputs={"value": {"b": 1, "a": 2}},
         expect={"return": {"equals": '{\n  "a": 2,\n  "b": 1\n}'}, "logs_none": ["Traceback"]}),
    dict(project="09_框架", scene="正则断言引擎", name="fw_match_pattern_regex",
         path="reelcase-vscode/reelcase/blackbox/assertions.py", kind="ast_function", symbol="_match_pattern",
         inputs={"message": "renewal failed at step 3", "pattern": "re:step \\d+"},
         expect={"return": {"equals": True}, "logs_none": ["Traceback"]}),
    dict(project="09_框架", scene="异常继承判定", name="fw_exception_matches",
         path="reelcase-vscode/reelcase/blackbox/assertions.py", kind="ast_function", symbol="_exception_matches",
         inputs={"exception": {"type": "ValueError", "framework_error": False},
                 "expected_name": "Exception"},
         expect={"return": {"equals": True}, "logs_none": ["Traceback"]}),
    dict(project="09_框架", scene="不可序列化入参处理", name="fw_json_safe",
         path="reelcase-vscode/reelcase/blackbox/deps.py", kind="ast_function", symbol="_json_safe",
         inputs={"value": [1, 2]},
         expect={"return": {"equals": [1, 2]}, "logs_none": ["Traceback"]}),

    # ---------- 新增：类方法回放（ClassDef 体抽取，无需 self 的一层类方法）----------
    dict(project="01_GCP", scene="类方法回放·ClassDef 体抽取", name="gcp_is_jks_classmethod",
         path="01_GCP/ZeroTouch-GCP-Agent/common/helper/cert_helper.py",
         kind="ast_function", symbol="is_jks",
         inputs={"cert_content": {"$bytes": "/u3+7Q=="}},  # FE ED FE ED = JKS magic
         expect={"return": {"equals": True}, "logs_none": ["Traceback"]}),
    dict(project="01_GCP", scene="类方法回放·非 JKS 阴性变体", name="gcp_is_jks_classmethod_plain",
         extends="gcp_is_jks_classmethod",
         inputs={"cert_content": {"$bytes": "bm90LWEtamtzLWhlYWRlcg=="}},
         expect={"return": {"equals": False}, "logs_none": ["Traceback"]}),

    # ---------- 新增：deps.factory 多全局注入（回调带 dep_name）----------
    dict(project="01_GCP", scene="factory 多全局·脱敏三正则", name="gcp_mask_sensitive",
         path="01_GCP/ZeroTouch-CntralAgent/helper/logHelper.py",
         kind="ast_function", symbol="mask_sensitive_data",
         inputs={"text": "-----BEGIN PRIVATE KEY-----\nABCDEFGH\n-----END PRIVATE KEY----- "
                         "AuthorizationToken: SensitiveToken123456 Bearer AnotherToken654321"},
         deps={"MASK_PATTERNS": {"kind": "factory",
                                 "module": "examples/cross_project_fakes.py",
                                 "factory": "make_mask_patterns",
                                 "args": {"dep_name": "MASK_PATTERNS", "variant": "base"}}},
         expect={"return": {"equals": "***MASKED_PRIVATE_KEY*** AuthorizationToken: ***MASKED_TOKEN*** "
                                      "Bearer ***MASKED_TOKEN***"},
                 "logs_none": ["Traceback"]}),
    # extends 深合并：inputs.text 覆盖、deps.MASK_PATTERNS.args 逐键覆盖（kind/module/factory 继承）
    dict(project="01_GCP", scene="extends 深合并·中文 UTF-8 往返", name="gcp_mask_sensitive_unicode",
         extends="gcp_mask_sensitive",
         inputs={"text": "证书续期 中文分支 AuthorizationToken: SensitiveToken123456 "
                         "Bearer AnotherToken654321"},
         deps={"MASK_PATTERNS": {"args": {"dep_name": "MASK_PATTERNS_ZH", "variant": "zh"}}},
         expect={"return": {"equals": "证书续期 中文分支 AuthorizationToken: ***MASKED_TOKEN*** "
                                      "Bearer ***MASKED_TOKEN***"},
                 "logs_none": ["Traceback"]}),

    # ---------- 新增：None 返回值 + type NoneType ----------
    # extends 无法把父条目的 expect.return.equals 清空（scene schema 要求 return 只含一个断言键），故写独立条目
    dict(project="03_AWS", scene="None 返回值·type NoneType", name="aws_get_nested_value_none",
         path="03_AWS/ZeroTouch-AWS-Jenkins/onboardingTerraform-v2/lambda_code/certAgent/lambda_function.py",
         kind="ast_function", symbol="get_nested_value",
         inputs={"data": {"a": {"b": [{"other": "x"}]}}, "key": "target"},
         expect={"return": {"type": "NoneType"}, "logs_none": ["Traceback"]}),

    # ---------- 新增：异常继承判定（自定义异常子类被 exception_matches 识别）----------
    dict(project="09_框架", scene="异常继承·自定义子类识别", name="fw_exception_matches_custom_subclass",
         path="reelcase-vscode/reelcase/blackbox/assertions.py", kind="ast_function", symbol="_exception_matches",
         inputs={"exception": {"type": "RenewalConfigError", "framework_error": False},
                 "expected_name": "Exception"},
         deps={"CUSTOM_EXC": {"kind": "factory",
                              "module": "examples/cross_project_fakes.py",
                              "factory": "make_custom_exception",
                              "args": {"dep_name": "RenewalConfigError", "base": "ValueError"}}},
         expect={"return": {"equals": True}, "logs_none": ["Traceback"]}),
    dict(project="09_框架", scene="异常继承·非父类拒绝", name="fw_exception_matches_wrong_base",
         extends="fw_exception_matches_custom_subclass",
         inputs={"expected_name": "KeyError"},
         expect={"return": {"equals": False}, "logs_none": ["Traceback"]}),

    # ---------- 新增：含中文/Unicode 输出的字符串断言 ----------
    dict(project="01_GCP", scene="Unicode 字符串断言·UTF-8 往返", name="gcp_joinurl_unicode",
         extends="gcp_joinurl_basic",
         inputs={"pathList": ["/证书目录/", "中文接口/"]},
         expect={"return": {"equals": "证书目录/中文接口"}, "logs_none": ["Traceback"]}),
]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build() -> None:
    entries, refs, seen = [], [], set()
    for case in CASES:
        item = {k: v for k, v in case.items() if k not in ("project", "scene")}
        if "path" in item:
            target = (WORK / item["path"]).resolve()
            if not target.is_file():
                raise FileNotFoundError(target)
            item["path"] = str(target)
            digest = sha256(target)
            if str(target) not in seen:
                seen.add(str(target))
                refs.append({"id": f"{target.stem}-{digest[:8]}",
                             "path": str(target), "sha256": digest})
        entries.append(item)

    manifest = {
        "schema_version": "workbench-v1",
        "name": "reelcase-cross-project-matrix",
        "_comment": "跨 5 个真实项目的代码块回放矩阵；由 cross_project/build_matrix.py 生成，请勿手工改指纹。",
        "refs": "cross_project/refs.json",
        "entries": entries,
        "options": {"timeout": 30, "allow_sha256_mismatch": False},
    }
    (OUT / "workbench.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT / "refs.json").write_text(
        json.dumps({"schema_version": "refs-v1", "refs": refs}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    lines = [
        "# Reelcase 跨项目实用性验证矩阵", "",
        "5 个真实项目 / %d 个代码块 / %d 条引用登记（只读，不改目标源码）。" % (len(CASES), len(refs)), "",
        "生成：`python cross_project/build_matrix.py`  ",
        "校验：`python -m reelcase.blackbox.workbench validate cross_project/workbench.json`  ",
        "执行：`python -m reelcase.blackbox.workbench run cross_project/workbench.json`", "",
        "| 项目 | 场景 | Case |",
        "|---|---|---|",
    ]
    for case in CASES:
        lines.append(f"| {case['project']} | {case['scene']} | `{case['name']}` |")
    lines += ["", "源码改动后重跑生成脚本刷新 SHA256；指纹失配会被拒绝，避免测到旧代码。", ""]
    (OUT / "README.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"生成 {len(entries)} 个 Case / {len(refs)} 条引用登记 -> {OUT}")


if __name__ == "__main__":
    build()
