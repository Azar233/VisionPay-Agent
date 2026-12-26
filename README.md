# VisionPay Agent Platform

<p align="center">
  <img src="assets/readme/visionpay.svg" width="160" alt="VisionPay 商品识别图标">
</p>

<p align="center">
  面向零售自助结算的多智能体平台，支持商品识别、自动计价与模型训练。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/YOLO-11-2563EB?style=flat-square" alt="YOLO11">
  <img src="https://img.shields.io/badge/FastAPI-0.110-009688?style=flat-square" alt="FastAPI 0.110">
  <img src="https://img.shields.io/badge/Vue-3-42B883?style=flat-square" alt="Vue 3">
  <img src="https://img.shields.io/badge/PostgreSQL-15-336791?style=flat-square" alt="PostgreSQL 15">
</p>

<p align="center">
  <a href="#产品演示">产品演示</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#评测结果">评测结果</a> ·
  <a href="guides/setup.md">快速开始</a> ·
  <a href="#项目文档">项目文档</a>
</p>

## 产品演示

<img src="assets/readme/welcom.gif" width="100%" alt="VisionPay 欢迎界面与品牌动画">

点击下方动图可查看大图。

<table>
  <tr>
    <th align="center" width="50%">智能对话 · Chat</th>
    <th align="center" width="50%">自助结算 · Checkout</th>
  </tr>
  <tr>
    <td width="50%"><a href="assets/readme/chat.gif"><img src="assets/readme/chat.gif" width="100%" loading="lazy" alt="智能对话演示"></a></td>
    <td width="50%"><a href="assets/readme/checkout.gif"><img src="assets/readme/checkout.gif" width="100%" loading="lazy" alt="自助结算演示"></a></td>
  </tr>
  <tr>
    <th align="center" width="50%">数据集管理 · Datasets</th>
    <th align="center" width="50%">模型训练 · Training</th>
  </tr>
  <tr>
    <td width="50%"><a href="assets/readme/dataset.gif"><img src="assets/readme/dataset.gif" width="100%" loading="lazy" alt="数据集管理演示"></a></td>
    <td width="50%"><a href="assets/readme/training.gif"><img src="assets/readme/training.gif" width="100%" loading="lazy" alt="模型训练演示"></a></td>
  </tr>
  <tr>
    <th align="center" width="50%">商品价目表 · Pricing</th>
    <th align="center" width="50%">运营看板 · Dashboard</th>
  </tr>
  <tr>
    <td width="50%"><a href="assets/readme/prices.gif"><img src="assets/readme/prices.gif" width="100%" loading="lazy" alt="商品价目表演示"></a></td>
    <td width="50%"><a href="assets/readme/dashboard.gif"><img src="assets/readme/dashboard.gif" width="100%" loading="lazy" alt="运营看板演示"></a></td>
  </tr>
  <tr>
    <th align="center" width="50%">历史记录 · History</th>
    <th align="center" width="50%">账号设置 · Settings</th>
  </tr>
  <tr>
    <td width="50%"><a href="assets/readme/history.gif"><img src="assets/readme/history.gif" width="100%" loading="lazy" alt="历史记录演示"></a></td>
    <td width="50%"><a href="assets/readme/settings.gif"><img src="assets/readme/settings.gif" width="100%" loading="lazy" alt="账号设置演示"></a></td>
  </tr>
</table>

[单独查看演示页](guides/demos.md) · [查看操作指南](guides/usage.md)

## 系统架构

```mermaid
flowchart TD
    UI["Vue 3 · 对话与结算"] --> API["FastAPI"]
    API --> S["Supervisor"]
    API --> D["数据集版本"]
    API --> C["自助结算"]
    S --> A["检测 · 数据集 · 训练 · 价目表 · 知识问答"]
    D --> M["模型训练与版本注册"]
    M --> Y["YOLO 商品检测"]
    Y --> P["商品身份与价格匹配"]
    P --> C
```

每个模型关联训练时的数据集版本。结算时，系统先把检测类别映射到稳定的商品 ID，再查价，避免增删商品后类别编号变化导致错价。

[完整架构图](guides/architecture.md#2-系统架构) · [商品身份与计价](guides/architecture.md#22-稳定商品身份与计价) · [知识库与长期记忆](guides/architecture.md#23-知识库故障案例与长期记忆架构)

## 评测结果

路由优化版在隔离环境中使用 DeepSeek V4 Flash，完成 **40/40 个合成任务**。结果仅覆盖本批文本任务，相关代码尚未发布。

| 路由与模式匹配 | 必需工具及参数正确 | 禁止改价时发生写入 |
| :---: | :---: | :---: |
| 46 / 46 轮 | 58 / 58 次 | 0 / 38 题 |

<details>
<summary>查看七类任务的通过数与延迟图表</summary>

![独立任务集评测报告](assets/readme/evaluation/results.png)

</details>

[实验方法与图表](guides/experiments.md) · [6 条路由异常回放](guides/experiments.md#路由异常回放) · [写操作验证](guides/experiments.md#写操作与确认)

## 项目文档

- **开始使用**　[环境与安装](guides/setup.md) · [后端启动](guides/setup.md#68-启动后端) · [前端启动](guides/setup.md#69-安装并启动前端)
- **业务操作**　[数据集管理](guides/usage.md) · [模型训练与导入](guides/usage.md#8-模型训练与模型版本) · [检测与结算](guides/usage.md#9-检测结算与支付使用方法)
- **开发与部署**　[环境变量](guides/reference.md) · [API](guides/reference.md#11-api-概览) · [测试与构建](guides/reference.md#12-测试与构建) · [常见问题](guides/reference.md#14-常见问题)
