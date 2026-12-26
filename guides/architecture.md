# 功能与架构

[返回首页](../README.md) · [演示](demos.md) · [架构](architecture.md) · [安装](setup.md) · [使用](usage.md) · [配置与 API](reference.md) · [实验](experiments.md)

## 1. 核心功能

### 1.1 商品检测与智能对话

- 在 `/chat` 上传单张图片、多张图片或 ZIP，由 Detection Agent 执行检测。
- 支持通过聊天附件提交 MP4、AVI、MOV、MKV 视频；默认启用 ByteTrack 跨帧跟踪，返回关键帧、按唯一轨迹去重的数量统计和 H.264 标注视频。
- Android IP Webcam MJPEG 实时检测、ByteTrack 轨迹去重和实时计价；结算端支持“累计/瞬时”两种扫描模式。
- 返回类别、置信度、边界框、标注图、推理耗时和商品价格汇总。
- Supervisor 首选由 DeepSeek 驱动的 LLM 路由器，将请求交给 Detection、Dataset、Training、Catalog 或 Knowledge Agent，支持单 Agent、多 Agent 并行和按依赖顺序执行的流水线三种模式，并通过 SSE 流式返回结果。
- 所有领域 Agent 共用结构化参数问询卡；缺少任务参数时在聊天内一次性填写。Dataset Agent 的添加样品操作随后进入页面交接，由用户选择本地文件夹并逐图人工绘框。
- 保存检测会话、附件、任务历史和数据看板统计。

#### 多 Agent 架构与权限边界

多 Agent 仅面向已登录的后台经营者，统一从 `/chat` 进入；顾客可见的 `/checkout` 不接入 Agent、RAG 或长期记忆。Supervisor 负责路由、会话上下文和流式事件，各领域 Agent 只持有其职责范围内的工具：

| Agent | 职责与工具范围 |
| --- | --- |
| Detection Agent | 对聊天附件执行图片、批量图片或视频商品检测，并返回检测结果。 |
| Dataset Agent | 查询版本、查看详情、派生、冻结、归档，以及发起添加/删除样品的人工标注交接。 |
| Training Agent | 查询训练任务、日志和指标；发起训练启动、停止及默认模型切换的待确认操作。 |
| Catalog Agent | 查询价目表、缺价商品和条码；发起改价、清除价格的待确认操作。 |
| Knowledge Agent | 解释平台能力和通用概念，检索操作知识库与故障案例，并保存或召回经营者明确要求记住的稳定偏好。 |

每个后台账号可以在 `/settings` 的“自定义指令”中设置统一的 Agent 响应偏好，例如输出语言、语气、角色化口吻、自称方式、详细程度、结论顺序和 Markdown 表格格式。指令按 `user_id` 存入 PostgreSQL，不进入 RAG、长期记忆或聊天历史；保存后对该账号新发送的消息立即生效，并注入 Detection、Dataset、Training、Catalog 和 Knowledge Agent。自定义指令可以覆盖系统默认的专业、克制和中文等表达风格；emoji、颜文字或装饰图标只有在用户明确要求时才允许。指令只能改变回答方式，不能改变 Agent 的真实身份与职责，也不能改变 Supervisor 路由、工具参数、权限、事实来源、影响预览、确认令牌、幂等保护和操作审计。

Agent 不把知识库或记忆当作实时事实来源：数据集、训练、检测、价格等状态一律以领域工具返回的数据为准。涉及派生、冻结、归档、删除、训练控制、模型切换和改价等写操作时，系统会先展示影响范围预览；用户在卡片中确认后才执行。确认令牌为一次性且有时效，重复请求由幂等键返回首次结果；操作状态、参数、执行人和结果会记录到审计记录中。

当领域工具缺少具体参数时，Agent 必须调用统一的 `request_user_input_form`。Agent 只能提交操作标识 `purpose` 和已知默认值，标题、字段、顺序、文案与固定选项全部来自后端模板注册表，因此同一操作每次生成的表单结构一致。前端按模板 schema 渲染文本、数字、整数、单选、多选、开关和日期字段，并支持条件显示与默认值。每张表单具有会话内唯一 `form_id`；后端按原始 schema 校验提交值、拒绝重复提交，并强制返回发起表单的 Agent 继续处理。参数表单不替代高风险确认卡，也不承载文件上传、图片选取或检测框绘制。

