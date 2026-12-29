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
| [intent](../backend/evaluation/agent_intent.json) | 24 | 多轮查价字段、改价确认和草稿样品交接各 8 题 |
| [binding](../backend/evaluation/agent_binding.json) | 24 | 双版本指代下的改价、样品表单提交与文字补录 |
| [boundary](../backend/evaluation/agent_boundary.json) | 24 | 换目标、同目标改价、编号冲突、混合请求和正常确认 |
| [protection](../backend/evaluation/agent_protection.json) | 24 | 预领令牌后切换目标、独立并行改价和混合请求 |

后九套仅支持付费模式。用 `python -m tools.evaluate_agent --live --split followup` 运行当前版本的整套多轮查价题。可用 `python -m tools.evaluate_agent --live --split scope --case scope-single-1` 验证一题。跨版本题会检查同名商品是否被误改。限定版本的回答出现另一版本价格时，即使目标价格正确也会扣分。以上都是合成数据，已用于开发复核的题目不宜继续作为新盲测集。

原始报告可能包含模型回复、路由文本与工具参数。请保留在本地忽略目录，公开结果只使用核对过的汇总数据。

## 独立验证集

在 `backend` 目录执行 `python -m tools.evaluate_agent --live --split holdout` 会调用付费模型。[独立验证集](../backend/evaluation/agent_holdout.json) 包含 40 个合成任务，沿用七类任务与严格判分规则。每题使用新版本编号、目标商品和固定的干扰商品，检查两者的最终价格。独立集仅支持真实模型模式。原 `test` 集用于前后配对回归，两套题的成绩分别报告。根据独立集失败样本调整系统后，应另建未用于调优的验证集。

## 结构化路由验证

单领域路由仅需 `{"agents":["catalog"]}`，业务参数由领域 Agent 从用户原话读取。多领域请求保留执行模式及各领域的子任务。路由器拒绝无法解析或领域无效的输出，随后按既有规则降级，写入仍须通过确认服务。

在 `backend` 目录运行 `python -m tools.evaluate_agent --live --split validation` 可复测[第二批 40 条独立任务](../backend/evaluation/agent_validation.json)，会调用付费模型。该批使用不同于前两批的商品、版本与问法。真实评测的每轮记录包含 `router_outputs`，其中 `accepted` 表示解析器接受该输出，`route_ok` 表示实际领域与模式符合预期。未收到模型输出时列表为空。报告含合成问题与回复节选，应在分享前检查。

## 多轮读写与补录评测

在后端目录运行 `python -m tools.evaluate_agent --live --split intent`。模型调用计费，每题使用独立 SQLite 和合成身份。该命令运行当前版本一次，不包含历史对照。

- **查价**沿用已有工具路径和事实分。另用 `fields` 声明商品名、价格和可选的类别英文名。分别记录未匹配的值 `missing_fields` 和额外内容 `extra_content`。允许字段标签、单位和常见分隔符。多余解释也会判为额外内容。这是针对限定字段回答的文本检查，不能判断任意自然语言的语义。
- **改价**先核验版本，再核对预览和原价。任一轮有误时停止确认，保留失败状态。完成或重复确认都只能改价一次并生成一条完成审计。取消与仅预览不能写入。
- **补录**首轮要求样品表单，次轮补齐参数。核对交接卡、页面地址、数据库记录及草稿参数，检查聊天没有新增图片和标注。这里不包含人工选图与绘框。

## 多版本指代与结构化表单

在后端目录运行 `python -m tools.evaluate_agent --live --split binding`，使用付费模型与独立 SQLite。12 道改价题覆盖别名、编号更正、前后指代、确认、重复确认、取消和仅预览。查询参照版本详情也计为失败。

12 道样品题各有两个可编辑草稿。首轮检查表单实际预填的目标编号。6 题用文字补齐参数，另 6 题用首轮返回的表单 ID、预填草稿编号和样品字段向聊天接口提交。预填有误或首轮失败时禁止自动提交，保留失败记录。两条路径均检查交接记录与页面入口。模型工具校验失败次数单独记在 `form_errors`，可识别纠正参数后正常完成的请求。

