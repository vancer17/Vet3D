# 文件信息：原生轮次答复查询的机械契约测试。
# 用途：验证条目包装、轮次与消息阶段筛选、显式分页及失败传播。
# 边界：替身不证明原生历史、模型答复内容或业务验收，测试不启动进程。
"""通过公共查询入口验证一页答复的解析与范围，不复制原生状态。"""

import logging
from pathlib import Path
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from vet3d.infrastructure.codex_app_server import (
    AppServerClient,
    AppServerError,
    AppServerRequestOutcomeUnknown,
    TurnMessages,
    read_turn_result,
)


def _ignore_notification(message: dict[str, Any]) -> None:
    """接收未启动客户端的通知签名，本测试不会产生原生通知。

    :param message: 原生通知；查询替身不调用此消费者。
    """


def _entry(
    text: str,
    *,
    phase: str | None = "final_answer",
    turn_id: str = "requested-turn",
) -> dict[str, Any]:
    """创建符合已核查 ThreadItemEntry 包装的合成消息。

    :param text: 原生消息文本，不由查询入口改写。
    :param phase: 原生消息阶段，None 表示不能确认其阶段。
    :param turn_id: 条目所属原生轮次。
    :return: 含原生 item 和轮次身份的合成条目。
    """
    return {
        "turnId": turn_id,
        "item": {
            "type": "agentMessage", "id": "synthetic-item", "text": text,
            "phase": phase, "memoryCitation": None, "delivery": None, "questions": None,
        },
        "startedAtMs": None,
        "completedAtMs": None,
    }