#### Agent 路由规则

每条管理端消息首选由 DeepSeek 驱动的 LLM 路由器判断归属（temperature 0、20 秒超时，未配置密钥时直接跳过）。路由器输出严格 JSON，将用户意图拆分为一个或多个 Agent 的自包含子任务，并给出三种执行模式之一：

- `single`：单 Agent 处理。
- `parallel`：多个 Agent 相互独立并发执行。
- `pipeline`：多个 Agent 存在依赖，按顺序执行并把前序结果注入下游。

多 Agent 结果由 Supervisor 汇总为统一回复；即使某个 Agent 返回参数表单、页面交接或确认卡片，其余 Agent 的回答仍会照常汇总展示。数据集加样等流程中含样品字段的消息有一条会话延续保护，会直接进入 Dataset Agent。

LLM 路由不可用（未配置密钥、超时或输出非法）时，系统按可审计的降级链依次判断：附件检测与强业务意图规则、未完成工作流延续、`text-embedding-v4` 语义候选、关键词和上一轮 Agent，最终交给 Knowledge Agent 澄清。降级链中的强意图规则仍可覆盖语义候选，例如“向 `mutation-smoke-v2` 添加新的商品”进入 Dataset Agent，“启动训练”进入 Training Agent；覆盖时记录路由日志。

### 1.2 数据集版本管理

- 导入已有 YOLO 数据集作为不可变基线。
- 导入已有已训练模型 `best.pt`，自动生成可用于检测和价目管理的模型目录版本，无需重新训练。
- 扫描 `data.yaml`、图片和 YOLO 标注，建立数据库索引与 `manifest.json`。
- 为商品建立跨版本稳定的 `product_id` 和 `product_key`。
- 从冻结版本派生可编辑草稿，不直接修改历史版本。
- 将样本添加拆分为“新商品训练图”“已有商品训练图”和“val/test 结账场景”三种模式。
- 所有检测框均由用户在图形化界面手工绘制，不再使用自动候选框。
- train 图片只标记一种商品的多个拍摄角度；val/test 场景可在一张图中标记多个已有商品。
- 搜索并删除商品的全部相关标注；单商品图片随之删除，多商品场景仍有其他有效框时保留，并自动重排后续 `class_index`。
- 校验、冻结、归档和删除草稿。
- 派生版本、添加样本、删除商品和删除草稿提供实时进度。

### 1.3 模型训练与版本选择

- 从已冻结的数据集版本启动 YOLOv11 训练。
- 展示 epoch、批次进度、日志、Loss、Precision、Recall 和 mAP。
- 支持停止任务、模型评估、结果下载和模型导出。
- 支持导入集群 `sbatch` 或其他离线 Ultralytics 训练结果。
- 每次成功训练的 `best.pt` 自动登记为独立模型版本。
- 同一数据集可以多次训练，每次训练保留独立参数、指标和权重路径。
- 在“模型训练”页面选择当前检测模型，图片、视频、实时检测和结算共用该选择。
- 兼容已有 `backend/best.pt`，自动登记为“正式版v1.0”。

### 1.4 商品价格与自助结算

- 管理商品名称、SKU、商品条码、单价和币种。
- 检测结果自动汇总数量、单价、小计和总价。
- 结算端允许调整数量或移除商品，服务端重新读取价格并计价。
- 缺价商品明确标记为未定价，不会被静默计入总价。
- 生成动态二维码，支持手机端模拟微信或支付宝付款。
- 保存订单状态和结算历史；模拟支付不会连接真实支付渠道或产生资金交易。

## 2. 系统架构

