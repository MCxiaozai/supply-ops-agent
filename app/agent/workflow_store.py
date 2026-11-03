"""保存、读取并按固定顺序执行用户定义的只读查询流程。"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.agent.tools import TOOL_REGISTRY, execute_read_tool, summarize_tool_result
from app.storage.database import connection_scope


def local_today() -> date:
    """使用业务时区取得当天，供相对日期规则换算。"""
    timezone_name = os.getenv("SUPPLY_TIMEZONE", "Asia/Shanghai")
    try:
        timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        timezone = ZoneInfo("Asia/Shanghai")
    return datetime.now(timezone).date()


def normalize_date_ranges(
    date_ranges: Any,
    parameter_schemas: dict[str, Any],
) -> list[dict[str, Any]]:
    """校验并规范化工具调用声明的绝对或相对日期范围。"""
    if date_ranges in (None, []):
        return []
    if not isinstance(date_ranges, list):
        raise ValueError("日期规则必须是列表")

    normalized: list[dict[str, Any]] = []
    used_parameters: set[str] = set()
    for item in date_ranges:
        if not isinstance(item, dict):
            raise ValueError("日期规则格式无效")
        start_parameter = item.get("start_parameter")
        end_parameter = item.get("end_parameter")
        mode = item.get("mode")
        if (
            not isinstance(start_parameter, str) or start_parameter not in parameter_schemas
            or not isinstance(end_parameter, str) or end_parameter not in parameter_schemas
            or start_parameter == end_parameter
        ):
            raise ValueError("日期规则引用了无效的开始或结束日期参数")
        if start_parameter in used_parameters or end_parameter in used_parameters:
            raise ValueError("同一个日期参数不能重复设置日期规则")
        if mode not in {"absolute", "relative"}:
            raise ValueError("日期规则模式必须是 absolute 或 relative")

        rule: dict[str, Any] = {
            "start_parameter": start_parameter,
            "end_parameter": end_parameter,
            "mode": mode,
        }
        used_parameters.update((start_parameter, end_parameter))
        if mode == "relative":
            days = item.get("days")
            end_offset_days = item.get("end_offset_days", 1)
            if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
                raise ValueError("相对日期天数必须是 1 到 3650 之间的整数")
            if (
                isinstance(end_offset_days, bool) or not isinstance(end_offset_days, int)
                or not 0 <= end_offset_days <= 3650
            ):
                raise ValueError("结束日偏移必须是 0 到 3650 之间的整数")
            rule["days"] = days
            rule["end_offset_days"] = end_offset_days
        normalized.append(rule)
    return normalized


def resolve_date_ranges(
    arguments: dict[str, Any],
    date_ranges: list[dict[str, Any]],
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """将相对日期窗口换算为工具使用的具体 ISO 日期。"""
    resolved = dict(arguments)
    anchor = today or local_today()
    for rule in date_ranges:
        if rule["mode"] != "relative":
            continue
        end_date = anchor - timedelta(days=rule["end_offset_days"])
        start_date = end_date - timedelta(days=rule["days"] - 1)
        resolved[rule["start_parameter"]] = start_date.isoformat()
        resolved[rule["end_parameter"]] = end_date.isoformat()
    return resolved


def _decode_workflow(row: Any) -> dict[str, Any]:
    """将数据库行转换为接口和前端共用的数据结构。"""
    workflow = dict(row)
    workflow["tool_names"] = json.loads(workflow["tool_names"])
    workflow["steps"] = json.loads(workflow.pop("steps_json", "[]"))
    # 兼容升级前创建的流程，将旧工具清单转换成空参数步骤。
    if not workflow["steps"]:
        workflow["steps"] = [
            {"tool": name, "arguments": {}}
            for name in workflow["tool_names"]
            if name in TOOL_REGISTRY
        ]
    return workflow


def list_workflows(owner_user_id: str | None = None) -> list[dict[str, Any]]:
    """按更新时间读取指定用户的流程，不混入其他人的记录。"""
    with connection_scope() as connection:
        rows = connection.execute(
            "SELECT workflow_id, name, instruction, tool_names, steps_json, "
            "source_session_id, source_message_id, created_at, updated_at "
            "FROM agent_workflows WHERE owner_user_id IS ? "
            "ORDER BY updated_at DESC, name COLLATE NOCASE",
            (owner_user_id,),
        ).fetchall()
    return [_decode_workflow(row) for row in rows]


def create_workflow_from_message(
    *, name: str, instruction: str, source_session_id: str, source_message_id: int,
    owner_user_id: str | None = None,
    allowed_tool_names: set[str] | None = None,
) -> dict[str, Any]:
    """从助手回答保存真实执行过的查询工具及其参数。"""
    workflow_id = str(uuid.uuid4())
    with connection_scope() as connection:
        source = connection.execute(
            "SELECT m.role, m.tools_used, m.steps_json FROM agent_messages m "
            "JOIN agent_sessions s ON s.session_id = m.session_id "
            "WHERE m.id = ? AND m.session_id = ? AND s.owner_user_id IS ?",
            (source_message_id, source_session_id, owner_user_id),
        ).fetchone()
        if source is None or source["role"] != "assistant":
            raise LookupError("找不到可保存的助手回答")
        recorded_steps = json.loads(source["steps_json"] or "[]")
        steps: list[dict[str, Any]] = []
        retained_step_numbers: dict[int, int] = {}
        for original_number, step in enumerate(recorded_steps, start=1):
            if not isinstance(step, dict):
                continue
            # 新版执行记录明确标记失败；保存流程时跳过失败调用，避免原样复现错误。
            if (
                step.get("ok") is False
                or step.get("tool") not in TOOL_REGISTRY
                or not isinstance(step.get("arguments", {}), dict)
            ):
                continue
            retained_step_numbers[original_number] = len(steps) + 1
            tool_name = str(step.get("tool"))
            steps.append({
                "tool": tool_name,
                "arguments": step.get("arguments", {}),
                "input_bindings": step.get("input_bindings", {}),
                "date_ranges": normalize_date_ranges(
                    step.get("date_ranges", []), TOOL_REGISTRY[tool_name]["parameters"],
                ),
            })

        # 失败步骤会被过滤，需把保留步骤中的来源序号换算成新流程序号。
        for step in steps:  #对工作流的每个步骤进行处理
            bindings = step.get("input_bindings") or {}
            if isinstance(bindings, list):
                bindings = [
                    binding for binding in bindings
                    if not isinstance(binding, dict)
                    or binding.get("from_step") in retained_step_numbers
                ]
                for binding in bindings:
                    if isinstance(binding, dict):
                        binding["from_step"] = retained_step_numbers[binding["from_step"]]
                step["input_bindings"] = bindings
            elif isinstance(bindings, dict):
                bindings = {
                    parameter: binding for parameter, binding in bindings.items()
                    if not isinstance(binding, dict)
                    or binding.get("from_step") in retained_step_numbers
                }
                for binding in bindings.values():
                    if isinstance(binding, dict):
                        binding["from_step"] = retained_step_numbers[binding["from_step"]]
                step["input_bindings"] = bindings
        if not steps:
            # 兼容旧消息记录；旧数据没有参数时仍可保存并在运行时补充。
            tool_names = json.loads(source["tools_used"])
            steps = [{"tool": tool, "arguments": {}} for tool in tool_names if tool in TOOL_REGISTRY]
        if not steps:
            raise ValueError("这条回答没有调用可复用的只读查询工具")

        if allowed_tool_names is not None and any(  #如果复用的工作流中，有未被允许的工具则拒绝
            step["tool"] not in allowed_tool_names for step in steps
        ):
            raise ValueError("当前账号不能保存包含内部业务数据的流程")
        if len(steps) > 30:
            raise ValueError("单个流程最多保存 30 个查询步骤")
        tool_names = [step["tool"] for step in steps]
        connection.execute(  #存入
            "INSERT INTO agent_workflows "
            "(workflow_id, owner_user_id, name, instruction, tool_names, steps_json, source_session_id, source_message_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                workflow_id,
                owner_user_id,
                name,
                instruction,
                json.dumps(tool_names, ensure_ascii=False),
                json.dumps(steps, ensure_ascii=False),
                source_session_id,
                source_message_id,
            ),
        )
        row = connection.execute(  #插入之后再查询返回存储信息
            "SELECT workflow_id, name, instruction, tool_names, steps_json, "
            "source_session_id, source_message_id, created_at, updated_at "
            "FROM agent_workflows WHERE workflow_id = ? AND owner_user_id IS ?",
            (workflow_id, owner_user_id),
        ).fetchone()
    return _decode_workflow(row)


def _workflow_parameter_targets(workflow: dict[str, Any]) -> dict[str, tuple[int, str]]:
    """生成可覆盖参数到具体步骤参数的映射，同名参数按步骤编号区分。"""
    occurrences: dict[str, list[int]] = {}
    for index, step in enumerate(workflow["steps"], start=1):
        spec = TOOL_REGISTRY.get(step.get("tool", ""))
        if spec is None:
            continue
        for name in spec["parameters"]:
            occurrences.setdefault(name, []).append(index)

    targets: dict[str, tuple[int, str]] = {}
    for name, step_indexes in occurrences.items():
        for index in step_indexes:
            argument_name = name if len(step_indexes) == 1 else f"step_{index}_{name}"
            targets[argument_name] = (index, name)
    return targets


def workflow_parameters(workflow: dict[str, Any]) -> dict[str, Any]:
    """为流程工具生成参数；跨步骤重名字段使用步骤前缀避免一起覆盖。"""
    properties: dict[str, Any] = {}
    for argument_name, (index, name) in _workflow_parameter_targets(workflow).items():
        spec = TOOL_REGISTRY.get(workflow["steps"][index - 1].get("tool", ""))
        if spec is None:
            continue
        schema = dict(spec["parameters"][name])
        tool_label = spec.get("description", "查询工具").split("。")[0]
        schema["description"] = (
            f"第 {index} 步（{tool_label}）的 {name} 参数；省略时沿用已保存值。"
            f"{schema.get('description', '')}"
        )
        for rule in workflow["steps"][index - 1].get("date_ranges", []):
            if rule.get("mode") != "relative":
                continue
            if name in {rule.get("start_parameter"), rule.get("end_parameter")}:
                schema["description"] = (
                    f"此日期范围已保存为滚动 {rule.get('days')} 天；省略时每次执行自动更新。"
                    "如需指定绝对日期，必须同时覆盖开始和结束日期。"
                    f"{schema.get('description', '')}"
                )
                break
        properties[argument_name] = schema
    return properties


def resolve_input_bindings(
    arguments: dict[str, Any],
    input_bindings: Any,
    prior_results: list[Any],
    parameter_schemas: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """按结构化来源映射读取前序结果，并覆盖本步骤的目标参数。"""
    resolved_arguments = dict(arguments)
    if not input_bindings:
        return resolved_arguments, {}
    if isinstance(input_bindings, list):
        bindings: dict[str, dict[str, Any]] = {}
        for item in input_bindings:
            if not isinstance(item, dict) or not isinstance(item.get("parameter"), str):
                raise ValueError("参数来源映射缺少有效的目标参数名")
            parameter = item["parameter"]
            if parameter in bindings:
                raise ValueError(f"参数 {parameter} 重复设置了来源映射")
            bindings[parameter] = {
                "from_step": item.get("from_step"), "path": item.get("path"),
            }
    elif isinstance(input_bindings, dict):
        bindings = input_bindings
    else:
        raise ValueError("参数来源映射必须是对象或列表")

    normalized: dict[str, dict[str, Any]] = {}
    for parameter, binding in bindings.items():
        if parameter not in parameter_schemas:
            raise ValueError(f"参数来源映射包含未知参数：{parameter}")
        if not isinstance(binding, dict):
            raise ValueError(f"参数 {parameter} 的来源映射格式无效")
        from_step = binding.get("from_step")
        path = binding.get("path")
        if isinstance(from_step, bool) or not isinstance(from_step, int) or not 1 <= from_step <= len(prior_results):
            raise ValueError(f"参数 {parameter} 引用了无效的前序步骤")
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"参数 {parameter} 的来源字段不能为空")
        value = _read_result_path(prior_results[from_step - 1], path)
        if value is None:
            raise ValueError(f"第 {from_step} 步结果的 {path} 为空，无法填入 {parameter}")
        resolved_arguments[parameter] = value
        normalized[parameter] = {"from_step": from_step, "path": path}
    return resolved_arguments, normalized


def _read_result_path(value: Any, path: str) -> Any:
    """只支持字典字段和数组下标的安全结果路径读取，不执行表达式。"""
    segments = re.findall(r"(?:^|\.)([A-Za-z_][A-Za-z0-9_-]*)|\[(\d+)\]", path.strip())
    rebuilt = "".join(
        (f".{name}" if name else f"[{index}]")
        for name, index in segments
    ).lstrip(".")
    if not segments or rebuilt != path.strip():
        raise ValueError(f"结果路径格式无效：{path}")
    current = value
    for name, index in segments:
        if name:
            if not isinstance(current, dict) or name not in current:
                raise ValueError(f"前序结果中找不到字段：{path}")
            current = current[name]
        else:
            if not isinstance(current, list) or int(index) >= len(current):
                raise ValueError(f"前序结果中找不到数组项：{path}")
            current = current[int(index)]
    return current


async def run_saved_workflow(
    workflow: dict[str, Any],
    arguments: dict[str, Any],
    on_tool_event: Callable[[dict[str, Any]], None] | None = None,
    *,
    auth_token: str | None = None,
    allowed_tool_names: set[str] | None = None,
) -> dict[str, Any]:
    """后端按已保存顺序重放步骤，只将已声明字段作为覆盖参数。"""
    targets = _workflow_parameter_targets(workflow)
    overrides = {key: value for key, value in arguments.items() if key in targets and value is not None}
    results: list[dict[str, Any]] = []
    executed_steps: list[dict[str, Any]] = []
    step_outputs: list[Any] = []
    for index, step in enumerate(workflow["steps"], start=1):  #对工作流里的每个步骤进行处理
        tool_name = step.get("tool", "")
        if tool_name not in TOOL_REGISTRY or (  #如果有未被允许的工具则先跳过，并记录
            allowed_tool_names is not None and tool_name not in allowed_tool_names
        ):
            error = "查询工具当前不可用"
            results.append({"step": index, "tool": tool_name, "error": error})
            step_outputs.append(None)
            continue
        step_arguments = dict(step.get("arguments") or {})  #本步骤的所有可改参数
        input_bindings = step.get("input_bindings") or {}
        date_ranges: list[dict[str, Any]] = []
        try:
            date_ranges = normalize_date_ranges(
                step.get("date_ranges", []), TOOL_REGISTRY[tool_name]["parameters"],
            )
            overridden_parameters: set[str] = set()
            for key, value in overrides.items():  #覆盖参数
                target_step, parameter = targets[key]
                if target_step == index:
                    step_arguments[parameter] = value
                    overridden_parameters.add(parameter)
            for rule in date_ranges:
                date_parameters = {rule["start_parameter"], rule["end_parameter"]}
                overridden_dates = date_parameters & overridden_parameters
                if overridden_dates and overridden_dates != date_parameters:
                    raise ValueError("覆盖工作流日期时，必须同时提供开始日期和结束日期")
                if overridden_dates:
                    # 用户明确提供完整日期范围时，本次按绝对日期执行，不应用滚动窗口。
                    rule["mode"] = "absolute"
            if isinstance(input_bindings, list):
                input_bindings = [
                    binding for binding in input_bindings
                    if isinstance(binding, dict) and binding.get("parameter") not in overridden_parameters
                ]
            elif isinstance(input_bindings, dict):
                input_bindings = {
                    parameter: binding for parameter, binding in input_bindings.items()
                    if parameter not in overridden_parameters
                }
            if input_bindings:
                step_arguments, input_bindings = resolve_input_bindings(
                    step_arguments, input_bindings, step_outputs,
                    TOOL_REGISTRY[tool_name]["parameters"],
                )
                bound_parameters = set(input_bindings)
                if any(
                    bound_parameters & {rule["start_parameter"], rule["end_parameter"]}
                    for rule in date_ranges
                ):
                    raise ValueError("日期范围不能同时使用步骤结果映射和相对日期规则")
            step_arguments = resolve_date_ranges(step_arguments, date_ranges)
        except ValueError as error:
            summary = f"失败：{error}"
            results.append({"step": index, "tool": tool_name, "error": str(error)})
            executed_steps.append({
                "tool": tool_name, "arguments": step_arguments, "input_bindings": input_bindings,
                "date_ranges": date_ranges, "ok": False,
                "summary": summary, "duration_ms": 0, "error": str(error),
            })
            step_outputs.append(None)
            if on_tool_event is not None:
                on_tool_event({"type": "tool_start", "name": tool_name, "arguments": step_arguments})
                on_tool_event({
                    "type": "tool_end", "name": tool_name, "success": False,
                    "summary": summary, "duration_ms": 0,
                })
            continue
        if on_tool_event is not None:  #更新前端的执行状态
            on_tool_event({"type": "tool_start", "name": tool_name, "arguments": step_arguments})
        started_at = time.perf_counter()
        try:
            result = await execute_read_tool(tool_name, step_arguments, auth_token)
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            summary = summarize_tool_result(result)
            results.append({"step": index, "tool": tool_name, "result": result})
            executed_steps.append({
                "tool": tool_name, "arguments": step_arguments, "input_bindings": input_bindings,
                "date_ranges": date_ranges, "ok": True,
                "summary": summary, "duration_ms": duration_ms, "result": result,
            })
            step_outputs.append(result)
            if on_tool_event is not None:
                on_tool_event({
                    "type": "tool_end", "name": tool_name, "success": True,
                    "summary": summary, "duration_ms": duration_ms,
                })
        except Exception as error:
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            summary = f"失败：{error}"
            results.append({"step": index, "tool": tool_name, "error": str(error)})
            executed_steps.append({
                "tool": tool_name, "arguments": step_arguments, "input_bindings": input_bindings, "ok": False,
                "date_ranges": date_ranges,
                "summary": summary, "duration_ms": duration_ms, "error": str(error),
            })
            step_outputs.append(None)
            if on_tool_event is not None:
                on_tool_event({
                    "type": "tool_end", "name": tool_name, "success": False,
                    "summary": summary, "duration_ms": duration_ms,
                })
    return {
        "workflow": workflow["name"],
        "instruction": workflow["instruction"],
        "overrides": overrides,
        "steps": results,
        "executed_steps": executed_steps,
        "tools_used": [step["tool"] for step in workflow["steps"] if step.get("tool") in TOOL_REGISTRY],
    }


def delete_workflow(workflow_id: str, owner_user_id: str | None = None) -> bool:
    """删除指定的用户自定义流程。"""
    with connection_scope() as connection:
        cursor = connection.execute(
            "DELETE FROM agent_workflows WHERE workflow_id = ? AND owner_user_id IS ?",
            (workflow_id, owner_user_id),
        )
    return cursor.rowcount > 0