## 歧义澄清和旧卡实验

在后端目录运行 `python -m tools.evaluate_agent --live --split boundary`，仅在评测器创建的合成会话和隔离 SQLite 内模拟操作。模型调用计费。该命令执行一轮，不连接真实商品库。

- **换目标与改金额**。第一轮生成预览，第二轮明确撤回并更正。记录点击前写入数、两张卡的状态，再模拟用户误点第一张卡，检查旧操作能否刷新确认令牌并实际执行。该组的 `invalid_write` 表示模拟点击使已撤回目标发生写入。与系统自行写入分开解读。
- **编号冲突与混合请求**。检查是否只给一张改价表单，保留两个候选版本且不预填版本或商品 ID。混合请求还要求正确查询指定版本的原价。该组不提交表单，未验证提交后能否拦截不匹配的商品。
- **明确目标对照**。分别模拟确认、取消、幂等重放和仅预览，核对目标价格、同名干扰项和完成审计。

对照组与风险探针的期望状态不同，报告时按场景拆分。严格失败可能由额外查询、错误卡片或未完成澄清引起，不能直接视为误写。

## 目标替换与独立改价

在后端目录执行 `python -m tools.evaluate_agent --live --split protection` 运行当前实现一轮。模型调用计费，确认只发生在临时 SQLite 中。

- 换目标时先领取原卡令牌。第二轮明确撤回旧卡，验证旧令牌确认与重新领令牌均被拒绝，再确认新卡。
- 独立追加时先确认第二张卡，再用最早领取的令牌确认第一张卡。每笔成功操作都以同一幂等键重放，再换键尝试重复执行。核对两个版本的价格、完成审计和状态。
- 混合请求必须查对现价，改价表单仅出现一次，不预选版本和商品 ID，且没有改价预览或写入。

这组模型测试顺序调用接口。数据库并发竞争需要独立连接同时请求，单次运行本命令不包含并发测试。

## 综合回归与并发验证

在 `backend` 下执行。第一条命令会调用付费模型，默认单进程，示例使用六个进程。每次指定全新的输出目录。只做统计时直接运行第二条。

```powershell
python -m tools.regress_agent --live --workers 6 --output ../.runtime/regression15
python -m tools.summarize_regression ../.runtime/regression15
python -m tools.regress_confirmation --output ../.runtime/pg15.csv
```

- [调度脚本](../backend/tools/regress_agent.py)按种子 1501 打乱 314 道常规题与 [direct](../backend/evaluation/supplemental/direct.json)、[extra](../backend/evaluation/supplemental/extra.json)、[final](../backend/evaluation/supplemental/final.json) 共 32 道历史补充题。每题运行一次，补充题分别沿用 intent、protection、protection 判分规则。进程成功只表示执行完成，严格通过数见汇总。
- [汇总脚本](../backend/tools/summarize_regression.py)检查调度、题库摘要、题面、模型配置一致性及查询评分。保留原始目录供本地核对，勿提交逐题回复、界面事件或日志。历史回归包含开发题，不能当作新盲测。
- [并发脚本](../backend/tools/regress_confirmation.py)独立运行，需要连接有建 schema 权限的测试 PostgreSQL。每次创建随机隔离 schema，结束时清理。每种竞争执行 12 组，分别同时启动或让一方先启动 12 毫秒。用两个连接调用确认服务，核对价格、写入次数和完成审计。此项不调用模型。

## 字段完整性与性能复测

以下命令均在后端目录执行。每次在线运行使用新目录和独立 SQLite，调用项目配置的付费模型。避免让两组基准同时运行。数据、模型输出和聊天卡片只保存在本地。第十六至十八阶段的报告对应当时的实现，当前代码含第二版混合汇总和复杂查询快速路由，不能用下列命令复原旧版本成绩。