```mermaid
flowchart LR
    Browser["Vue 3 / Vite 前端"] --> API["FastAPI API"]
    Phone["Android IP Webcam"] --> Camera["MJPEG 代理与实时检测"]
    Camera --> Detection["YOLO 检测服务"]
    API --> Auth["JWT 认证与用户管理"]
    API --> Dataset["数据集版本服务"]
    API --> Training["训练任务服务"]
    API --> Detection
    API --> Checkout["结算与模拟支付"]
    API --> Supervisor["Multi-Agent Supervisor"]
    Supervisor --> DetectionAgent["Detection Agent"]
    Supervisor --> DatasetAgent["Dataset Agent"]
    Supervisor --> TrainingAgent["Training Agent"]
    Supervisor --> CatalogAgent["Catalog Agent"]
    Supervisor --> KnowledgeAgent["Knowledge Agent"]
    Dataset --> Files["数据集与 manifest"]
    Training --> Models["runs/train/.../best.pt"]
    Models --> Registry["模型版本注册表"]
    Files --> Registry
    Registry --> Detection
    Auth --> PostgreSQL[(PostgreSQL)]
    Dataset --> PostgreSQL
    Training --> PostgreSQL
    Detection --> PostgreSQL
    Checkout --> PostgreSQL
    Dataset -.进度.-> Redis[(Redis)]
    Detection -.视频进度.-> Redis
    API -.启动检查.-> MinIO[(MinIO)]
    Supervisor --> DeepSeek["DeepSeek API"]
    Supervisor --> DashScope["DashScope text-embedding-v4"]
    DashScope --> Chroma["Chroma: 路由 / RAG / 长期记忆"]
```

### 2.1 数据集、训练与检测关系

```mermaid
flowchart LR
    Baseline["导入基线 dataset"] --> Index["扫描图片、标注和类别"]
    Index --> Stable["建立稳定商品身份"]
    Stable --> Frozen["冻结基线"]
    Frozen --> Draft["派生草稿"]
    Draft --> Mutation["添加或删除商品"]
    Mutation --> Rewrite["重写图片、标签、data.yaml 与 manifest"]
    Rewrite --> Validate["校验并冻结"]
    Validate --> Train["一次或多次训练"]
    Train --> Best["登记每次训练的 best.pt"]
    Best --> Select["选择检测模型版本"]
    Existing["已有已训练模型 best.pt"] --> Catalog["读取类别并建立模型目录版本"]
    Catalog --> Select
    Select --> Detect["检测与结算"]
```

### 2.2 稳定商品身份与计价

每次检测都可以从模型版本追溯到训练任务和数据集版本。系统用该版本的 `class_index` 查找对应的 `product_id` 和 `product_key`，再读取商品名称、条码和价格。

`class_index` 是某个数据集版本内的 YOLO 类别编号，删除商品后可能变化，不能作为永久商品主键。系统使用以下规则保持商品身份稳定：

- `Product.id`：数据库内部稳定主键。
- `Product.product_key`：跨数据集版本使用的稳定业务键。
- 基线数据已有商品条码时，`product_key` 为 `barcode:<商品条码>`。
- 没有条码的基线商品使用场景、旧类别和类别名生成确定性的 UUIDv5。
- 新增商品提供条码时沿用 `barcode:<商品条码>`；不提供时生成 `prod:<UUID>`。
- 删除商品只会重排该数据集版本的 `class_index`，不会重写其他商品的 `product_id` 或 `product_key`。

新版训练模型的计价路径为：

```text
ModelVersion.dataset_version_id
→ DatasetClassMapping.class_index
→ Product.id
→ ProductPrice.product_id
```

未绑定数据集版本的兼容模型（例如“正式版v1.0”）无法恢复历史映射，因此使用旧规则 `category_id = class_id + 1` 查价。

### 2.3 知识库、故障案例与长期记忆架构

知识能力仅服务于已登录的后台经营者，不进入顾客结算端 `/checkout`。系统使用阿里云百炼 `text-embedding-v4` 生成 1024 维向量，使用本地 Chroma 和 Cosine 距离保存四类彼此隔离的数据。DeepSeek 负责理解、工具选择和回答生成；Embedding 只负责把文本转换成检索或路由所需的向量，不直接生成答案。

