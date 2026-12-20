# COP 精简回传

仅用于当前 Antigravity 任务单含 `return_format: cop-mini` 的委派。保留原验收标准和权限。复核必须使用独立只读线程，核对原开发事件和快照，逐项检查实际改动、越界和回归，独立执行约定测试。禁止修改、下派、读取开发者会话或自行返工。无法验证时说明未执行项、原因及所需条件。

最终只输出一个 JSON 对象。无需代码围栏、六段报告或另附升级单。避免重复播报进度。示例为开发任务，字段按实填写。

```json
{"outcome":"COMPLETED","scope":"clean","checks":"passed","remaining_rework":2,"brief":"修复重试去重，queue.py:42。pytest -q 退出 0，18 项通过。"}
```

- outcome 取 COMPLETED、PARTIAL 或 BLOCKED。scope 取 clean、violation 或 unknown。checks 取 passed、failed、not_run 或 partial。仅全部验证通过且范围合规时报告完成。开发必填实际剩余返工次数，复核省略，程序保留原值。
- brief 为一行。优先写失败、未执行、越界、写入未停止、缺授权与阻塞，再写结论、关键定位、测试和退出码。开发成功 ≤150 字符，复核通过 ≤200，异常 ≤500。复核报告审查发现。关键证据不足以放入简报时才加 details 字符串。需决定时加 decision 字符串，写谁需解决什么。
- 程序关联任务、版本、作业、线程、复核对象和执行元数据。不要重复这些字段，不传下游记录或原始日志。
