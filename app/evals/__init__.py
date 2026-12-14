"""P6 评估骨架（Phase 6）。

legacy 的评估是"YAML 用例 + 手写 15 条规则 + 自制批量 runner"（`agent/evaluation/*`）。
P6 换成骨架（DeepEval/promptfoo/Inspect 任选）前，先把**用例契约与判分规则**
独立出来：本包不依赖 pyyaml/框架，只认"已解析的 dict"，这样 YAML 解析可以换成
骨架自带 loader，而用例 schema 与判分口径保持逐字不变。
"""