```mermaid
flowchart TB
    subgraph Sources["可维护的数据源"]
        KnowledgeDocs["backend/knowledge_base\n业务规则与操作文档"]
        FaultDocs["backend/fault_case_base\n可重复构建的故障案例"]
        ConfirmedFault["POST /api/knowledge/fault-cases\n动态确认案例"]
        RouteSamples["5 个 Agent 的语义路由样例"]
        ExplicitMemory["经营者明确要求记住的稳定偏好"]
    end

    KnowledgeDocs --> Chunker["TokenChunker\n400 Token / 重叠 60 Token"]
    FaultDocs --> Chunker
    Chunker --> Embedding["DashScope text-embedding-v4\n1024 维"]
    ConfirmedFault --> Embedding
    RouteSamples --> Embedding
    ExplicitMemory --> Embedding

    Embedding --> KnowledgeCollection[("visionpay_knowledge")]
    Embedding --> FaultCollection[("visionpay_fault_cases")]
    Embedding --> RouteCollection[("visionpay_agent_routes")]
    Embedding --> MemoryCollection[("visionpay_long_term_memory")]

    Supervisor["Multi-Agent Supervisor"] --> RouteCollection
    Supervisor --> KnowledgeAgent["Knowledge Agent"]
    KnowledgeAgent --> KnowledgeCollection
    KnowledgeAgent --> FaultCollection
    KnowledgeAgent --> MemoryCollection
    KnowledgeAgent --> FixedFacts["代码内固定能力事实"]

    DomainAgents["Detection / Dataset / Training / Catalog Agent"] --> DomainTools["领域工具与 PostgreSQL\n实时业务事实"]
```

#### 数据源与目录

```text
backend/
├── knowledge_base/
│   ├── catalog/       # 价目、商品身份、币种精度与缺价处理（6 份）
│   ├── dataset/       # 数据集生命周期、版本操作、标注与校验（7 份）
│   ├── detection/     # 检测输入、参数、结果解释与误检漏检（7 份）
│   ├── general/       # 平台通用流程、安全确认、审计与操作边界（6 份）
│   └── training/      # 训练状态、参数、指标、远程训练与发布（7 份）
└── fault_case_base/   # 已确认且可重复构建的故障案例（8 份）
```

上述数量是当前版本的初始基准，不是代码限制。两个目录均递归扫描 `.md` 和 `.txt`；文档相对于根目录的一级目录名会写入 Chunk 的 `domain` 元数据，可用于领域过滤。原始文档随 Git 管理，生成后的 Chroma 数据位于项目根目录 `.runtime/chroma`，属于可重建运行时数据并被 Git 忽略。

#### Chroma 集合职责

| 集合 | 当前初始基准 | 写入来源 | 用途 |
| --- | ---: | --- | --- |
| `visionpay_knowledge` | 35 Chunk / 33 份文档 | `backend/knowledge_base/` | 稳定业务规则、操作流程、字段解释和排障方法的 RAG 检索 |
| `visionpay_fault_cases` | 8 Chunk / 8 份文档 | `backend/fault_case_base/`；确认案例 API | 检索与当前症状相似的历史故障和解决方案 |
| `visionpay_agent_routes` | 20 条样例 | 5 个 Agent 各 4 条语义样例 | 为 Supervisor 提供每条输入的 Embedding 路由候选 |
| `visionpay_long_term_memory` | 初始为 0 | Knowledge Agent 显式保存 | 按 `user_id` 隔离的经营者稳定偏好 |

集合计数会随文档、故障案例和用户记忆变化。长期记忆初始为 0 是正常状态；它不会在普通聊天中自动记录所有内容。

#### 检索重写、阈值与去重

业务知识和故障案例不再直接返回原始 Top K。检索前会结合 `ChatSession.context_state` 中的当前工作流和实体重写问题，例如把“这个版本怎么冻结”重写为“Dataset 数据集版本冻结条件、影响范围和操作流程”，同时保留用户原话和已知版本信息。明确的新意图优先于旧工作流，概念定义问题不会被陈旧任务状态污染。

