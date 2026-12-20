"""Shared status semantics from dsh-direct wait_brief.py, independent of raw MCP."""
import json
import re


def short(value, limit=500):
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def next_action(result):
    """A task can be blocked even when the wait process exits successfully."""
    flags = set(result.get("attention", ()))
    state = result.get("state")
    if result.get("stopped_by_user") or state in {"cancelled", "interrupted"}:
        return "stop"
    if result.get("still_busy") or flags.intersection({"left_running", "unexpected_changes", "overlapping_work"}):
        return "hold_scope"
    if result.get("harness_down") or result.get("error") or state in {"unknown", "failed"}:
        return "reconcile"
    if "needs_input" in flags or "blocked" in flags or result.get("ended_because") in {"paused", "blocked"}:
        return "decision"
    if result.get("timed_out") or "continue_wait" in flags or state in {"following", "report", "running", "queued"}:
        return "wait_same"
    if flags or result.get("wait_exit", 0) != 0:
        return "inspect"
    return "verify"


def summarize(data, *, investigate=False):
    out = {key: data[key] for key in (
        "run_id", "session_id", "state", "needs_input", "timed_out", "cursor", "until", "ended_because",
        "stopped_by_user", "harness_down", "still_busy", "turn_end",
    ) if data.get(key) is not None}
    evidence = data.get("evidence") or {}
    changes = evidence.get("changes") or {}
    flags = []
    for key in ("left_running", "approvals_allowed"):
        if data.get(key):
            out[key] = len(data[key]) if isinstance(data[key], list) else True
            flags.append(key)
    if evidence.get("same_folder_runs"):
        flags.append("overlapping_work")
    if evidence.get("worktrees"):
        flags.append("check_worktree")
    if changes:
        out["changes"] = {k: len(changes.get(k, [])) for k in ("created", "modified", "deleted")}
        if changes.get("truncated"):
            flags.append("incomplete_audit")
        if investigate and any(out["changes"].values()):
            flags.append("unexpected_changes")
    elif investigate:
        flags.append("verify_baseline")
    for source in (evidence, data):
        checks = source.get("checks") or []
        failures = [i for i, c in enumerate(checks, 1)
                    if c.get("passed") is not True or c.get("skipped") or c.get("exit_code") not in (0, None)]
        if checks:
            out.setdefault("checks", []).append({"total": len(checks), "failed_or_skipped": failures[:10]})
        if failures or source.get("all_checks_passed") is False or source.get("checks_from"):
            flags.append("checks_failed_or_incomplete")
    if data.get("error"):
        out["error"] = short(data["error"], 250)
        flags.append("error")
    if data.get("question"):
        flags.append("needs_input")
        question = json.dumps(data["question"], ensure_ascii=False, separators=(",", ":"))
        out["question"] = short(question)
        if len(question) > 500:
            flags.append("read_full_question")
    if data.get("needs_input") or data.get("state") in ("waiting", "needs_input"):
        flags.append("needs_input")
    if data.get("follow_command"):
        out["follow_command"] = data["follow_command"]
        flags.append("continue_wait")
    goal = data.get("goal") or {}
    if goal.get("blocked_reason"):
        out["blocked_reason"] = short(goal["blocked_reason"], 200)
        flags.append("blocked")
    if data.get("state") not in ("completed", "goal_ended") or data.get("ended_because") in ("blocked", "paused"):
        flags.append("check_state")
    if any(data.get(k) for k in ("timed_out", "stopped_by_user", "harness_down", "still_busy")):
        flags.append("not_final")
    if data.get("card"):
        flags.append("check_card")
    rounds = data.get("rounds") or []
    text = data.get("final_text") or (rounds[-1].get("final_text") if rounds else "") or ""
    out["summary"] = short(text)
    if len(text) > 500 or not text:
        flags.append("read_result")
    if re.search(r"\b(BLOCKED|PARTIAL|FAILED|NOT_RUN|CANCELLED)\b|测试失败|未运行|发现越界", text, re.I):
        flags.append("check_findings")
    if flags:
        out["attention"] = sorted(set(flags))
    if "wait_exit" in data:
        out["wait_exit"] = data["wait_exit"]
    out["next_action"] = next_action(out)
    return out
