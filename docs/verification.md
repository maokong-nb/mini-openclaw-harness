# MiniClaw 运行验收

本次使用 Linux x86_64、Python 3.12.14、uv 0.13.9。提交的压缩包与 [MiniClaw 上游 f1567a6](https://github.com/lyntony-dev/mini-openclaw-harness/commit/f1567a6463e4975b70ee1b35b6483ced2072dde4) 的 222 个文件一致。上游提供终端运行时、工具执行、审批、检查点与原有测试。此次复现新增两项改动。

- 修复 SOCKS 代理环境下的干净安装。应用在启动时会初始化网页工具的 HTTP 客户端，漏装 SOCKS 传输依赖会让离线示例也无法启动。通过 HTTPX 的 `socks` extra 安装依赖，并更新锁文件。
- 加强模型接口验收。每次运行时向临时 README 写入随机验证码，要求成功的 `read_file` 工具结果与最终回答都包含该码，并检查审计文件。仅回复“我已阅读”的客户端会验收失败。

## 实测结果

| 运行版本 | 通过 | 失败 | 跳过 |
| --- | ---: | ---: | ---: |
| 原始压缩包，全新安装，环境已设置 SOCKS 代理 | 474 | 42 | 1 |
| 同一版本，仅修复依赖，运行原有测试 | 516 | 0 | 1 |
| 同一版本，加上两道 HTTP 流式验收 | 518 | 0 | 1 |
| 同样修复合入包含可选 Web UI 的上游版本，安装 dev 和 web 后 | 527 | 0 | 1 |

四轮跳过的都是需要 Docker 的隔离执行测试。上游更新版额外产生一条 Starlette 测试客户端弃用提示。独立评测集 10/10 通过，覆盖脚本化流式输出和运行事件。以上数据没有调用外部付费模型。[机器可读的验收结果](verification.json)

## 复现一次完整任务

```sh
uv sync --locked --extra dev --python 3.12
uv run --locked python examples/full_agent_flow.py --fake
uv run --locked python examples/resumable_project_agent.py
uv run --locked pytest -q -rs
uv run --locked python -m miniclaw.evals.cli run tests/fixtures/evals/core.json --output ../miniclaw-eval
```

第一个示例创建三步计划，子 Agent 以只读权限读取 README。主 Agent 写出发布说明，示例审批器拒绝一次命令执行，最后将 `notes.txt` 明确应用到源目录。运行输出确认应用前源目录保持原样，并已生成审计记录。第二个示例重启会话后复用已完成的工具调用，计划继续到完成。

安装了可选 Web UI 的版本可执行 `uv sync --locked --extra dev --extra web --python 3.12` 后用 `.venv/bin/python -m pytest -q -rs` 覆盖网页接口用例。

## 复现一次流式工具调用

```sh
uv run --locked pytest -q tests/model/test_readonly_smoke.py
```

这两条用例启动本机 HTTP 服务并走真实 TCP 连接，按 SSE 格式分片返回工具名与参数。成功场景发送两次请求，第二次请求带回文件工具结果。失败场景直接返回一段声称已阅读的文本，验收程序会拒绝它。另从 wheel 安装到没有源码依赖的虚拟环境，通过 `miniclaw` 终端入口实测了同一读回过程及正常退出。

真实供应商验收可用 `uv run --locked python scripts/real_model_smoke.py`，由本机环境变量 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` 提供配置。只有这次外部调用成功后，才能记录该供应商的模型验证结果。