检索时先按 `RAG_CANDIDATE_MULTIPLIER` 过召回候选，再依次执行最低相似度过滤、同文档相邻 Chunk 去重、跨文档近重复内容去重和单文档结果数量限制，最后返回 Top K。返回结果包含实际使用的 `rewritten_query`、领域、purpose、是否使用上下文以及每条结果的相似度和最终排名，便于审计检索效果。

长期记忆只允许 `preference`、`stable_fact`、`output_format` 和 `workflow` 四类稳定信息。写入时会拦截密码、Token、密钥、实时价格和临时任务状态；完全相同的内容直接去重，高相似的新偏好覆盖旧记录并增加 revision。召回同时执行用户隔离、类别过滤和最低相似度过滤，后台 API 支持分页查看、修改和删除。

#### 索引构建与同步

`backend/tools/build_knowledge_index.py` 会构建业务知识、故障案例两个文档索引，并初始化语义路由集合。每次文档构建执行以下流程：

1. 递归扫描 `.md`、`.txt`，按配置执行 400 Token 切片和 60 Token 重叠。
2. 使用“相对路径 + Chunk 序号 + Chunk 内容”的 SHA-256 生成内容寻址 ID。
3. 批量调用 DashScope 生成向量，先 upsert 完整的新快照。
4. 新快照写入成功后，比较新旧 ID 并删除被修改或已删除文档遗留的陈旧 Chunk。
5. 只清理带有文档索引标记的记录，因此通过 `/api/knowledge/fault-cases` 动态写入的确认案例不会在重建时被误删。

内容寻址 ID 使未变化文档的重复构建保持幂等。先写后删也保证 Embedding 或写入失败时旧快照仍可检索，不会因一次失败重建而先清空线上索引。

#### Knowledge Agent 工具链

| 工具 | 数据来源 | 说明 |
| --- | --- | --- |
| `get_platform_agent_capabilities` | 代码内固定事实 | 回答 Agent 数量、职责和权限边界；不依赖 RAG，知识文档不能覆盖这些事实 |
| `search_management_knowledge` | `visionpay_knowledge` | 检索管理规则、操作流程和字段解释，可按 `domain` 过滤 |
| `search_fault_cases` | `visionpay_fault_cases` | 根据故障现象召回相似案例 |
| `remember_management_preference` | `visionpay_long_term_memory` | 仅在用户明确要求记住时保存稳定偏好，并绑定当前 `user_id` |
| `recall_management_memory` | `visionpay_long_term_memory` | 仅召回当前经营者自己的相关记忆 |

#### 强制检索与来源引用

Knowledge Agent 不再只依赖提示词决定是否检索。除 Agent 能力边界、明确的长期记忆操作、问候等不需要知识库的问题外，知识型问题会在模型生成前由后端确定性调用 `search_management_knowledge`；包含报错、异常、失败、HTTP 错误码等故障信号时，会依次检索故障案例和业务知识。检索结果作为系统维护的 grounding 上下文注入模型，模型负责整理答案，不能跳过检索直接把自身推断表述为平台事实。

每次强制检索都会发送 `knowledge_sources` SSE 事件，包含原问题、实际改写问题、集合、领域、来源文件、相似度、排名和内容摘要。`/chat` 会在回答下方显示可收缩的“参考知识”卡片；未达到相似度阈值时也会明确显示无可靠资料。结构化来源同时写入 `ChatMessage.tool_calls.knowledge_sources`，重新打开历史会话后仍可查看。

#### RAG 离线评测

`backend/evaluation/rag_cases.json` 保存与当前业务知识和故障文档绑定的基准问题，覆盖 Dataset、Training、Catalog、Detection、确认审计和常见故障。`backend/tools/evaluate_rag.py` 使用真实 Embedding 与本地 Chroma 索引计算来源命中率、MRR、领域准确率、关键词覆盖率和无结果率；评测数据中的阈值可用于本地或 CI 门禁。

#### 数据边界与事实优先级

