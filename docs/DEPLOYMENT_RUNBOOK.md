# FDE 企业私有化部署与运维手册 (Deployment & Ops Runbook)

## 1. 容器化与 Kubernetes 部署
```bash
docker build -t mini-openclaw-harness:latest .
kubectl apply -f k8s/deployment.yaml
kubectl rollout status deployment/mini-openclaw-harness
```

## 2. 运行时治理与可观测接口
- **Agent 注册与发现**：`GET /api/agents/registry`、`POST /api/agents/register`、`GET /api/agents/discover?capability=...`。
- **Prompt 注入防御与权限策略**：`POST /api/prompt` 拦截注入越权指令；`GET /api/harness` 暴露 `ALLOW/ASK/DENY` 能力矩阵。
- **审计导出与评测**：`GET /api/eval`（5/5 安全治理评测）、`GET /api/audit/export`（含 Context 压缩裕度 `compaction_summary`）。
