# COP 工作流

[项目首页](../README.md) · [命令与模式](collaboration-modes.md) · [运行机制](runtime.md)

先看任务从哪里发起。AGY 发起时，用户在当前对话选择协作方式，AGY 保留最终验收权。直接在 Codex 发起时，Codex 自己管理任务、回答 DSH 的问题并验收。

## 从 AGY 发起

```mermaid
flowchart TD
    A["AGY 确认目标、可写范围和验收条件"] --> M{"当前对话模式"}
    M -->|默认或 /cop-off| S["AGY 独立处理"]
    M -->|/cop-dsh| D["DSH 调查或在授权内开发"]
    M -->|/cop-team| Q{"还缺关键事实吗？"}
    Q -->|是| I["AGY 直派 DSH 调查"]
    I --> C["Codex 开发和验证"]
    Q -->|否| C
    C -.->|按需下派| X["Codex 管理的 DSH 子任务"]
    X -.->|仅向 Codex 回传| C
    C -->|提交开发事件| R["新的只读 Codex 独立复核"]
    R --> V{"AGY 核对证据"}
    D --> V
    V -->|通过| OK["向用户交付"]
    V -->|证据不足或失败| B["补证、按原分工返工或说明阻塞"]
```

图中三方路径以需要改代码的任务为例。只调查时，AGY 可以收到调查简报后直接答复。开启模式只决定允许的分工。`/goal /cop-team` 可以让 AGY 追踪整个目标，DSH 仍只接收具体的单轮子任务。

### 双人协作

AGY 给 DSH 一项具体任务，写明项目、范围、需要的证据和停止条件。例如调查导出空文件时，需要找到触发条件、对应文件和复现方法。调查要求禁止写入，并比较项目前后状态。快照只能发现部分变化，强制只读场景下不能靠它提供隔离。

如果用户允许 DSH 直接修复，AGY 还要明确允许修改的路径、禁区和验证命令。结果回到发起对话的收件箱，由 AGY 验收。双人模式没有独立 Codex 复核。

### 三方协作

1. **交接需求。** AGY 按[任务单模板](https://github.com/Altmight/antigravity-codex-mcp/tree/main/plugin/codex-orchestrator/skills/codex-orchestration/templates)提供任务版本、工作区、基线、允许修改的范围、验收条件和下派权限。AGY 直派 DSH 只做调查。
2. **开发和集成。** Codex 按任务单自行实现或调用 DSH，核对改动并运行测试。DSH 把结果交给直接派单者。AGY 只收 Codex 的任务级交付，不读取其内部 DSH 会话、日志或计数。
3. **独立复核。** 开发事件先保留为 `delivered`。AGY 新开只读 Codex 会话，将 `review_of` 绑定到这次开发事件。复核者检查范围、实际改动和回归结果，不能修改、继续下派或替开发者返工。
4. **验收。** AGY 对照最初要求做决定。例如导出恢复了数据，但列顺序发生变化，仍需返工。新交付要重新绑定复核。每个任务版本最多三次尝试，含首次开发和两轮返工。

标准 v1 任务使用[精简回传](../skills/cop-return.md)。成功开发简报最多 150 字符，复核通过最多 200 字符，调查和异常最多 500 字符。优先写明失败、未执行的检查和需要决定的问题。AGY 收到事件卡后直接核验，无需再次领取。

## 从 Codex 发起

使用已启用的 [DSH Orchestrator](https://github.com/Altmight/codex-dsh-orchestrator/tree/main/plugins/dsh-orchestrator) 时，可以在 Codex 里提出这样的请求。

```text
$dsh-orchestrator 请让 DSH 查导出模块有哪些边界测试。你核实覆盖情况，列出缺失用例。不要改文件。
```

Codex 直接下派、等待、核对证据并回答用户。插件的 `PreToolUse` 钩子会为符合条件的新任务加入回传要求。DSH 按[回传技能](https://github.com/Altmight/codex-dsh-orchestrator/blob/main/dsh-skills/codex-handoff-reply/SKILL.md)报告 `DONE`、`PARTIAL` 或 `BLOCKED`，附关键位置、执行过的检查和阻塞原因。这条路径不经过 AGY 的交付队列，也不受 `/cop-off` 控制。

## 答疑、暂停与恢复

| 遇到的情况 | 下一步 |
| --- | --- |
| DSH 有疑问 | 先自行查证，再问直接派单者。已有要求能决定时由派单者回答，新增授权或真实偏好交给用户。Harness 审批由用户本人处理 |
| AGY 直派后没收到回包 | 保留原请求和参数，按原请求核对。超时不代表执行失败，不能换名重发 |
| AGY 中断后恢复 | 回原对话。DSH 直派用 `cop_status` 恢复监听、`cop_next(recover=true)` 找未处置事件。Codex 交付用 `codex_handoff_queue` 的 `status` 核对 |
| DSH 简报已收到 | 用 `cop_ack` 记录 `received`，验收、返工或留档后再记录 `accepted`、`rework` 或 `noted`。收件与验收分开 |
| 输入 `/cop-off` | 停止新派单和自动答疑、复核、返工。原任务继续，待复核交付保留。重新开启后先对账 |
| 取消结果不明或准备更换派单者 | 先确认原任务已停写，核对未决事件和改动。冻结范围内不接手写入，不自动回滚 |

更多细节见[直派技能](../skills/dsh-direct/SKILL.md)、[异常处置](../skills/operations.md)和[交接机制](runtime.md)。

## 从旧组件说明迁移

- 原来在 AGY 说“三方协作开发”时，改用 `/cop-team` 加任务。原来用 `/dsh-direct` 时，改用 `/cop-dsh`。只查看状态用 `/cop`。
- COP 按需启动 AGY 侧的工具，保留 Codex 交付队列。独立 MCP 组件展示的监控面板不会随此配置注册。不要为恢复面板而重复注册服务。
- 在 Codex 里直接使用 DSH 的方式保持独立。组件安装和开关见[同步脚本说明](https://github.com/Altmight/codex-dsh-orchestrator#安装一键同步与开关)。已有 COP 环境更新组件后，应重新做[部署预检](deployment.md)。