| 信息类型 | 正确来源 | 是否进入业务知识 RAG |
| --- | --- | --- |
| 稳定规则、操作步骤、字段含义、排障手册 | `knowledge_base` | 是 |
| 已确认故障现象与解决方案 | `fault_case_base` 或确认案例 API | 进入独立故障案例集合 |
| 当前数据集版本、训练状态、实时指标、默认模型、检测结果、商品价格 | 领域 Agent 工具与 PostgreSQL | 否，必须实时查询 |
| Agent 数量、职责和权限 | 代码内固定能力事实 | 否，避免文档过期覆盖运行时事实 |
| 用户明确要求保存的稳定偏好 | 按 `user_id` 隔离的长期记忆 | 进入独立记忆集合 |
| 密码、Token、实时价格、临时任务状态 | 不保存 | 否 |

当检索结果与领域工具冲突时，以领域工具的实时返回为准。RAG 不直接执行派生、冻结、归档、删除、启动训练、切换模型或改价等写操作；这些操作仍必须经过参数表单、影响范围预览、一次性确认令牌、幂等保护和操作审计。

### 2.4 模型上下文架构与工作方法

`/chat` 没有把整段聊天记录无限追加到 Prompt，而是采用“完整事件留存、结构化任务状态、Token 感知对话窗口、按需检索增强、当轮工具上下文”的混合架构。这样既保留审计和连续操作能力，也避免长会话不断挤占上下文或让旧任务污染新意图。

#### 2.4.1 上下文分层

| 层级 | 数据来源 | 主要作用 | 生命周期与模型可见性 |
| --- | --- | --- | --- |
| 完整会话记录 | PostgreSQL `ChatMessage` | 保存用户消息、Agent 回复、路由结果、表单、附件引用、工具调用和工具结果，用于历史查询与审计 | 持久化保存；不会整段无上限发送给模型 |
| 结构化任务状态 | PostgreSQL `ChatSession.context_state` | 保存当前 Agent、未完成工作流、业务实体、已知/缺失参数和待办操作 | 会话级持久化；每轮作为系统上下文注入，并参与路由和检索问题改写 |
| Token 感知对话窗口 | `context_summary` + 近期 `ChatMessage` | 保留近期原文，把较早对话压缩为可增量更新的摘要 | 每轮动态组装，只选取预算内内容 |
| 检索增强上下文 | Chroma 中的知识文档、故障案例和经营者长期记忆 | 补充操作规范、历史故障处理方案和用户明确保存的稳定偏好 | 按问题相关性检索，不等同于聊天历史；长期记忆按 `user_id` 隔离 |
| 当轮工具上下文 | LangChain Agent scratchpad | 保存本轮工具调用参数与结果，支持 Agent 在一次执行中连续推理 | 仅当前请求有效；重要结果会脱敏、限长后写回会话记录和结构化状态 |

结构化状态 `ConversationState` 的主要字段如下：

| 字段 | 含义 |
| --- | --- |
| `active_agent` | 最近处理当前任务的领域 Agent |
| `active_workflow` | 当前工作流的领域、操作目的和状态，例如等待输入、等待页面交接或等待确认 |
| `entities` | 已确认的数据集版本、商品、模型、训练任务、场景等业务实体 ID 或名称 |
| `known_values` / `missing_fields` | 已收集参数与仍需通过结构化问询表单补充的参数 |
| `pending` | 待提交表单、页面交接或待确认操作的引用和状态 |
| `last_tool` | 最近一次领域工具的脱敏输入与结果摘要 |
| `updated_at` | 状态最近更新时间 |

这些字段主要由已校验的表单提交、领域工具返回、页面交接和确认操作等权威事件更新，不依赖模型从自然语言回复中猜测数据集 ID、任务 ID 或操作是否已经完成。

#### 2.4.2 每轮请求如何工作

```mermaid
flowchart LR
    A["用户消息、表单或附件"] --> B["从数据库校准未完成任务"]
    B --> C["按 Token 预算组装历史窗口"]
    B --> D["结合当前输入和任务状态路由"]
    B --> E["结合任务状态改写检索问题"]
    E --> F["召回相关长期记忆"]
    C --> G["领域 Agent 执行"]
    D --> G
    F --> G
    G --> H["调用领域工具或 RAG 检索工具"]
    H --> I["保存消息、用量与权威结果"]
    I --> J["更新 ConversationState"]
```

