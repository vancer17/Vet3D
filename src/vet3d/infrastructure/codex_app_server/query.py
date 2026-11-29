# 文件信息：指定原生轮次的最终答复分页查询。
# 用途：从原生条目接口提取当前页的 final_answer 文本及继续游标。
# 边界：不保存历史、不解析日志、不判断轮次终态或资产验收，也不拥有连接。
"""复用已连接客户端读取原生答复，不启动进程或装配配置。"""

from dataclasses import dataclass
from typing import Any

from .client import AppServerClient, AppServerError


_ITEM_PAGE_SIZE = 50


@dataclass(frozen=True)
class TurnMessages:
    """指定轮次在当前查询页中的最终答复文本。

    :ivar thread_id: 调用方指定的原生会话身份，不是业务任务身份。
    :ivar turn_id: 本页筛选的原生轮次身份。
    :ivar messages: 当前页中按原生顺序出现的 final_answer 文本。
    :ivar next_cursor: 非空时仍有后续条目；None 仅表示本页之后没有更多，
        不证明轮次已终结，也不表示调用方已读取此前各页。
    """

    thread_id: str
    turn_id: str
    messages: tuple[str, ...]
    next_cursor: str | None


async def read_turn_result(
    client: AppServerClient,
    thread_id: str,
    turn_id: str,
    *,
    cursor: str | None = None,
) -> TurnMessages:
    """读取一页原生条目，只返回指定轮次明确标记的最终答复。

    一次调用只请求最多五十条，调用方按返回的游标决定是否继续读取。
    空消息且游标非空仍表示尚未扫描完，不推定没有最终答复。活动轮次的
    查询只是当前原生记录的观察，执行终态仍由原生轮次接口单独提供。

    :param client: 调用方已初始化并持有的具体原生连接。
    :param thread_id: 待读取的原生会话身份。
    :param turn_id: 待读取的原生轮次身份，不省略而扩大为整个会话。
    :param cursor: 上一页返回的不透明游标；None 表示从本轮首项开始。
    :return: 当前页的最终答复文本及继续游标，不拼接或持久化历史。
    :raises ValueError: 会话、轮次或显式游标为空或不是字符串。
    :raises AppServerError: 所需原生响应结构损坏；协议调用错误直接传播。
    """
    if not isinstance(thread_id, str) or not thread_id or not isinstance(turn_id, str) or not turn_id:
        raise ValueError("原生会话和轮次身份必须是非空字符串")
    if cursor is not None and (not isinstance(cursor, str) or not cursor):
        raise ValueError("显式原生分页游标必须是非空字符串")
    params: dict[str, Any] = {
        "threadId": thread_id,
        "turnId": turn_id,
        "limit": _ITEM_PAGE_SIZE,
        "sortDirection": "asc",
    }
    if cursor is not None:
        params["cursor"] = cursor
    result = await client.request("thread/items/list", params)
    entries = result.get("data")
    if not isinstance(entries, list):
        raise AppServerError("原生条目页缺少有效 data")
    next_cursor = result.get("nextCursor")
    if next_cursor is not None and (not isinstance(next_cursor, str) or not next_cursor):
        raise AppServerError("原生条目页的继续游标格式无效")
    messages: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("turnId"), str) or not entry["turnId"]:
            raise AppServerError("原生 ThreadItemEntry 缺少有效轮次身份")
        item = entry.get("item")
        if not isinstance(item, dict) or not isinstance(item.get("type"), str) or not item["type"]:
            raise AppServerError("原生 ThreadItemEntry 缺少有效 item 类型")
        if entry["turnId"] != turn_id or item["type"] != "agentMessage":
            continue
        if not isinstance(item.get("text"), str):
            raise AppServerError("原生 agentMessage 缺少有效 text")
        phase = item.get("phase")
        if phase is not None and not isinstance(phase, str):
            raise AppServerError("原生 agentMessage 的 phase 格式无效")
        if phase == "final_answer":
            messages.append(item["text"])
    return TurnMessages(thread_id, turn_id, tuple(messages), next_cursor)
