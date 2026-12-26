# 安装与启动

[返回首页](../README.md) · [演示](demos.md) · [架构](architecture.md) · [安装](setup.md) · [使用](usage.md) · [配置与 API](reference.md) · [实验](experiments.md)

## 5. 环境要求

| 工具 | 建议版本 | 说明 |
| --- | --- | --- |
| Python | 3.10 或 3.11 | 后端、训练和测试 |
| Node.js | 20.19+ 或 22.12+ | Vite 8 要求 |
| Docker Desktop / Docker Engine | 24+ | 启动基础服务 |
| Docker Compose | 2+ | 使用 `docker compose` |
| NVIDIA 驱动与 CUDA | 可选 | GPU 训练和推理；CPU 也可运行 |

下文以 Windows PowerShell 为主。Linux/macOS 只需将虚拟环境激活命令换为 `source .venv/bin/activate`，并使用对应路径格式。

## 6. 本地安装与启动

### 6.1 克隆仓库

```powershell
git clone https://github.com/Azar233/VisionPay-Agent.git
cd VisionPay-Agent
```

### 6.2 启动基础服务

```powershell
docker compose up -d postgres redis minio
docker compose ps
```

默认端口：

| 服务 | 地址 |
| --- | --- |
| PostgreSQL | `localhost:5432` |
| Redis | `localhost:6379` |
| MinIO API | `localhost:9000` |
| MinIO Console | `http://localhost:9001` |

PostgreSQL 是必需依赖。Redis 用于视频和耗时数据集操作的跨进程进度，连接失败时会降级为当前后端进程的内存缓存。MinIO 当前用于对象存储基础设施和健康检查；启动失败不会阻止 FastAPI 启动，但详细健康检查会报告异常。

### 6.3 安装后端

```powershell
conda activate agentenv
cd backend
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

如未使用 Conda，可用 `python -m venv .venv` 创建环境并执行 `.\.venv\Scripts\Activate.ps1`；后续所有 `python`、`alembic` 与 `uvicorn` 命令必须在同一个已激活环境中执行，不能与 `agentenv` 混用。

至少检查 `backend/.env`：

```env
DB_HOST=localhost
DB_PORT=5432
DB_NAME=vp_agent
DB_USER=vp_admin
DB_PASSWORD=vp_admin

JWT_SECRET_KEY=replace-with-a-long-random-secret

DETECTION_MODEL_PATH=

REDIS_HOST=localhost
REDIS_PORT=6379
MINIO_ENDPOINT=localhost:9000
MINIO_ACCESS_KEY=minioadmin
MINIO_SECRET_KEY=minioadmin
MINIO_BUCKET=vp-images