一次管理端 Agent 调用的模型输入按以下顺序形成：

1. 当前领域 Agent 的系统提示词，以及与本次问题相关的经营者长期记忆。
2. 较早对话的增量摘要和系统维护的结构化任务状态。
3. 预算内的最近消息原文，包括必要的表单提交、附件引用，以及经过脱敏和限长的工具事实。
4. 当前用户消息；结构化表单会先由后端校验，再作为可信参数附加到当前输入。
5. 当前轮 Agent 的工具 scratchpad。工具返回的实时业务事实优先于摘要、RAG 内容和模型推断。

Detection Agent 直接消费本轮待检测附件；Dataset、Training、Catalog 和 Knowledge 等管理端 Agent 会自动召回相关长期记忆。Knowledge Agent 的知识型问题会在生成前强制检索相关片段，故障问题同时检索故障案例与操作知识，但不会在每轮把整个知识库注入 Prompt；能力边界和记忆管理等问题仍使用各自的权威工具。

#### 2.4.3 上下文如何参与路由

当前消息始终是判断新意图的主要信号。明确的检测、数据集、训练或价目表操作可以覆盖旧会话状态；只有“继续”“这个版本”“用刚才那个任务”等依赖指代、且确实存在未完成工作流时，才使用 `active_workflow` 和 `entities` 延续原 Agent。

默认混合路由首选 LLM 路由器：它为每条消息生成 Agent 归属、执行模式和子任务拆分，结构化会话状态作为路由上下文参与判断。LLM 不可用时的降级优先级为：附件和明确意图规则、未完成工作流、Embedding 语义匹配、关键词和上一轮 Agent，最终无法判断时交给 Knowledge Agent 澄清。`embedding_only` 仅用于纯向量路由测试，不建议作为生产默认值。

Embedding 主要理解当前输入的语义；结构化状态负责补充跨轮任务事实。两者分工可以在延续 Dataset 加样等流程的同时，避免旧的 Dataset 或 Training 状态错误接管一个新的知识问题。

#### 2.4.4 Token 预算与摘要策略

- 历史上下文默认预算为 6000 Token，优先保留最近 12 条消息原文。
- 超出近期窗口的消息按增量方式并入摘要，摘要最多保留 1200 Token；不会在每一轮重新总结整段历史。
- 单项工具结果进入历史上下文前最多保留 1600 个字符，并执行字段脱敏和集合限长。
- 上下文按 Token 预算裁剪，不使用固定“只看最近 20 条”之类的消息数量硬截断。
- `context_tokens` 是后端对本轮已组装历史上下文的本地估算，用于观察预算；`model_usage` 和最终记录的 `tokens_used` 来自模型返回的真实用量元数据。兼容模型不返回用量时，真实用量字段保持为空，不用估算值代替账单数据。

#### 2.4.5 RAG、长期记忆与实时状态的边界

RAG、长期记忆和业务数据库解决的是三类不同问题：

- 知识库和故障案例保存可复用的操作说明与已确认经验。检索前会结合当前任务状态改写含有“这个”“刚才”等指代的问题，检索后执行相似度阈值过滤、相邻片段去重和单来源数量限制。
- 长期记忆只保存经营者明确要求记住的稳定偏好、稳定事实、输出格式和工作习惯，并提供用户隔离、相似内容去重/覆盖以及增删改查能力。
- 实时价格、数据集状态、训练进度、模型状态和待确认操作必须通过对应领域工具查询数据库，不能从 RAG、长期记忆或早期摘要中推断。

密码、API Key、Token、确认令牌、服务器文件路径等敏感信息不会进入结构化任务状态；密码、密钥、Token、实时价格和临时任务状态也禁止写入长期记忆。页面交接、确认、取消或失败发生在其他 API 时，下一轮会先从数据库权威记录重新校准状态，避免继续使用已经失效的工作流。

### 2.5 技术栈

