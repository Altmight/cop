# AGY＋DSH

AGY 规划、核实证据和验收。调查默认只查，开发必须明确授权和限定路径。先核对在途任务和写锁，不调用其他助手。详细流程见同目录 `direct.md`，异常恢复见 `references/operations.md`。

使用 AGY 的 run_command，CommandLine 只填一行 `#cop 工具名 JSON对象`，例如 `#cop cop_status {}`。需要参数时只查目标工具，例如 `#cop help {"tool":"cop_send"}`。不要传 ticket。钩子注入后才执行，空返回或失败先核对状态，不重派。watch 照原命令执行。收到通知用 `#cop cop_next {}`，只在用户明确要求时取消。关闭后只收件、核对和取消。