DEEPSEEK_API_KEY=sk-your-deepseek-api-key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
```

`DETECTION_MODEL_PATH` 没有兼容模型时应保持为空，避免指向不存在的占位路径。`DEEPSEEK_API_KEY` 只影响智能对话，普通检测、数据集、训练和结算功能不依赖它。数据库连接统一由 `DB_HOST`、`DB_PORT`、`DB_NAME`、`DB_USER`、`DB_PASSWORD` 组装。

知识库、故障案例、长期记忆和路由降级链中的语义候选使用阿里云百炼 `text-embedding-v4` 与本地 Chroma。生产路由首选 DeepSeek LLM 路由器，Embedding 语义候选只在降级链和 `embedding_only` 评估模式中使用：

```env
DASHSCOPE_API_KEY=你的百炼API-Key
DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_DIMENSIONS=1024
EMBEDDING_BATCH_SIZE=10
CHROMA_PERSIST_DIR=../.runtime/chroma
CHROMA_DISTANCE=cosine
RAG_CHUNK_TOKENS=400
RAG_CHUNK_OVERLAP_TOKENS=60
RAG_TOP_K=5
RAG_MIN_SIMILARITY=0.45
RAG_DEDUP_SIMILARITY=0.88
RAG_ADJACENT_DEDUP_SIMILARITY=0.50
RAG_MAX_CHUNKS_PER_SOURCE=2
RAG_CANDIDATE_MULTIPLIER=4
ROUTER_MIN_SIMILARITY=0.42
# hybrid 为生产默认；embedding_only 会跳过强意图、关键词、附件和会话上下文保护，仅用于测试。
AGENT_ROUTING_MODE=hybrid
LONG_TERM_MEMORY_TOP_K=3
LONG_TERM_MEMORY_MIN_SIMILARITY=0.55
LONG_TERM_MEMORY_DEDUPE_SIMILARITY=0.90
AGENT_CONTEXT_HISTORY_TOKENS=6000
AGENT_CONTEXT_SUMMARY_TOKENS=1200
AGENT_CONTEXT_RECENT_MESSAGES=12
AGENT_CONTEXT_TOOL_RESULT_CHARS=1600
AGENT_HANDOFF_TTL_SECONDS=86400
AGENT_CONFIRMATION_TTL_SECONDS=600
```

DashScope、Embedding、Chroma、RAG、路由和记忆参数统一从 `backend/.env` 读取；不要再通过 `setx` 单独维护同名配置。`backend/.env` 已被 Git 忽略，提交时只维护不含真实密钥的 `.env.example`。修改 `.env` 后需要重启后端。首次构建知识库时，脚本会同时写入知识库索引并预热向量路由示例：

```powershell
conda activate agentenv
cd backend
python tools/build_knowledge_index.py
```

索引构建完成后可以运行离线 RAG 基准评测：

```powershell
python tools/evaluate_rag.py
python tools/evaluate_rag.py --enforce-thresholds
python tools/evaluate_rag.py --json
```

默认命令输出逐用例来源命中情况和汇总指标；`--enforce-thresholds` 在指标未达到 `backend/evaluation/rag_cases.json` 中的门槛时返回非零退出码，适合接入 CI；`--json` 输出完整机器可读报告。评测调用真实 DashScope Embedding，因此需要先配置 `DASHSCOPE_API_KEY` 并构建本地索引。

待检索的操作文档放在 `backend/knowledge_base/`，可重复构建的已确认故障案例放在 `backend/fault_case_base/`（均支持 `.md`、`.txt`，一级子目录会成为领域标签）。新增、修改或删除文档后再次执行上述脚本；同步算法、集合职责和数据边界见 [2.3 知识库、故障案例与长期记忆架构](architecture.md#23-知识库故障案例与长期记忆架构)。Chroma 数据保存在项目根目录 `.runtime/chroma`，不会提交到 Git。DeepSeek 或 Embedding 不可用时，路由会自动沿降级链退回强意图规则、关键词、未完成工作流和会话上下文；知识库与长期记忆则返回不可用提示，不会阻塞检测、数据集、训练、价目表或结算业务。训练可以在其他机器或集群执行；管理端的 Training Agent 通过数据库任务、日志和指标进行监控，不要求当前后端机器具备 CUDA 训练环境。

除命令行脚本外，登录后还可以通过以下管理 API 构建、检查和检索知识能力：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/api/knowledge/status` | 查看 Embedding 配置、切片参数及四个 Chroma 集合的计数 |
| `POST` | `/api/knowledge/build` | 同步构建业务知识与可重复构建的故障案例索引 |
| `POST` | `/api/knowledge/search` | 检索业务知识，可指定 `session_uuid`、`domain`、`top_k` 和最低相似度，并返回重写问题 |
| `POST` | `/api/knowledge/fault-cases` | 写入人工确认的动态故障案例 |
| `POST` | `/api/knowledge/memory/search` | 按当前登录用户、类别和最低相似度检索长期记忆 |
| `POST` | `/api/knowledge/memory` | 保存长期记忆；相同内容去重，相似偏好覆盖 |
| `GET` | `/api/knowledge/memory` | 分页查看当前用户的长期记忆，可按类别过滤 |
| `GET` | `/api/knowledge/memory/{id}` | 查看当前用户的一条长期记忆 |
| `PUT` | `/api/knowledge/memory/{id}` | 修改长期记忆并合并高相似重复项 |
| `DELETE` | `/api/knowledge/memory/{id}` | 删除当前用户的一条长期记忆 |

这些接口均要求登录认证并按 `user_id` 隔离。对话内 Knowledge Agent 仍只在用户明确要求记住时调用 `remember_management_preference`；管理 API 用于经营者主动查看、维护和删除自己的长期记忆。

