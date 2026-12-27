# 运行 Agent 评测

[返回首页](../README.md) · [实验结果](experiments.md) · [安装说明](setup.md)

## 离线回放

在 `backend` 目录、已安装后端依赖的 Python 环境中单独运行。无需启动 Docker 或开发服务器。

```powershell
python -m tools.evaluate_agent
python -m tools.evaluate_agent --split test
python -m tools.evaluate_agent --split test --case test-write-3
```

默认回放模型响应，运行实际的聊天 SSE、LangChain 工具、操作确认和审计代码。每条任务使用独立 SQLite 库、合成用户和商品，绕过登录，禁用向量库与长期记忆。故障任务主动注入异常，控制台出现“评测故障”属于预期，判分要求停止下游调用并说明失败。进程退出码 0 表示整批通过，1 表示有任务未通过。

[任务集](../backend/evaluation/agent_cases.json)分为 10 条开发任务和 40 条测试任务。覆盖查价、并行、流水线、多轮、缺参、写操作和故障。两组共享任务模板，适合流程回归。离线通过率与延迟不能用于评价大模型能力。追加 `--live` 会调用已配置的 DeepSeek API 并计费，可先用 `python -m tools.evaluate_agent --live --case dev-single-1` 检查一个任务。向量检索仍关闭。

报告按时间写入仓库根目录下的 `.runtime/agent-eval/`，可用 `--output` 指定新 JSON 文件。每条记录包含输入、路由、工具及关键参数、状态、实际价格、价格表写入行数、完成审计数和失败原因。判分要求指定工具与参数、返回事实、回答要点及预期副作用均满足。路由匹配单独统计。工具指标按必需工具计数，禁写率分母只含不应改价的任务。P50 为中位数，P95 取升序第 ⌈0.95N⌉ 项。模型用量缺失记为 null，单轮 stream_tokens 仅含 SSE 上报值，全任务 total_tokens 还包含非流式路由。

## 单 Agent 与多 Agent 配对实验

在 `backend` 目录使用同一 Python 环境。以下命令会使用已配置的 DeepSeek 账户，完整运行涉及 80 个任务，按实际用量计费。每个任务最多发起 10 次模型调用，单次模型请求超时配置为 45 秒，关闭 SDK 自动重试。

```powershell
python -m tools.evaluate_agent --live --architecture single --split test --output ../.runtime/single.json
python -m tools.evaluate_agent --live --architecture multi --split test --output ../.runtime/multi.json
python -m tools.compare_agents ../.runtime/single.json ../.runtime/multi.json --output ../.runtime/paired
```

单 Agent 共享业务工具，按表单用途调用原领域模板。多 Agent 使用现有路由、领域工具和汇总逻辑。模型、温度、初态及写操作保护保持一致。单 Agent 仅用于文本评测，不参与生产服务。使用 `--case` 可指定一条或重复指定多条任务。配对命令要求两组都覆盖完整集合，拒绝重复任务、不同初态或不一致的模型配置。

有用例未通过时保留报告并继续比较，勿筛掉失败记录。输出的 `pairs.csv` 逐题对照，`summary.json` 汇总结果。严格通过率要求指定工具和参数路径。通过版本列表或跨版本搜索取得相同事实时，报告单列 `alternative_evidence` 供复核，严格得分保持不变。真实评测保留回复节选，只使用合成任务并在对外分享前检查内容。每次运行请使用新的文件名和输出目录。

## 交错复测与消融

[交错运行脚本](../backend/tools/run_agent_pairs.py) 默认只在仓库的 `.runtime/agent-eval/` 生成调度表，不发出模型请求。每题配对运行，第二轮反转先后顺序。设置相同的种子可重建题目顺序。

```powershell
python -m tools.run_agent_pairs --split validation --baseline single --seed 601
python -m tools.run_agent_pairs --split challenge --baseline no-fast --seed 701
```

**加上 `--live` 后会调用付费模型。** 上述两条命令分别对应 160 和 128 次任务执行，默认串行，可通过 `--workers` 设置并发进程数。实验组为当前多 Agent，`--baseline` 可选单 Agent（`single`）、关闭快速路由（`no-fast`）、只保留规则降级（`rules`）或串行化子任务（`serial`）。后面三种也可用 [单次评测入口](../backend/tools/evaluate_agent.py) 的 `--ablation` 分别运行。配对脚本保留失败任务，输出逐题 JSON、长表 `pairs.csv` 与分轮 `summary.json`。请按每轮任务通过数解读，勿把重复执行计为独立题目。

## 合成测试集

| 参数 | 题数 | 用途 |
|---|---:|---|
| [dev / test](../backend/evaluation/agent_cases.json) | 10 / 40 | 工具与业务链路回归，支持离线回放 |
| [holdout](../backend/evaluation/agent_holdout.json) | 40 | 早期独立集，包含已分析的路由异常 |
| [validation](../backend/evaluation/agent_validation.json) | 40 | 结构化路由验证与架构复测 |
| [challenge](../backend/evaluation/agent_challenge.json) | 32 | 跨版本同名、不同价格、确认与故障场景 |
| [scope](../backend/evaluation/agent_scope.json) | 32 | 限定版本的单品、多轮、并行和依赖查询 |
| [followup](../backend/evaluation/agent_followup.json) | 24 | 先确认版本，再查同名商品的价格，含商品名和类别字段干扰 |

后五套仅支持付费模式。用 `python -m tools.evaluate_agent --live --split followup` 运行当前版本的整套多轮查价题。可用 `python -m tools.evaluate_agent --live --split scope --case scope-single-1` 验证一题。跨版本题会检查同名商品是否被误改。限定版本的回答出现另一版本价格时，即使目标价格正确也会扣分。以上都是合成数据，已用于开发复核的题目不宜继续作为新盲测集。

原始报告可能包含模型回复、路由文本与工具参数。请保留在本地忽略目录，公开结果只使用核对过的汇总数据。

## 独立验证集

在 `backend` 目录执行 `python -m tools.evaluate_agent --live --split holdout` 会调用付费模型。[独立验证集](../backend/evaluation/agent_holdout.json) 包含 40 个合成任务，沿用七类任务与严格判分规则。每题使用新版本编号、目标商品和固定的干扰商品，检查两者的最终价格。独立集仅支持真实模型模式。原 `test` 集用于前后配对回归，两套题的成绩分别报告。根据独立集失败样本调整系统后，应另建未用于调优的验证集。

## 结构化路由验证

单领域路由仅需 `{"agents":["catalog"]}`，业务参数由领域 Agent 从用户原话读取。多领域请求保留执行模式及各领域的子任务。路由器拒绝无法解析或领域无效的输出，随后按既有规则降级，写入仍须通过确认服务。

在 `backend` 目录运行 `python -m tools.evaluate_agent --live --split validation` 可复测[第二批 40 条独立任务](../backend/evaluation/agent_validation.json)，会调用付费模型。该批使用不同于前两批的商品、版本与问法。真实评测的每轮记录包含 `router_outputs`，其中 `accepted` 表示解析器接受该输出，`route_ok` 表示实际领域与模式符合预期。未收到模型输出时列表为空。报告含合成问题与回复节选，应在分享前检查。
