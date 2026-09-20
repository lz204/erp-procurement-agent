"""
历史会话管理（P0：认证 + 资源归属校验）
会话列表 / 消息查询 / 会话删除
"""
from fastapi import APIRouter, Depends

from ..agent_loader import agent_loader
from ..auth import AuthUser, get_current_user, require_owner

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("")
async def list_conversations(user: AuthUser = Depends(get_current_user)):
    """获取会话列表（P0：只返回当前登录用户的会话）"""
    conversations = await agent_loader.get_conversations(user.user_id)
    return {"conversations": conversations}


@router.get("/{thread_id}/messages")
async def get_messages(thread_id: str,
                       user: AuthUser = Depends(get_current_user)):
    """获取指定会话的消息列表（P0：归属校验）"""
    owner = await agent_loader.get_thread_owner(thread_id)
    require_owner(owner, user, "会话")
    messages = await agent_loader.get_display_messages(
        thread_id, user_id=user.user_id)
    return {"thread_id": thread_id, "messages": messages}


@router.delete("/{thread_id}")
async def delete_conversation(thread_id: str,
                              user: AuthUser = Depends(get_current_user)):
    """删除会话（P0：只能删自己的会话，不存在/非本人一律 404）"""
    owner = await agent_loader.get_thread_owner(thread_id)
    require_owner(owner, user, "会话")
    await agent_loader.delete_conversation(thread_id, user_id=user.user_id)
    return {"success": True, "message": f"会话 {thread_id} 已删除"}