如需单独评估向量路由，可在 `backend/.env` 临时设置 `AGENT_ROUTING_MODE=embedding_only` 后重启后端。该模式跳过 LLM 路由以及强意图、关键词、附件、未完成工作流和会话上下文保护，最终 Agent 仅由 embedding 相似度决定；Embedding 不可用或低于阈值时安全返回 Knowledge Agent。测试结束必须改回 `AGENT_ROUTING_MODE=hybrid`。

### 6.4 执行数据库迁移

在 `backend` 目录和已激活的虚拟环境中执行：

```powershell
python -m alembic upgrade head
python -m alembic current
```

当前迁移链已经合并数据集版本和支付功能的历史分支。新环境必须执行到唯一 head；不要使用 ORM `create_all` 代替 Alembic 迁移。

### 6.5 创建检测场景

数据集、训练和模型都属于某个 `DetectionScene`。可从 YOLO `data.yaml` 读取类别：

```powershell
python tools\create_scene.py `
  --name vision_pay `
  --display-name "VisionPay 零售结算" `
  --category retail `
  --data-yaml "D:\datasets\vision_pay\data.yaml"
```

也可以直接传递类别：

```powershell
python tools\create_scene.py `
  --name demo `
  --display-name "本地演示" `
  --class-names "cola,chips,bread"
```

脚本会输出 `scene_id`，导入数据集和训练时需要使用它。再次以相同 `--name` 执行会更新场景；加 `--no-update` 可禁止更新，加 `--dry-run` 可只校验不写数据库。

### 6.6 准备兼容正式模型

如需保留仓库原有检测模型，将权重放在：

```text
backend/best.pt
```

后端发现该文件后，会为每个活动场景登记“正式版v1.0”，第一次登记时保持它为默认检测模型。它没有可恢复的数据集版本和训练参数，因此界面会显示为旧版/未绑定数据集，并使用兼容价格映射。

`DETECTION_MODEL_PATH` 只是没有已选模型版本时的兼容后备。修改模型文件或 `.env` 后应重启后端。

### 6.7 初始化旧 RPC 商品价格（可选）

旧 200 类 RPC 基线可将包含 `__raw_Chinese_name_df` 的 `instances_train2019.json` 放在项目根目录，然后执行：

```powershell
python tools\init_prices.py
```

该文件被 Git 忽略，脚本可重复执行。脚本内价格是演示价格，不代表真实市场价格。新增商品会在确认写入数据集时直接创建或更新其 `ProductPrice`，不依赖这个 JSON。

### 6.8 启动后端

```powershell
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

- API 根地址：`http://127.0.0.1:8000`
- 健康检查：`http://127.0.0.1:8000/api/health`
- 详细健康检查：`http://127.0.0.1:8000/api/health/detail`
- Swagger：`http://127.0.0.1:8000/docs`
- ReDoc：`http://127.0.0.1:8000/redoc`

登录后可在 Swagger 中授权并调用 `GET /api/knowledge/status` 验证向量能力：`embedding_configured` 应为 `true`，模型应为 `text-embedding-v4`，维度应为 `1024`，距离类型应为 `cosine`。完成首次索引后，`visionpay_knowledge`、`visionpay_fault_cases` 和 `visionpay_agent_routes` 的集合计数应大于 0；`visionpay_long_term_memory` 在尚未保存任何用户偏好时可以为 0。若接口返回 `error`，应先检查 `backend/.env`、DashScope 网络连通性和 `.runtime/chroma` 的写入权限。

### 6.9 安装并启动前端

打开另一个 PowerShell：

```powershell
cd frontend
npm install
Copy-Item .env.example .env
npm run dev
```

访问 `http://127.0.0.1:5173`。Vite 监听 `0.0.0.0:5173`，开发环境将 `/api/*` 代理到 `http://localhost:8000`。

手机扫码访问模拟支付页时，Vite 会自动选择本机局域网 IPv4。自动选择不正确时，在 `frontend/.env` 设置：

```env
VITE_CHECKOUT_PUBLIC_ORIGIN=http://192.168.1.100:5173
```

`frontend/.env.example` 中的 `VITE_API_BASE_URL`、`VITE_APP_TITLE` 和 `VITE_MINIO_URL` 当前未被前端运行代码读取；API 客户端固定使用同源 `/api`。
