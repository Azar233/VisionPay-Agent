# 运维与开发参考

[返回首页](../README.md) · [演示](demos.md) · [架构](architecture.md) · [安装](setup.md) · [使用](usage.md) · [配置与 API](reference.md) · [实验](experiments.md)

## 10. 环境变量

### 10.1 应用、数据库与日志

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_NAME` | `Vision Pay` | 应用名称 |
| `APP_VERSION` | `0.1.0` | 应用版本 |
| `DEBUG` | `true` | 调试模式 |
| `DB_HOST` | `localhost` | PostgreSQL 主机 |
| `DB_PORT` | `5432` | PostgreSQL 端口 |
| `DB_NAME` | `vp_agent` | 数据库名 |
| `DB_USER` | `vp_admin` | 数据库用户 |
| `DB_PASSWORD` | `vp_admin` | 数据库密码 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `LOG_DIR` | `../.runtime/backend-logs` | 后端日志目录，相对 `backend` |
| `LOG_MAX_BYTES` | `10485760` | 单个日志文件上限 |
| `LOG_BACKUP_COUNT` | `5` | 轮转日志保留数 |
| `SQL_ECHO` | `false` | 是否输出 SQL |

### 10.2 数据集与训练

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TRAIN_OUTPUT_DIR` | `runs/train` | 训练输出目录，相对 `backend` |
| `DATASET_BASE_DIR` | `datasets` | 兼容数据集根目录 |
| `DATASET_VERSION_ROOT` | `dataset_versions` | 托管版本根目录 |
| `DATASET_STAGING_ROOT` | `../.runtime/dataset-staging` | 检测框审核暂存目录 |
| `DATASET_STAGING_TTL_SECONDS` | `3600` | 暂存图片有效期 |
| `DATASET_OPERATION_TTL_SECONDS` | `3600` | 耗时操作进度有效期 |
| `DATASET_MAX_UPLOAD_MB` | `20` | 单张新增商品图片上限 |
| `DATASET_MAX_BATCH_SIZE` | `500` | 单次新增商品图片总数上限 |
| `YOLO_CONFIG_DIR` | `.ultralytics` | Ultralytics 配置目录 |

### 10.3 检测与视频

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DETECTION_MODEL_PATH` | 空 | 未选模型版本时的兼容权重路径 |
| `DETECTION_OUTPUT_DIR` | `runs/detect` | 检测输出目录 |
| `DETECTION_UPLOAD_DIR` | `.runtime/uploads` | 检测上传暂存目录，相对 `backend` |
| `DETECTION_MAX_FILE_MB` | `20` | 单张检测图片上限 |
| `DETECTION_MAX_BATCH_SIZE` | `30` | 单次图片批量上限 |
| `DETECTION_VIDEO_MAX_FILE_MB` | `50` | 视频文件上限 |
| `MODEL_IMPORT_MAX_FILE_MB` | `1024` | 上传已有已训练模型 `best.pt` 的文件上限 |
| `VIDEO_FRAME_SAMPLE_RATE` | `5` | 视频采样帧间隔 |
| `VIDEO_MAX_KEY_FRAMES` | `50` | 视频最大关键帧数 |
| `VIDEO_TASK_TTL_SECONDS` | `3600` | 视频进度有效期 |
| `VIDEO_RESULT_DIR` | `runs/detect/video-results` | 视频完整结果目录 |
| `VIDEO_TRACKING_ENABLED` | `true` | 视频检测启用 ByteTrack 跟踪与去重计数 |
| `VIDEO_TRACKING_MAX_SECONDS` | `120` | 跟踪模式视频时长上限（秒），超出拒绝 |
| `VIDEO_TRACK_FRAME_STRIDE` | `2` | 跟踪帧步长，每 N 帧推理一次 |

### 10.4 IP Webcam

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `IP_WEBCAM_URL` | `http://10.172.52.70:8080` | 默认手机摄像头地址，前端可覆盖 |
| `CAMERA_CONFIDENCE` | `0.30` | 实时检测置信度 |
| `CAMERA_IOU` | `0.45` | 实时检测 NMS IoU |
| `CAMERA_IMAGE_SIZE` | `640` | 推理输入尺寸 |
| `CAMERA_TARGET_FPS` | `25` | 目标检测帧率 |
| `CAMERA_JPEG_QUALITY` | `62` | 输出 JPEG 质量 |
| `CAMERA_OUTPUT_MAX_WIDTH` | `960` | 前端画面最大宽度 |
| `CAMERA_READ_TIMEOUT_MS` | `2000` | MJPEG 读取超时 |
| `CAMERA_STALE_TIMEOUT_SECONDS` | `5` | 画面过期时间 |
| `CAMERA_STABILITY_MIN_HITS` | `3` | 轨迹确认最少连续命中数 |
| `CAMERA_STABILITY_MAX_MISSES` | `3` | 轨迹过期允许连续漏检数 |
| `CAMERA_STABILITY_IOU` | `0.25` | 旧帧间稳定器的匹配 IoU，改用 ByteTrack 后保留未参与匹配 |

