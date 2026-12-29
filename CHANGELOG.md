# 变更记录

本项目按阶段交付（P0–P7c）。各阶段的设计与实施计划见 [docs/superpowers/](docs/superpowers)，能力的详细语义见 [docs/reference.md](docs/reference.md)。

## 未发布

- fix: 图重试语义收敛到 `resolve_graph_input`——检查点已跑完时复用最终状态，不再用新输入重跑（避免上一轮 `pending_evidence` 残留与重复消耗 token）；chat 与告警分析两条链路共用
- feat: `POST /v1/incidents/{id}/analyze?force=true` 强制重跑，解除「待人工确认无人处理 / 分析任务失败」后的 `analyzing` 状态死锁
- docs: README 重写为精简版（问题 → 架构 → 关键设计决策 → 实测数据 → 已知局限），完整参考迁移至 `docs/reference.md`，阶段清单迁移至本文件；负载回放脚本改述为正确性基线

## 阶段交付

| 阶段 | 内容 | 状态 |
|---|---|---|
| P0 | 工程基座、统一模型、Fake/File 日志源、API/CLI、迁移、可观测性 | ✅ 完成 |
| P1 | LangGraph 编排、检查点、Arq Worker、SSE、预算守卫、LLM 双协议路由、日志工具 | ✅ 完成 |
| P2 | 告警 Webhook、去重/风暴抑制、事故生命周期、通知与审计 | ✅ 完成 |
| P3a | 结构化代码情报：服务目录、连接器、tree-sitter 索引、FTS 检索、堆栈解析、代码工具 | ✅ 完成 |
| P3b | 向量检索（pgvector + 本地 embedding + RRF 混合检索 + reranker） | ✅ 完成 |
| P4 | 代码感知根因：并行日志/代码取证、证据合并、假设与 Critic 验证、人工中断、告警分析闭环 | ✅ 完成 |
| P5 | 评测与加固：30 条 golden 评测/CI 门禁、反馈闭环、指标、红队与故障注入、负载回放 | ✅ 完成 |
| P6 | 生产上线：Docker 镜像、Kustomize 清单、迁移 Job、备份恢复、灰度回滚、值班/容量/SLO 手册 | ✅ 完成 |
| P7a | Web 控制台（`/console/`）、IM 机器人（generic/slack）、Loki 与 ClickHouse 日志源 | ✅ 完成 |
| P7b | Rust/C# 符号与堆栈、ES/OpenSearch 日志源、向量化 runbook/case memory 与 knowledge_analyst | ✅ 完成 |
| P7c | PHP/Ruby 符号与堆栈、Runbook 管理 API、反馈闭环写回 case memory、多 Agent 协作优化 | ✅ 完成 |