class TurnQueryTests(unittest.IsolatedAsyncioTestCase):
    """验证具体客户端查询行为，不启动任何模型或运行时。"""

    def setUp(self) -> None:
        """创建未启动的具体客户端，后续仅替换其 request 方法。"""
        self.client = AppServerClient(
            ("unused-codex",), cwd=Path("/unused"), env={},
            logger=logging.Logger("synthetic-query-test"),
            on_notification=_ignore_notification,
        )

    async def test_only_requested_turn_final_answers_are_returned_in_order(self) -> None:
        """只收指定轮次明确的最终答复，不误收过程文字、未知阶段或异轮消息。"""
        request = AsyncMock(return_value={
            "data": [
                _entry("过程说明", phase="commentary"),
                _entry("部分答复", phase="partial_answer"),
                _entry("阶段未知", phase=None),
                _entry("其他轮最终答复", turn_id="another-turn"),
                _entry("第一条最终答复"),
                {"turnId": "requested-turn", "item": {
                    "type": "reasoning", "id": "reasoning-item", "summary": [], "content": [],
                }, "startedAtMs": None, "completedAtMs": None},
                _entry("第二条最终答复"),
            ],
            "nextCursor": None,
            "backwardsCursor": None,
        })
        with patch.object(self.client, "request", request):
            result = await read_turn_result(self.client, "requested-thread", "requested-turn")
        self.assertEqual(result, TurnMessages(
            "requested-thread", "requested-turn", ("第一条最终答复", "第二条最终答复"), None,
        ))
        request.assert_awaited_once_with("thread/items/list", {
            "threadId": "requested-thread", "turnId": "requested-turn",
            "limit": 50, "sortDirection": "asc",
        })

    async def test_pages_remain_explicit_even_after_a_final_message_or_empty_page(self) -> None:
        """找到最终答复或本页无答复均不吞掉游标，也不自动遍历余下历史。"""
        request = AsyncMock(side_effect=[
            {"data": [_entry("较早的最终答复")], "nextCursor": "page-two", "backwardsCursor": None},
            {"data": [_entry("仍是过程说明", phase="commentary")], "nextCursor": "page-three", "backwardsCursor": None},
            {"data": [_entry("较晚的最终答复")], "nextCursor": None, "backwardsCursor": None},
        ])
        with patch.object(self.client, "request", request):
            first = await read_turn_result(self.client, "requested-thread", "requested-turn")
            self.assertEqual(request.await_count, 1)
            self.assertEqual(first.messages, ("较早的最终答复",))
            self.assertEqual(first.next_cursor, "page-two")
            second = await read_turn_result(
                self.client, "requested-thread", "requested-turn", cursor=first.next_cursor,
            )
            self.assertEqual(request.await_count, 2)
            self.assertEqual(second.messages, ())
            self.assertEqual(second.next_cursor, "page-three")
            third = await read_turn_result(
                self.client, "requested-thread", "requested-turn", cursor=second.next_cursor,
            )
        self.assertEqual(third.messages, ("较晚的最终答复",))
        self.assertIsNone(third.next_cursor)
        self.assertEqual(request.await_args_list[1].args[1]["cursor"], "page-two")
        self.assertEqual(request.await_args_list[2].args[1]["cursor"], "page-three")

    async def test_malformed_pages_fail_instead_of_becoming_empty_complete_results(self) -> None:
        """损坏的分页或条目结构明确失败，不把缺字段解释成空结果或扫描结束。"""
        invalid_pages: list[dict[str, Any]] = [
            {"nextCursor": None},
            {"data": {}, "nextCursor": None},
            {"data": [], "nextCursor": 12},
            {"data": [], "nextCursor": ""},
            {"data": [{"type": "agentMessage", "text": "缺少entry包装"}], "nextCursor": None},
            {"data": [{"turnId": "requested-turn", "item": None}], "nextCursor": None},
            {"data": [{"turnId": "requested-turn", "item": {"type": "agentMessage", "text": 12, "phase": "final_answer"}}], "nextCursor": None},
            {"data": [{"turnId": "requested-turn", "item": {"type": "agentMessage", "text": "坏阶段", "phase": 12}}], "nextCursor": None},
        ]
        for page in invalid_pages:
            with self.subTest(page=page):
                request = AsyncMock(return_value=page)
                with patch.object(self.client, "request", request), self.assertRaises(AppServerError):
                    await read_turn_result(self.client, "requested-thread", "requested-turn")
                request.assert_awaited_once()

    async def test_optional_native_fields_do_not_promote_unknown_phase_to_final(self) -> None:
        """原生可选阶段与游标省略按空值处理，未知阶段文字不能升级为最终答复。"""
        unknown = _entry("未声明阶段的正文")
        del unknown["item"]["phase"]
        request = AsyncMock(return_value={"data": [unknown, _entry("明确的最终答复")]})
        with patch.object(self.client, "request", request):
            result = await read_turn_result(self.client, "requested-thread", "requested-turn")
        self.assertEqual(result.messages, ("明确的最终答复",))
        self.assertIsNone(result.next_cursor)

    async def test_unknown_rpc_outcome_propagates_without_retry(self) -> None:
        """原生读取未取得确定回执时保留该异常，不自动重试或伪造文本。"""
        failure = AppServerRequestOutcomeUnknown("合成读取回执不明")
        request = AsyncMock(side_effect=failure)
        with patch.object(self.client, "request", request), self.assertRaises(AppServerRequestOutcomeUnknown) as caught:
            await read_turn_result(self.client, "requested-thread", "requested-turn")
        self.assertIs(caught.exception, failure)
        request.assert_awaited_once()

    async def test_empty_identity_or_explicit_cursor_is_rejected_before_request(self) -> None:
        """缺少身份或显式空游标时不扩大查询范围，也不向原生接口发请求。"""
        for thread_id, turn_id, cursor in (
            ("", "requested-turn", None),
            ("requested-thread", "", None),
            ("requested-thread", "requested-turn", ""),
        ):
            with self.subTest(thread_id=thread_id, turn_id=turn_id, cursor=cursor):
                request = AsyncMock()
                with patch.object(self.client, "request", request), self.assertRaises(ValueError):
                    await read_turn_result(self.client, thread_id, turn_id, cursor=cursor)
                request.assert_not_awaited()
