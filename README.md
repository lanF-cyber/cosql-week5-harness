# CoSQL 第五周 Harness 错题定向复算

保留自主编排基线的 903 道通过题。在 76 道已知失分题中，用实际用户输入一致的历史 Harness 回执替换，逐条在 CoSQL 原始 SQLite 库复算。只用专项回执时通过 938/979，加入较早的查值版回执后通过 959/979，还有 20 道失分。复算不调用模型。

整合处于部分完成。这个结果按已知失分题回放，历史回执中的助手前文由各自原批次产生。让 LLM 按当前问题选择 Harness 并在 RSI 执行，仍待验证。

| 要核对的内容 | 文件 |
| --- | --- |
| 修复规则、56 道替换及 20 道剩余失分 | [逐题合并回执](evidence/repair-result.json) |
| 本周本机错题合并代码 | [repair_replay.py](source/repair_replay.py) |
| 现行评分基线、题目参考与历史候选的实际 SQL | [基线](evidence/baseline.csv) · [参考](evidence/references.json) · [候选及用户前文](evidence/candidates.json) |
| 第四周的 RSI 编号案例与可复用经验 | [课程前后端与实跑案例](https://github.com/lanF-cyber/rsi-data-spring-boot/blob/e209410a2ceb3f983abf3b968f27d1ff7394e23b/harness/cases.md) · [历次 Harness 对照](https://github.com/lanF-cyber/data-agent-research/blob/c4eb3141dd453f04d1e17797ae5323fbd56171ce/weeks/week-04/reference-resolution/experiments.md) |

用 Python 3.10 或以上版本复算。取 [CoSQL 原始数据集](https://yale-lily.github.io/cosql) 的 `database` 目录，其中每个数据库位于 `库名/库名.sqlite`。脚本会核对原库 SHA-256，再执行候选 SQL 和参考 SQL。

```text
python -B verify.py --database-root "/path/to/cosql_dataset/database"
```

预期得到原基线 903/979、专项替换后 938/979、合并后 959/979 和仍失分 20 道。证据包保存逐题核验所需的用户消息、查询和交付哈希。