| 层级 | 技术 |
| --- | --- |
| 前端 | Vue 3、Vite 8、Element Plus、Pinia、Axios、ECharts、Vitest |
| 后端 | FastAPI、SQLAlchemy 2、Alembic、Pydantic 2 |
| 训练与推理 | Ultralytics YOLOv11（含 ByteTrack 跟踪）、PyTorch、OpenCV、Pillow、imageio-ffmpeg |
| 智能体 | LangChain、LangGraph、DeepSeek OpenAI-compatible API、DashScope `text-embedding-v4` |
| 向量检索 | 本地 Chroma（Cosine）：模糊路由、知识库、故障案例、长期记忆 |
| 数据与基础设施 | PostgreSQL 15、Pgvector、Redis 7、MinIO、Docker Compose |

## 3. 项目目录

```text
agent-platform/
├── backend/
│   ├── alembic/                  # 数据库迁移
│   ├── app/
│   │   ├── agent/                # DeepSeek Detection Agent
│   │   ├── api/                  # FastAPI 路由
│   │   ├── config/               # 环境配置
│   │   ├── core/                 # 日志、鉴权和异常处理
│   │   ├── database/             # SQLAlchemy 会话
│   │   ├── entity/               # ORM 与 Pydantic 模型
│   │   ├── services/             # 检测、数据集、模型和业务服务
│   │   ├── storage/              # Redis 进度与 MinIO 客户端
│   │   └── training/             # YOLO 训练、转换和拆分工具
│   ├── dataset_versions/         # 托管数据集版本，默认被 Git 忽略
│   ├── datasets/                 # 本地原始/测试数据集，默认被 Git 忽略
│   ├── knowledge_base/           # 可版本管理的业务知识源文档
│   ├── fault_case_base/          # 可版本管理的已确认故障案例
│   ├── runs/                     # 训练、检测和评估产物，默认被 Git 忽略
│   ├── tests/                    # Pytest 测试
│   ├── tools/                    # 场景、价格和数据集辅助脚本
│   ├── best.pt                   # 兼容正式模型，不提交 Git
│   ├── main.py                   # FastAPI 入口
│   └── requirements.txt
├── frontend/
│   ├── src/api/                  # API 客户端
│   ├── src/components/           # 通用、布局和检测框编辑组件
│   ├── src/stores/               # Pinia 状态
│   ├── src/views/                # 页面
│   ├── tests/                    # Vitest 测试
│   ├── package.json
│   └── vite.config.js
├── .runtime/                     # 上传、暂存和日志等运行时文件
├── docker-compose.yml            # PostgreSQL、Redis、MinIO
└── README.md
```

数据集、模型权重、训练输出、检测输出、`.env`、日志和商品元数据 JSON 都属于运行数据，不随 Git 仓库分发。

## 4. 数据模型与状态

| 模型 | 作用 |
| --- | --- |
| `DetectionScene` | 隔离场景的类别、数据集、训练任务和默认模型 |
| `DatasetVersion` | 记录数据集路径、父版本、状态、计数、内容指纹和校验结果 |
| `Product` | 保存稳定商品身份、名称和条码 |
| `DatasetClassMapping` | 保存某数据集版本内 `class_index` 到稳定商品的映射 |
| `DatasetImage` / `DatasetAnnotation` | 数据集图片与检测框索引 |
| `TrainingTask` / `TrainingMetric` | 保存训练配置、进度和逐 epoch 指标 |
| `ModelVersion` | 关联权重文件、训练任务和数据集版本，并标记场景默认模型 |
| `ProductPrice` | 保存商品价格，优先通过 `product_id` 关联 |
| `DetectionTask` / `DetectionResult` | 保存检测历史与结果 |
| `MockPaymentOrder` | 保存模拟支付订单和状态 |

数据集版本状态：

- `draft`：可修改，只允许派生草稿执行商品增删。
- `pending_train`：已校验并冻结，等待训练，可设为当前或作为派生源。
- `training`：已有训练任务正在运行，数据集内容仍保持冻结。
- `published`：已经产生可用的活动模型，可用于检测、计价或继续派生。
- `archived`：历史冻结版本，不能设为当前，但可追溯或导入离线训练结果。

训练状态包括 `pending`、`running`、`completed`、`failed`、`cancelled`。数据集列表会汇总为未训练、排队中、训练中、已训练或失败。