### 10.5 Agent、认证和基础服务

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | 智能对话必需 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | OpenAI-compatible 地址 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek 模型标识 |
| `DEEPSEEK_TEMPERATURE` | `0.1` | Agent 温度 |
| `AGENT_CONTEXT_HISTORY_TOKENS` | `6000` | 每轮注入模型的会话历史 Token 预算 |
| `AGENT_CONTEXT_SUMMARY_TOKENS` | `1200` | 较早对话增量摘要的最大 Token 数 |
| `AGENT_CONTEXT_RECENT_MESSAGES` | `12` | 优先保留原文的最近消息数量 |
| `AGENT_CONTEXT_TOOL_RESULT_CHARS` | `1600` | 上下文中单项工具结果的最大字符数 |
| `RAG_MIN_SIMILARITY` | `0.45` | 业务知识和故障案例最低召回相似度 |
| `RAG_DEDUP_SIMILARITY` | `0.88` | RAG 结果内容去重阈值 |
| `RAG_ADJACENT_DEDUP_SIMILARITY` | `0.50` | 同一文档相邻切片判定为重复的相似度阈值 |
| `RAG_MAX_CHUNKS_PER_SOURCE` | `2` | 单份源文档最多返回的非相邻片段数 |
| `RAG_CANDIDATE_MULTIPLIER` | `4` | 去重前候选过召回倍数 |
| `LONG_TERM_MEMORY_MIN_SIMILARITY` | `0.55` | 长期记忆最低召回相似度 |
| `LONG_TERM_MEMORY_DEDUPE_SIMILARITY` | `0.90` | 相似记忆覆盖和合并阈值 |
| `REDIS_HOST` | `localhost` | Redis 主机 |
| `REDIS_PORT` | `6379` | Redis 端口 |
| `MINIO_ENDPOINT` | `localhost:9000` | MinIO 地址 |
| `MINIO_ACCESS_KEY` | `minioadmin` | MinIO Access Key |
| `MINIO_SECRET_KEY` | `minioadmin` | MinIO Secret Key |
| `MINIO_BUCKET` | `vp-images` | Bucket 名称 |
| `MINIO_SECURE` | `false` | 是否使用 HTTPS |
| `JWT_SECRET_KEY` | 示例值 | JWT 密钥，生产环境必须替换 |
| `JWT_ALGORITHM` | `HS256` | JWT 算法 |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `10080` | 登录令牌有效期（分钟，默认 7 天） |
| `MOCK_PAYMENT_EXPIRE_MINUTES` | `10` | 模拟支付订单有效期 |
| `ALLOWED_ORIGINS` | 本地地址列表 | 逗号分隔的 CORS 白名单 |

## 11. API 概览

除健康检查、注册登录和公开模拟支付页外，业务接口通常需要：

```http
Authorization: Bearer <JWT>
```

| 前缀 | 功能 |
| --- | --- |
| `/api/auth` | 注册、登录、当前用户 |
| `/api/user` | 资料、密码、用户与角色 |
| `/api/datasets` | 数据集版本、商品增删、检测框审核和操作进度 |
| `/api/training` | 训练、日志、指标、验证、导出和模型版本选择 |
| `/api/detection/camera` | 顾客结算端使用的 IP Webcam 实时检测 WebSocket |
| `/api/camera` | IP Webcam 配置与代理流 |
| `/api/chat` | Agent 状态、会话、附件和 SSE 对话 |
| `/api/prices` | 按数据集版本查看、更新或清除已有商品价格 |
| `/api/checkout` | 结算检测与重新计价 |
| `/api/mock-pay` | 模拟支付订单、确认、状态和历史 |
| `/api/history` | 检测任务、Agent 调用和模型生命周期统一历史 |
| `/api/dashboard` | 业务统计与分布 |
| `/api/health` | 基础与详细健康检查 |

请求字段、响应结构和可调参数以运行中的 Swagger `/docs` 为准。

## 12. 测试与构建

