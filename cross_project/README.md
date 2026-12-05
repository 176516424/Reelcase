# Reelcase 跨项目实用性验证矩阵

5 个真实项目 / 34 个代码块 / 10 条引用登记（只读，不改目标源码）。

生成：`python cross_project/build_matrix.py`  
校验：`python -m reelcase.blackbox.workbench validate cross_project/workbench.json`  
执行：`python -m reelcase.blackbox.workbench run cross_project/workbench.json`

| 项目 | 场景 | Case |
|---|---|---|
| 01_GCP | 纯函数·字符串拼接 | `gcp_joinurl_basic` |
| 01_GCP | 边界·空输入 | `gcp_joinurl_empty` |
| 01_GCP | 异常分支·类型错误 | `gcp_joinurl_none_raises` |
| 03_AWS | 字符串解析·元组返回 | `aws_parse_arn` |
| 03_AWS | 金母版快照·首次建基线 | `aws_parse_arn_snapshot` |
| 03_AWS | 畸形输入·异常分支 | `aws_parse_arn_malformed` |
| 03_AWS | 字符串处理·分隔符 | `aws_extract_secret_name` |
| 03_AWS | 标准库导入·base64 | `aws_base64_to_string` |
| 03_AWS | 递归函数·嵌套结构 | `aws_get_nested_value` |
| 04_GLB | 类型注解·版本解析 | `glb_version_tuple` |
| 04_GLB | 边界·非数字版本 | `glb_version_tuple_invalid` |
| 04_GLB | 字符串清洗·大小写 | `glb_short_digest16` |
| 04_GLB | 模块级常量·dict 构造 | `glb_merge_labels` |
| 04_GLB | extends 变体·可选参数 | `glb_merge_labels_with_last` |
| 05_Tools | 动态常量注入·脱敏归一化 | `tools_normalize` |
| 05_Tools | 边界·普通文本归一化 | `tools_normalize_plain` |
| 05_Tools | 多分支·阈值判定 exact | `tools_classification_exact` |
| 05_Tools | 多分支·阈值判定 possible | `tools_classification_possible` |
| 05_Tools | 多分支·阈值判定 unique | `tools_classification_unique` |
| 05_Tools | 通配符匹配·DNS | `tools_dns_match_wildcard` |
| 05_Tools | 通配符匹配·不匹配 | `tools_dns_match_mismatch` |
| 05_Tools | 确定性哈希·可复现断言 | `tools_payload_hash` |
| 09_框架 | JSON 序列化·多行文本 | `fw_pretty_text` |
| 09_框架 | 正则断言引擎 | `fw_match_pattern_regex` |
| 09_框架 | 异常继承判定 | `fw_exception_matches` |
| 09_框架 | 不可序列化入参处理 | `fw_json_safe` |
| 01_GCP | 类方法回放·ClassDef 体抽取 | `gcp_is_jks_classmethod` |
| 01_GCP | 类方法回放·非 JKS 阴性变体 | `gcp_is_jks_classmethod_plain` |
| 01_GCP | factory 多全局·脱敏三正则 | `gcp_mask_sensitive` |
| 01_GCP | extends 深合并·中文 UTF-8 往返 | `gcp_mask_sensitive_unicode` |
| 03_AWS | None 返回值·type NoneType | `aws_get_nested_value_none` |
| 09_框架 | 异常继承·自定义子类识别 | `fw_exception_matches_custom_subclass` |
| 09_框架 | 异常继承·非父类拒绝 | `fw_exception_matches_wrong_base` |
| 01_GCP | Unicode 字符串断言·UTF-8 往返 | `gcp_joinurl_unicode` |

源码改动后重跑生成脚本刷新 SHA256；指纹失配会被拒绝，避免测到旧代码。
