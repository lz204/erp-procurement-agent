"""
核心 SSE 流式对话 + 中断检测 + 中断恢复 + 展示消息持久化

关键设计：
- 双模式流: stream_mode=["messages", "values"], subgraphs=True
- 输出格式: (namespace, mode, data) 三元组
- 中断检测在 messages 处理之前（values 流优先）
- display_messages 实时累积（用户消息 + 助手回复 + 工具调用）
- SSE 事件协议: token / tool_start / tool_args / tool_result / tool_end / interrupt / done
"""
import json
import os
import uuid
from typing import AsyncGenerator
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from langgraph.types import Command

from ..agent_loader import agent_loader
from ..auth import AuthUser, get_current_user, require_owner
from ...agent.request_context import (
    set_approvals,
    set_request_context,
)
from ...agent.schema import ChatRequest, ResumeRequest
from ...agent.log_utils import web_logger

router = APIRouter(prefix="/api/chat", tags=["chat"])


def sse_event(event: str, data: dict) -> str:
    """格式化 SSE 事件（严格遵循 event:/data: 协议）"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# Harness 阶段 → 前端展示文案
PHASE_LABELS = {
    "planning": "📝 规划中",
    "executing": "⚙️ 执行中",
    "reviewing": "🔍 审查中",
    "result": "📊 已完成",
    "thinking": "💭 思考中",
}


def _collect_interrupt_values(state) -> list:
    """收集 StateSnapshot（含子图）中所有挂起的中断值，去重。"""
    values: list = []
    seen_objects: set[int] = set()
    seen_values: set[str] = set()

    def add_interrupt(item) -> None:
        value = item.value if hasattr(item, "value") else item
        try:
            signature = json.dumps(
                value, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            signature = repr(value)
        if signature in seen_values:
            return
        seen_values.add(signature)
        values.append(value)

    def walk(obj, depth: int = 0) -> None:
        if obj is None or depth > 10 or id(obj) in seen_objects:
            return
        seen_objects.add(id(obj))
        for item in getattr(obj, "interrupts", None) or []:
            add_interrupt(item)
        for task in getattr(obj, "tasks", None) or []:
            for item in getattr(task, "interrupts", None) or []:
                add_interrupt(item)
            sub_state = getattr(task, "state", None)
            if sub_state is not None:
                walk(sub_state, depth + 1)

    walk(state)
    return values


async def stream_chat_response(
    message: str,
    thread_id: str,
    user_id: str,
    username: str = "",
    resume_data: dict = None,
    approvals: dict | None = None,
) -> AsyncGenerator[str, None]:
    """
    核心流式响应生成器

    双流模式（subgraphs=True 时输出为 3-tuple）：
    - (namespace, "values", data): 检测中断（interrupts 字段）
    - (namespace, "messages", data): 逐 token 输出 + 工具调用事件

    消息累积：
    - 实时将 assistant 回复追加到 display_messages
    - 流结束后持久化到 MongoDB
    """
    # P0：SSE 生成器跑在独立任务里，contextvars 不会自动从端点函数继承，
    # 这里完整重设当前用户/线程/审批令牌，避免工具层拿到空身份或丢失审批。
    if not user_id:
        raise ValueError("stream_chat_response requires an authenticated user_id")
    set_request_context(user_id=user_id, username=username, thread_id=thread_id)
    set_approvals(approvals or {})

    # P0：按用户获取 Agent（多租户隔离）
    agent = await agent_loader.get_agent(user_id, username)

    config = agent_loader.create_config(thread_id)

    # 加载已有消息（恢复场景）或初始化
    if resume_data:
        display_messages = await agent_loader.get_display_messages(
            thread_id, user_id=user_id)
        current_input = Command(resume=resume_data)
    else:
        display_messages = await agent_loader.get_display_messages(
            thread_id, user_id=user_id)
        display_messages.append({
            "id": str(uuid.uuid4()),
            "role": "user",
            "content": message,
            "timestamp": datetime.now().isoformat(),
        })
        current_input = {"messages": [{"role": "user", "content": message}]}

    # 当前助手消息累积缓冲
    assistant_content = ""
    tool_calls_buffer = []
    thinking_emitted = False
    phase = "thinking"  # 当前阶段: thinking → planning → executing → reviewing → result
    last_phase = "thinking"  # 上次已发射的阶段（去重）
    last_todos_sig = None  # 上次已发射的 todo 列表签名（去重）
    harness_trace: list = []  # Harness 阶段流转 trace（P3 可观测）

    try:
        # 发射“深度思考”事件（前端展示思考动画）
        yield sse_event("thinking", {"status": "start"})

        async for namespace, chunk_type, chunk in agent.astream(
            input=current_input,
            config=config,
            stream_mode=["messages", "values", "custom"],
            subgraphs=True,
        ):
            # ===== 中断检测 + 结构化 Harness 状态读取（必须在 messages 处理之前）=====
            if chunk_type == "values":
                if isinstance(chunk, dict):
                    # --- 结构化阶段流转（来自 HarnessPhaseMiddleware 写入的 state.phase）---
                    new_phase = chunk.get("phase")
                    if new_phase and new_phase != last_phase:
                        last_phase = new_phase
                        phase = new_phase
                        label = PHASE_LABELS.get(new_phase, new_phase)
                        harness_trace.append({
                            "type": "phase",
                            "phase": new_phase,
                            "label": label,
                            "timestamp": datetime.now().isoformat(),
                        })
                        yield sse_event("phase", {
                            "phase": new_phase,
                            "label": label,
                        })

                    # --- 结构化 todo 列表（来自 TodoListMiddleware 的 write_todos 状态）---
                    todos = chunk.get("todos")
                    if todos is not None:
                        todos_sig = json.dumps(todos, ensure_ascii=False, sort_keys=True)
                        if todos_sig != last_todos_sig:
                            last_todos_sig = todos_sig
                            plan_items = [
                                {
                                    "id": f"todo-{i}",
                                    "content": t.get("content", ""),
                                    "status": t.get("status", "pending"),
                                }
                                for i, t in enumerate(todos)
                            ]
                            if plan_items:
                                yield sse_event("todo_update", {
                                    "phase": "planning",
                                    "todos": plan_items,
                                })

                    # --- 中断检测 ---
                    # LangGraph 将待处理中断放在 state 的 __interrupt__ 键下
                    # （Interrupt 对象列表），部分版本亦暴露 interrupts 键，二者兼容读取。
                    interrupt_items = chunk.get("interrupts") or chunk.get("__interrupt__") or []
                    if interrupt_items:
                        for interrupt_item in interrupt_items:
                            interrupt_value = (
                                interrupt_item.value
                                if hasattr(interrupt_item, "value")
                                else interrupt_item
                            )
                            if isinstance(interrupt_value, dict):
                                # 判断中断类型
                                if interrupt_value.get("type") == "order_info_request":
                                    yield sse_event("interrupt", {
                                        "interrupt_type": "order_info_supplement",
                                        "missing_fields": interrupt_value.get("missing_fields", []),
                                        "message": interrupt_value.get("message", ""),
                                        "extracted_data": interrupt_value.get("current_data", {}),
                                    })
                                elif "action_requests" in interrupt_value:
                                    # interrupt_on 触发的 HITL 审批：action_requests 为动作列表，
                                    # 解包出首个动作的 name/args，供前端审批卡片以键值表展示。
                                    action_requests = interrupt_value.get("action_requests") or []
                                    first_action = (
                                        action_requests[0]
                                        if isinstance(action_requests, list) and action_requests
                                        and isinstance(action_requests[0], dict)
                                        else {}
                                    )
                                    tool_name = (
                                        interrupt_value.get("tool_name")
                                        or first_action.get("name")
                                        or first_action.get("action")
                                        or ""
                                    )
                                    order_data = (
                                        first_action.get("args")
                                        or first_action
                                        or action_requests
                                    )
                                    yield sse_event("interrupt", {
                                        "interrupt_type": "hitl_approval",
                                        "tool_name": tool_name,
                                        "tool_args": order_data,
                                        "order_data": order_data,
                                    })
                                else:
                                    # 通用中断（interrupt_on 触发的审批）
                                    yield sse_event("interrupt", {
                                        "interrupt_type": "hitl_approval",
                                        "tool_name": interrupt_value.get("tool_name", ""),
                                        "tool_args": interrupt_value.get("tool_args", interrupt_value),
                                        "order_data": interrupt_value.get("tool_args", interrupt_value),
                                    })

                        # 保存当前累积的消息
                        if assistant_content:
                            display_messages.append({
                                "id": str(uuid.uuid4()),
                                "role": "assistant",
                                "content": assistant_content,
                                "toolCalls": tool_calls_buffer,
                                "timestamp": datetime.now().isoformat(),
                            })
                        await agent_loader.save_display_messages(
                            thread_id, display_messages, user_id=user_id)
                        await agent_loader.save_harness_trace(
                            thread_id, harness_trace, user_id=user_id)
                        yield sse_event("done", {"thread_id": thread_id, "interrupted": True})
                        return
                continue

            # ===== Custom 流处理（评审器等中间件的结构化事件）=====
            if chunk_type == "custom":
                if isinstance(chunk, dict):
                    ev_type = chunk.get("type", "")
                    if ev_type == "rubric_evaluation_start":
                        # 评审器开始 grading → 进入审查阶段
                        if phase != "reviewing":
                            phase = "reviewing"
                            last_phase = "reviewing"
                            yield sse_event("phase", {"phase": "reviewing", "label": "🔍 审查中"})
                    elif ev_type == "rubric_evaluation_end":
                        # 评审器产出结构化判定 → 发射 review_result 事件
                        review_data = {
                            "verdict": chunk.get("result", ""),
                            "explanation": chunk.get("explanation", ""),
                            "criteria": chunk.get("criteria", []),
                            "iteration": chunk.get("iteration", 0),
                        }
                        harness_trace.append({
                            "type": "review",
                            **review_data,
                            "timestamp": datetime.now().isoformat(),
                        })
                        yield sse_event("review_result", review_data)
                continue

            # ===== Messages 流处理 =====
            if chunk_type == "messages":
                # chunk 格式: (message_chunk, metadata_dict)
                if isinstance(chunk, (list, tuple)) and len(chunk) >= 1:
                    token = chunk[0]
                else:
                    token = chunk

                if token is None:
                    continue

                token_type = getattr(token, "type", "")
                content = getattr(token, "content", "")
                tool_call_chunks = getattr(token, "tool_call_chunks", None)

                # AIMessage with tool_call_chunks → tool_start / tool_args
                if tool_call_chunks:
                    # 首次收到工具调用时结束 thinking 状态
                    if not thinking_emitted:
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    for tc in tool_call_chunks:
                        if isinstance(tc, dict):
                            if tc.get("name"):
                                tool_calls_buffer.append({
                                    "id": tc.get("id", str(uuid.uuid4())),
                                    "name": tc["name"],
                                    "args": "",
                                    "status": "running",
                                })
                                yield sse_event("tool_start", {
                                    "name": tc["name"],
                                    "id": tc.get("id", ""),
                                })
                            if tc.get("args"):
                                # 追加到最近的 tool_call
                                if tool_calls_buffer:
                                    tool_calls_buffer[-1]["args"] += tc["args"]
                                yield sse_event("tool_args", {"args": tc["args"]})
                    continue

                # ToolMessage → tool_result / tool_end
                if token_type == "tool":
                    # ⚠️ getattr 的默认值只在属性【不存在】时生效；
                    # 属性存在但值为 None 时仍返回 None。
                    # 部分 provider 的 ToolMessage 就是 name=None，
                    # 后续 .lower() / 字符串比较会崩，这里统一兜底。
                    tool_name = getattr(token, "name", None) or "unknown"
                    tool_content = content if isinstance(content, str) else str(content)
                    # 更新 buffer 中对应工具的状态
                    for tc in tool_calls_buffer:
                        if tc["name"] == tool_name and tc["status"] == "running":
                            tc["result"] = tool_content[:1000]
                            tc["status"] = "done"
                            break

                    # 检测 TODO 工具调用，发射任务列表更新事件
                    # ⚠️ tool_name 可能为 None（部分 provider 的 ToolMessage
                    # 不带 name 字段），直接 .lower() 会抛
                    # 'NoneType' object has no attribute 'lower'，中断整个 SSE 流。
                    _tname = (tool_name or "").lower()
                    if "todo" in _tname or "task" in _tname:
                        try:
                            # 尝试从工具参数中提取 todo 列表
                            todo_args = None
                            for tc in tool_calls_buffer:
                                if tc["name"] == tool_name and tc.get("args"):
                                    todo_args = tc["args"]
                                    break
                            if todo_args:
                                yield sse_event("todo_update", {
                                    "tool": tool_name,
                                    "args": todo_args[:2000],
                                    "result": tool_content[:500],
                                })
                        except Exception:
                            pass

                    # 工具结果截断长度：
                    #   前端展示用 2000 字符足够，避免 SSE 帧过大。
                    #   但评测模式（EVAL_MODE=1）必须返回完整内容 ——
                    #   幻觉检测用工具返回做白名单，截断会导致
                    #   "回答里引用了完整数据但白名单里没有" 的严重误报
                    #   （实测误报率 100%）。
                    _trunc = (len(tool_content)
                              if os.getenv("EVAL_MODE") == "1"
                              else 2000)
                    yield sse_event("tool_result", {
                        "name": tool_name,
                        "content": tool_content[:_trunc],
                        "truncated": _trunc < len(tool_content),
                    })
                    yield sse_event("tool_end", {
                        "id": getattr(token, "tool_call_id", ""),
                    })
                    continue

                # AIMessage 纯文本 → token 事件
                if content and isinstance(content, str) and content.strip():
                    # 首次收到 token 时结束 thinking
                    if not thinking_emitted:
                        yield sse_event("thinking", {"status": "end"})
                        thinking_emitted = True
                    assistant_content += content

                    # 判断来源（通过 namespace 元组）
                    source = "main"
                    if namespace:
                        ns_str = str(namespace)
                        if "analyst" in ns_str:
                            source = "analyst"
                        elif "order" in ns_str:
                            source = "order"
                    yield sse_event("token", {"content": content, "source": source})

        # ===== 流正常结束 =====
        if assistant_content:
            display_messages.append({
                "id": str(uuid.uuid4()),
                "role": "assistant",
                "content": assistant_content,
                "toolCalls": tool_calls_buffer if tool_calls_buffer else None,
                "timestamp": datetime.now().isoformat(),
            })

        await agent_loader.save_display_messages(
            thread_id, display_messages, user_id=user_id)
        await agent_loader.save_harness_trace(
            thread_id, harness_trace, user_id=user_id)

        # 自动生成会话标题（首条消息前20字）
        if message:
            title = message[:20] + "..." if len(message) > 20 else message
            await agent_loader.save_conversation(thread_id, user_id, title)

        # ===== 中断兜底检测 =====
        # 部分 LangGraph 版本不在 values 流块中暴露 __interrupt__，
        # 流结束后改用 aget_state().interrupts（官方 API）补发 interrupt 事件，
        # 确保前端 HITL 审批 / 信息补充卡片一定能渲染。
        stream_interrupted = False
        try:
            final_state = await agent.aget_state(config, subgraphs=True)
            pending_interrupts = _collect_interrupt_values(final_state)
            if pending_interrupts:
                stream_interrupted = True
                iv = pending_interrupts[0]
                if isinstance(iv, dict) and iv.get("type") == "order_info_request":
                    yield sse_event("interrupt", {
                        "interrupt_type": "order_info_supplement",
                        "missing_fields": iv.get("missing_fields", []),
                        "message": iv.get("message", ""),
                        "extracted_data": iv.get("current_data", {}),
                    })
                else:
                    action_requests = iv.get("action_requests") if isinstance(iv, dict) else None
                    first_action = (
                        action_requests[0]
                        if isinstance(action_requests, list) and action_requests
                        and isinstance(action_requests[0], dict)
                        else {}
                    )
                    tool_name = (
                        (iv.get("tool_name") if isinstance(iv, dict) else None)
                        or first_action.get("name")
                        or first_action.get("action")
                        or ""
                    )
                    order_data = (
                        first_action.get("args")
                        or first_action
                        or (iv if isinstance(iv, dict) else {})
                    )
                    yield sse_event("interrupt", {
                        "interrupt_type": "hitl_approval",
                        "tool_name": tool_name,
                        "tool_args": order_data,
                        "order_data": order_data,
                    })
        except Exception as ie:
            web_logger.warning(f"Interrupt fallback check failed for {thread_id}: {ie}")

        yield sse_event("done", {"thread_id": thread_id, "interrupted": stream_interrupted})

    except Exception as e:
        web_logger.error(f"Stream error for thread {thread_id}: {e}", exc_info=True)
        yield sse_event("error", {"message": f"服务内部错误: {str(e)[:200]}"})
        yield sse_event("done", {"thread_id": thread_id, "interrupted": False})


@router.post("/stream")
async def chat_stream(request: ChatRequest,
                      user: AuthUser = Depends(get_current_user)):
    """SSE 流式对话端点（需登录）。

    P0：user_id 来自认证，不信任请求体里的 user_id。
    会话归属校验：thread 已存在时必须属于当前用户。
    """
    await agent_loader.initialize()

    # P0：身份只由服务端认证决定，忽略请求体里的 user_id / username
    user_id = user.user_id
    username = user.username

    thread_id = request.thread_id or agent_loader.generate_thread_id()

    # P0：归属校验 —— 已有会话只能由所属用户访问
    owner = await agent_loader.get_thread_owner(thread_id)
    if owner is not None and owner != user_id:
        raise HTTPException(status_code=404, detail="会话不存在")
    if owner is None:
        # 首次请求立即绑定归属，不能等流结束/中断后才保存。
        title = (request.message or "").strip()[:20] or "新对话"
        claimed = await agent_loader.claim_conversation(
            thread_id, user_id, title=title)
        if not claimed:
            raise HTTPException(status_code=404, detail="会话不存在")

    # 设置请求上下文（工具层读用户/线程）
    set_request_context(user_id=user_id, username=username, thread_id=thread_id)
    set_approvals({})

    return StreamingResponse(
        stream_chat_response(
            message=request.message,
            thread_id=thread_id,
            user_id=user_id,
            username=username,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{thread_id}/resume")
async def chat_resume(thread_id: str, request: ResumeRequest,
                      user: AuthUser = Depends(get_current_user)):
    """中断恢复端点（需登录 + 归属校验）。

    P0：用户批准写操作后，由服务端签发一次性审批令牌并注入请求上下文，
    工具执行时自动带给 ERP —— 直接调 MCP/REST 拿不到令牌，会被拒绝 403。
    """
    await agent_loader.initialize()

    owner = await agent_loader.get_thread_owner(thread_id)
    require_owner(owner, user, "会话")

    set_request_context(user_id=user.user_id, username=user.username,
                        thread_id=thread_id)
    set_approvals({})

    # 审批令牌签发：从当前中断里取出被挂起的工具名
    approvals: dict[str, str] = {}
    try:
        agent = await agent_loader.get_agent(user.user_id, user.username)
        config = agent_loader.create_config(thread_id)
        state = await agent.aget_state(config, subgraphs=True)
        pending = _collect_interrupt_values(state)
        resume = request.resume or {}
        decisions = resume.get("decisions") or []
        from ...agent.config import WRITE_TOOLS
        from ...agent.tools.approval_client import issue_approval
        # 只在服务端 pending interrupt 确实是写工具时签发审批令牌；
        # 决策只能来自服务端挂起的 action_requests，不能信任请求里伪造
        # 的 tool_name / approvedBy / status。
        hitl = next(
            (iv for iv in pending
             if isinstance(iv, dict) and iv.get("action_requests")),
            None,
        )
        action_requests = (hitl.get("action_requests") or []) if hitl else []
        for idx, action in enumerate(action_requests):
            if idx >= len(decisions) or not isinstance(decisions[idx], dict):
                break
            tool_name = (
                (action.get("name") if isinstance(action, dict) else "")
                or (hitl.get("tool_name") if isinstance(hitl, dict) else "")
                or ""
            )
            decision = str(decisions[idx].get("type") or "")
            if tool_name not in WRITE_TOOLS or decision not in ("approve", "reject"):
                continue
            # 批准：登记并注入一次性令牌；拒绝：只登记审计记录，不注入令牌。
            approval_id = issue_approval(
                tool_name,
                approver=user.user_id,
                decision="approved" if decision == "approve" else "rejected",
                thread_id=thread_id,
            )
            if decision == "approve" and approval_id:
                approvals[tool_name] = approval_id
                web_logger.info(
                    f"Approval issued: tool={tool_name} approver={user.user_id}")
            elif decision == "approve":
                web_logger.warning(
                    f"Approval issue failed for {tool_name} — write will be rejected")
    except Exception as e:
        web_logger.warning(f"Approval issuance failed: {e}")

    return StreamingResponse(
        stream_chat_response(
            message="",
            thread_id=thread_id,
            user_id=user.user_id,
            username=user.username,
            resume_data=request.resume,
            approvals=approvals,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{thread_id}/state")
async def chat_state(thread_id: str,
                     user: AuthUser = Depends(get_current_user)):
    """获取 Agent 状态（需登录 + 归属校验）。"""
    await agent_loader.initialize()
    owner = await agent_loader.get_thread_owner(thread_id)
    require_owner(owner, user, "会话")

    config = agent_loader.create_config(thread_id)
    try:
        agent = await agent_loader.get_agent(user.user_id, user.username)
        state = await agent.aget_state(config)
        is_interrupted = bool(state.next) if state else False
        return {"thread_id": thread_id, "interrupted": is_interrupted}
    except Exception:
        return {"thread_id": thread_id, "interrupted": False}


@router.get("/{thread_id}/history")
async def chat_history(thread_id: str,
                       user: AuthUser = Depends(get_current_user)):
    """获取对话消息历史（需登录 + 归属校验）。"""
    owner = await agent_loader.get_thread_owner(thread_id)
    require_owner(owner, user, "会话")
    messages = await agent_loader.get_display_messages(
        thread_id, user_id=user.user_id)
    return {"thread_id": thread_id, "messages": messages}
