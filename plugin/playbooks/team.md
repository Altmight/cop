# AGY＋Codex＋DSH

AGY 负责目标、权限、验收。先核对原任务和交付队列，隔离写入范围，未确认退出时冻结。缺事实只按同目录 `direct.md` 直派 DSH 调查。目标明确时读 `codex.md` 和所需阶段的参考文件。由 Codex 自行实现或按需使用 DSH，AGY 不读取下游记录。开发完成后保留 delivered，由全新、只读、禁止下派的 Codex 独立复核。关闭或切换后保留待复核，不自动答疑、返工或复核。不要绕过用户权限或启动原生团队。

协作工具通过 AGY 的 run_command 调用，CommandLine 只填一行 `#cop 工具名 JSON对象`。例如 `#cop cop_status {}`、`#cop codex_list_models {}`。按需查单个参数表，用 `#cop help {"tool":"codex_start_task"}`。JSON 中换行写成 \n。不要传 ticket，父会话由钩子绑定。派开发和独立复核均使用 codex_start_task，程序填入后台参数和精简回传协议。省略模板的旧回传格式。收到带 event_id 的事件卡后直接核对，勿重复 next 或 wait。中断时先用 `#cop codex_handoff_queue {"action":"status"}` 找回未决事件。标明是否允许下派。返回空或失败先核对，不盲重派。DSH 的 watch 照原命令执行。