### 12.1 后端测试

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m pytest -q
```

测试使用独立测试配置和 fixture，覆盖认证、检测、视频、实时稳定、价格、结算、模拟支付、数据集工作区、训练和健康检查。

### 12.2 前端测试

```powershell
cd frontend
npm run test:run
```

开发时监听测试：

```powershell
npm test
```

生成覆盖率：

```powershell
npm run test:coverage
```

### 12.3 前端生产构建

```powershell
cd frontend
npm run build
npm run preview
```

构建产物位于 `frontend/dist`。生产部署需要让 Web 服务器托管该目录，并将同源 `/api` 反向代理到 FastAPI；Vue Router 使用 history 模式，未知前端路径应回退到 `index.html`。

本仓库的 `docker-compose.yml` 只启动 PostgreSQL、Redis 和 MinIO，不包含前后端生产镜像。

## 13. 集群部署与真实数据注册

仓库内 `backend/datasets` 的数据只用于本地流程验证，不代表真实训练数据。真实数据集位于集群时应遵循以下要求：

1. 数据库保存元数据和路径，不会把真实训练集复制进 PostgreSQL。
2. `source_path`、`storage_path`、`data_yaml_path` 和训练 `run_dir` 都以执行后端代码的节点视角解析。
3. 数据集目录必须通过共享文件系统或稳定挂载同时对后端和训练节点可见。
4. 当前在线训练器不直接训练 `s3://` 等远程 URI；需要先挂载为本地文件系统路径。
5. `DATASET_VERSION_ROOT`、`TRAIN_OUTPUT_DIR` 和模型权重必须放在持久化存储，不能使用随 Pod/作业销毁的临时盘。
6. 多后端实例应共享 PostgreSQL、Redis、数据集目录和模型目录；否则进度或文件存在性会不一致。
7. FastAPI 内置训练使用进程内后台线程，不适合因滚动发布而随时终止的多副本生产服务。集群训练应优先使用调度器并通过“导入离线训练结果”登记。
8. 不要移动已登记模型的原始 `best.pt`。如必须迁移，应同步更新模型注册表路径并在切换前验证文件存在。
9. 集群首次上线依次完成数据库迁移、场景创建、共享目录挂载、基线导入、校验冻结和模型选择。

当 `copy_files=true` 时，导入基线会将整个数据集复制到托管版本根目录，真实数据量较大时会产生额外存储和耗时。若共享目录本身由外部快照管理，可按运维策略选择 `copy_files=false`；系统仍会在该目录写入 `manifest.json`，因此导入时必须可写，导入后则不得再原地修改图片、标签或类别定义。

## 14. 常见问题

### 页面提示“服务器内部错误”

先访问 `/api/health/detail`，再查看 `LOG_DIR` 中的后端日志。常见原因包括数据库迁移未执行、场景不存在、已登记路径在当前机器不可见或模型文件被移动。

### 数据集版本页面无法导入本机目录

页面填写的是后端可访问路径。浏览器与后端不在同一台机器时，不能填写浏览器电脑的本地路径，必须先将数据放到后端节点或共享挂载。

### 为什么不再自动生成检测框

商品图片背景、遮挡和多商品组合差异过大，通用前景分割容易框到桌面、支架或多个商品。当前流程要求用户手工绘制每个普通矩形框；val/test 场景还必须为每个框选择已有商品。

### 只添加 train 样本后为什么无法冻结

单商品训练模式只写入 train，但冻结规则仍要求整个数据集的 train、val、test 分区都有图片和标注。请通过“val/test 结账场景”补齐验证和测试场景，或确认派生自已经具备这些分区的基线。

### 当前模型文件缺失后为什么不自动回退

显式选中的模型代表可追溯的生产选择。静默回退会让检测结果与页面显示的版本不一致，因此系统直接报错。恢复权重文件或在“模型训练”页面选择另一个存在的模型。

### 训练结果没有出现在模型版本列表

确认任务状态为 `completed`，且标准任务目录中存在 `weights/best.pt`。离线训练还需要通过“导入训练结果”登记，并选择实际使用的数据集版本。

### 检测有类别但没有价格

新版模型检查其绑定数据集的 `DatasetClassMapping` 和 `ProductPrice.product_id`；旧模型检查 `category_id = class_id + 1`。在“价目表管理”先选择检测模型绑定的数据集版本，再补齐对应商品价格并重新检测或计价。

### Redis 或 MinIO 不可用是否还能启动

Redis 不可用时耗时任务进度退回单进程内存，重启或跨实例查询会丢失；MinIO 初始化异常会被记录，但不会中止 FastAPI。PostgreSQL 不可用时核心业务无法正常工作。

## 15. 数据安全与版本控制

- 不要提交 `.env`、API Key、JWT 密钥或真实数据库密码。
- 不要提交数据集、图片、视频、训练输出、日志或模型权重。
- `backend/best.pt`、`backend/dataset_versions`、`backend/datasets`、`backend/runs` 和 `.runtime` 已被忽略。
- 不要使用 `git add -f` 强制提交真实商品数据或权重。
- 生产环境应限制数据集目录写权限、MinIO 凭据、数据库权限和 CORS 白名单。
- 数据集冻结依赖应用层约束；运维侧仍应对冻结目录和训练产物启用只读、快照或对象锁策略。

---

推荐的完整业务顺序：

```text
启动基础服务并迁移数据库
→ 创建检测场景
→ 导入基线 dataset
→ 扫描并建立稳定商品索引
→ 派生草稿
→ 添加/删除商品并审核检测框
→ 校验并冻结
→ 训练或导入集群训练结果
→ 检查 best.pt 与训练指标
→ 选择当前检测模型
→ 检测、计价与结算
```
