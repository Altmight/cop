# COP · Antigravity、Codex 与 DeepSeek Harness 协作工作流

COP 让你在同一个 Antigravity 对话里决定谁来调查、谁能改代码、谁来验收。新对话默认由 Antigravity（AGY）独立处理。需要协作时，可以让 DeepSeek Harness（DSH）先查证，也可以让 Codex 实现，再由一个全新的只读 Codex 会话独立复核。

[完整工作流](docs/workflow.md) · [命令与模式](docs/collaboration-modes.md) · [测试与部署](docs/deployment.md) · [运行机制](docs/runtime.md) · [路线图](ROADMAP.md)

## 一次修复，分两步完成

假设导出功能偶尔生成空文件。已安装 COP 的用户可以先在 AGY 输入以下消息。

```text
/cop-dsh 找到导出空文件的触发条件，给出文件位置和最小复现步骤。不要改文件。
```

确认原因后，在同一对话中限定改动范围和验收标准。

```text
/cop-team 只改导出模块和相关测试。修复上一步的问题，保留原有列顺序。请独立复核并报告测试结果。
```

AGY 把复现步骤和约束交给 Codex。开发完成后，复核会话对照实际改动重新验证空文件问题和列顺序。AGY 根据两份结果决定验收或返工。如果复核没能运行测试，交付说明必须写清缺少的证据。

## 选一个入口

| 在哪里输入 | 命令 | 谁负责 |
| --- | --- | --- |
| AGY | `/cop` | 查看本对话模式和可用命令，不派单 |
| AGY | `/cop-dsh` | AGY 规划和验收，DSH 调查或在明确授权内开发 |
| AGY | `/cop-team` | AGY 可直派 DSH 调查，Codex 开发并按需使用 DSH，新的只读 Codex 独立复核 |
| AGY | `/cop-off` | AGY 恢复独立工作，保留在途任务和待处理结果 |
| Codex | `$dsh-orchestrator` | Codex 直接管理 DSH 并验收，不经过 AGY 队列 |

模式只对当前 AGY 对话持续生效。切换模式不会增加写入或审批权限。提及工具名、加载技能或使用旧版 `/dsh-direct` 都不会开启 COP 协作。

## 三个仓库各管什么

| 仓库 | 维护内容 |
| --- | --- |
| **本仓库 · COP** | 项目总览、跨组件工作流、[AGY 插件](plugin/)、[命令与技能](skills/)、[Baton 扩展](baton/)、[部署程序](deploy.py)和[测试](tests/) |
| [antigravity-codex-mcp](https://github.com/Altmight/antigravity-codex-mcp) | AGY 与本机 Codex 的连接、异步交付队列和独立监控界面 |
| [codex-dsh-orchestrator](https://github.com/Altmight/codex-dsh-orchestrator) | Codex 与 DSH 的协作插件、回传技能和同步脚本 |

两个组件都可以独立使用。已启用 COP 0.4 时，以这里的[分工和交接规则](docs/workflow.md)为准。旧版组件文档中的自然语言触发和全局 MCP 面板属于各自的独立配置。

## 从源码开始

> [!IMPORTANT]
> **COP 0.4.0 面向已有的 Windows 环境。** 公开组件中的 `run_server.py` 与本版安装器要求的校验值不同，部署还需要本机的 `dsh-routing` 等配置。可先运行离线测试，安装前请核对[依赖和回退方式](docs/deployment.md)。

```powershell
git clone https://github.com/Altmight/cop.git
Set-Location cop
python -m unittest discover -s tests
node --test tests/host.test.mjs
```

当前主线支持按对话切换、任务收件、中断恢复和精简回传。跨天里程碑规划、并行调查和输入框按钮尚未纳入主线。设计依据见[协作方案](PLAN.md)。