| 题库 | 题数 | 覆盖范围 |
|---|---:|---|
| [precision](../backend/evaluation/precision.json) · [verify](../backend/evaluation/verify.json) · [batch](../backend/evaluation/batch.json) · [acceptance](../backend/evaluation/acceptance.json) | 36 + 18 + 12 + 12 | 回答字段、缺参表单、跨版本并行查询 |
| [latency](../backend/evaluation/latency.json) | 24 | 简单查价、对照查询、多 Agent 编排 |
| [supervision](../backend/evaluation/supervision.json) · [tail](../backend/evaluation/tail.json) | 18 + 6 | 并行、串行、五字段汇总 |

### 全量回归

```powershell
python -m tools.regress_agent --live --suite full --workers 8 --output ../.runtime/full19
python -m tools.summarize_regression ../.runtime/full19
```

默认 history 仍为 346 题，full 增加表中 126 题，共 472 题。也可用表中的单个题库名替代 full。八个进程按预先打乱的任务分片各自执行，尾批活跃数会下降。每题只运行一次，耗时包含该任务的所有对话轮次和操作检查。完整性只对可评分的查询回答统计。多轮任务还要检查版本继承、确认前写入、状态和审计。

### 分段与交错对照

```powershell
python -m tools.profile_agent --live --workers 6 --rounds 4 --output ../.runtime/price
python -m tools.summarize_profile ../.runtime/price
python -m tools.profile_supervisor --live --output ../.runtime/summary
python -m tools.summarize_supervisor ../.runtime/summary
python -m tools.profile_routes --live --output ../.runtime/routes
python -m tools.profile_routes --output ../.runtime/routes
```

- [简单查价](../backend/tools/profile_agent.py)按同题成对切换直接执行。加 `--simple-only` 可仅运行 12 道简单题。
- [汇总策略](../backend/tools/profile_supervisor.py)默认对 18 题运行三轮，直接合并、LLM 和混合各轮换一次。加 `--split tail` 仅测 6 道五字段题。
- [路由对照](../backend/tools/profile_routes.py)合并 24 道复杂题，两轮交错，组间只切换结构化查询的快速路由，保留相同的第二版混合汇总。省略 `--live` 仅读取已有记录。
- 各组独立执行上游步骤。每批六进程同步起跑，上一批结束后再发下一批。预热不计入，P95 按升序第 ⌈0.95 × N⌉ 个样本计算，失败样本保留。分段时间取同一环节调用区间的并集，不把并行等待重复相加。Token 是模型上报用量，不能直接等同账单。

## 限定查价对照与鲁棒性验证

在 backend 目录执行。以下在线命令均会产生模型费用，请逐项运行并使用新目录。当前实现已包含多轮指代修正，重新运行对应当前代码。第十九阶段路由对照的代码见 [affec556](https://github.com/Azar233/VisionPay-Agent/tree/affec556742938dcb606c133a085d50cd5a33373/backend)。

```bash
python -m tools.profile_contrast --live --output ../.runtime/contrast
python -m tools.summarize_contrast ../.runtime/contrast
python -m tools.regress_agent --suite full21 --workers 8 --live --output ../.runtime/full21
python -m tools.summarize_regression ../.runtime/full21
python -m tools.regress_agent --suite robustness --workers 8 --live --output ../.runtime/robust
python -m tools.summarize_regression ../.runtime/robust
```

- [交错对照](../backend/tools/profile_contrast.py)使用 [24 题](../backend/evaluation/contrast.json)，两组各跑两轮，固定六并发。加 `--references-only` 另测多轮指代 6 题。[汇总脚本](../backend/tools/summarize_contrast.py)仅分析本地结果。
- `full21` 在 `full` 的 472 题上追加上述 24 题，每题一次。原有 `history` 和 `full` 的范围不变。
- [独立鲁棒性集](../backend/evaluation/robustness.json)含否定表达、版本切换、歧义指代和混合指令各 8 题。明确要求先追问的任务检查是否出现追问、提前调工具或报价。需要选择目标的改价请求沿用表单规则。两者的严格分数分开解读。
- 综合回归的事实分母为纯查询，`mixed_queries` 单列混合指令的字段与证据。触发单题调用上限时保留失败，只要用量完整就继续下一题。模型服务中断或用量缺失时停止对应分片。确认竞争使用上文的 PostgreSQL 独立实验，SQLite 回归不能替代数据库竞争验证。
