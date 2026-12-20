# 在 Windows 上验证和部署 COP 0.4

[项目首页](../README.md) · [运行机制与数据边界](runtime.md)

## 先运行测试

在 PowerShell 中使用 Python 3.11 或更新版本、支持 `node --test` 的 Node.js 和 Git。在已克隆的仓库根目录执行以下命令。

```powershell
python -m unittest discover -s tests
node --test tests/host.test.mjs
```

这些测试不发起模型请求。没有已安装的 COP 运行时配置时，[真实回调适配测试](../tests/test_compact_return.py)会跳过。请同时查看通过、失败和跳过的数量。

## 部署前核对

> [!IMPORTANT]
> 本仓库发布 COP 插件、扩展和部署工具。安装器面向已配置的本地环境。仅克隆 COP 和两个公开组件仓库，仍缺少匹配的运行时和路由配置。没有下列依赖时，可以阅读工作流、运行离线测试，请暂缓安装。

| 依赖 | 核对内容 |
| --- | --- |
| Antigravity | AGY CLI、现有 `dsh-routing` 的授权钩子和规则、`dsh-direct` 旧入口。模式探针使用过 CLI 1.5.32 和 1.6.0 |
| DeepSeek Harness | 桌面 profile、Baton 本机桥接、`dsh-baton-host` 0.6.23 和 `codex-handoff-reply` 技能 |
| AGY 调用 Codex | `codex-orchestrator` 1.1.0 的钩子、技能和 MCP 配置（已部署时读取备份），以及匹配的 `run_server.py` |
| Codex 调用 DSH | 本机插件缓存中的 `dsh-orchestrator` 1.0.1 和匹配的协作技能 |

[安装器](../deploy.py) 要求 `run_server.py` 的 SHA-256 为 `8d18f36550c10a6d665ffc025f9d047abc18efb5a6c9a2021b4aa60e731bc43b`。[公开组件的对应文件](https://github.com/Altmight/antigravity-codex-mcp/blob/a3ce5f59aa2be67eadf32247cbd4dc52d88e8465/run_server.py)与该值不符。插件版本号相同也要核对文件。`dsh-routing` 需在本机另行提供。[宿主补丁](../baton/patch.py)还会校验原始宿主文件。预检失败时请停止，保留现有配置和校验逻辑。

```powershell
python deploy.py check
```

## 启用和回退

确认预检通过、没有活动任务，并了解配置变化后再继续。`host` 会替换桌面 profile 中的宿主文件，`install` 会改动 AGY 的规则、技能、MCP 注册和本机 Codex、DSH 的协作技能。已有匹配宿主时跳过 `host`。

```powershell
python deploy.py host
```

若 Harness 已启动，在无活动任务时只将插件页的 dsh-baton-host 关闭再打开。随后执行以下命令。

```powershell
python deploy.py probe
python deploy.py install
agy plugin validate "$HOME\.gemini\config\plugins\dsh-cop" --strict
```

安装会在 AGY 全局技能目录添加四个短命令，备份并移除常驻协作规则、协作技能注册及两个插件的 MCP 配置。原 Codex 交付队列和 Stop 钩子保留。重载插件或新开 AGY 会话后用 `/cop` 核对。安装会备份受管文件及 AGY 的原 Baton 配置项，保留其他 MCP 设置。AGY 侧通过插件内的单次凭证执行工具。技能更改在本机安装目录生效，Codex 插件缓存重建或 Baton 升级后应重新预检。探测失败时不降级到未验证宿主。源仓库中原有插件的未提交文件不参与安装。

- 终态冻结必须先人工核对项目与活动，再运行 `python deploy.py release --inspected-request <请求标识>`。仍忙、未知或取消未确认时不会解除冻结。
- 回退执行 `python deploy.py rollback`。先暂停新派发，未结束或冻结任务继续由原监听器负责。处理完毕后再执行回退。若取消回退，用 `python deploy.py resume` 恢复派发。回退不会删除事件库或宿主映射。还原后重新加载宿主与 AGY。
- 版本或文件内容出现意外变化时，安装器会保留外部改动并停止覆盖。安装清单在 `~/.gemini/cop/installation.json`。

## 已验证范围

本机离线测试覆盖并发派单、丢回包、宿主去重、抢答、重复问题、两个主会话、旧版迟到、超时、取消、项目变化、只读预检、过长回传、单等待者、重启恢复及安装回退。[跨进程测试](../tests/test_process.py) 使用真实 Python MCP 进程、Node 适配器、后台等待器与 SQLite，模拟 Harness 返回。

[按需加载测试](../tests/test_on_demand.py)覆盖默认零注入、每个版本一次指引、参数隔离、过期请求与自包含 Codex 执行器等待落盘及关闭。旧版用 AGY CLI 无模型探针验证了四条命令、同会话续用及关闭。离线覆盖冲突、回放、跨对话、过期凭证、自动答疑和直接与包装调用。已在本机检查 AGY 严格校验、会话凭证、Baton 扩展探测及无效绑定拒绝。尚未在实际 AGY 桌面对话中验证界面自动唤醒、真人抢答和模型自决效果。

AGY 负责原生 `/goal` 的持续追踪。DSH 直派仅支持普通单轮子任务，暂不支持要求 DSH 自行运行 `/goal`、显式指定模型或附加 checks。Codex 独立路径仍使用原 Baton。P1 面板和 P2 并行分组另行实施。
