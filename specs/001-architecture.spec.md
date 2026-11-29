# Spec 001: MiniClaw Harness — Zero-Framework Agent Runtime & Capability Governance

## 1. Context & Problem Statement
Off-the-shelf agent SDKs obscure execution state and grant overly broad filesystem/shell permissions, creating unacceptable risk in enterprise & AIoT operations.

## 2. Goals & Non-Goals
- **Goals**:
  - Zero-framework `AgentLoop` state machine with deterministic `ContextBuilder` token budgeting.
  - Capability-based permission engine (`filesystem`, `network`, `subprocess`, `risk_level` → `ALLOW / ASK / DENY`).
  - Workspace-copy sandbox isolation: edits never touch source until explicit `/apply`.
  - Full SSE observability, secret redaction (`Redactor`), 5-check governance eval (`/api/eval`), and sanitized audit export (`/api/audit/export`).

## 3. API Contracts
- `POST /api/prompt` & `POST /api/approvals/{request_id}` → interactive SSE approval flow.
- `GET /api/harness` → tool capability matrix & context budget limits.
- `GET /api/eval` → 5/5 safety governance checks.
- `GET /api/audit/export` → sanitized JSON bundle with `compaction_summary`.

## 4. Acceptance Criteria (CI Gate)
- `PYTHONPATH=src:scripts python -m pytest -q tests/webui/test_webui.py` must pass 100% on `ubuntu-latest`.
