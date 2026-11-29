# 文件信息：R03 应用级任务操作的公共行为测试。
# 用途：验证明确输入透传、一次执行、取消传播与单页结果查询。
# 边界：具体会话替身只证明机械协议；不证明模型理解、真实取消或资产质量。
"""通过公共入口测试任务服务，不启动原生运行时或收费服务。"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
import unittest
from unittest.mock import AsyncMock

from vet3d.infrastructure.codex_app_server import (
    AppServerRequestOutcomeUnknown,
    CodexSession,
    TurnMessages,
)
from vet3d.tasks import TaskInput, inspect_task_result, run_task


class TaskServiceTests(unittest.IsolatedAsyncioTestCase):
    """在真实临时文件上验证具体会话的应用调用边界。"""

    def setUp(self) -> None:
        """装配具有真实工作目录的具体会话机械替身。"""
        self.temporary = TemporaryDirectory(prefix="vet3d-task-service-")
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.native = AsyncMock(spec=CodexSession)
        self.native.working_directory = self.work
        self.session = cast(CodexSession, self.native)

    async def test_explicit_input_reaches_one_native_execution(self) -> None:
        """原文、来源、实际图片和明确交付要求经格式化后交给一次执行。"""
        image = self.work / "input.png"
        image.write_bytes(b"mechanical-image-input-without-decoding")
        output = self.work / "deliverable.glb"
        output.write_bytes(b"already-existing-file")
        task = TaskInput(
            "保持现有比例。\n检查左侧外观。",
            images=(image,),
            deliverables=("deliverable.glb",),
            source="领域评估事实：左侧存在凹陷",
        )
        native_result: dict[str, Any] = {"thread_id": "thread-a", "turn_id": "turn-a", "status": "completed"}
        self.native.execute.return_value = native_result
        observed = await run_task(task, self.session, create=False, timeout_seconds=12.5)

        self.native.execute.assert_awaited_once()
        arguments = self.native.execute.await_args.kwargs
        self.assertFalse(arguments["create"])
        self.assertEqual(arguments["timeout_seconds"], 12.5)
        self.assertIs(arguments["images"], task.images)
        self.assertIn(task.instructions, arguments["prompt"])
        self.assertIn(task.source, arguments["prompt"])
        self.assertIn("明确交付要求", arguments["prompt"])
        self.assertIn("deliverable.glb", arguments["prompt"])
        self.assertIs(observed.native_result, native_result)
        self.assertEqual(len(observed.candidates), 1)
        self.assertTrue(observed.candidates[0].readable)
        self.assertEqual(observed.candidates[0].size_bytes, len(b"already-existing-file"))
        self.native.query.assert_not_awaited()

    async def test_native_completion_preserves_missing_deliverable_fact(self) -> None:
        """原生 completed 不改变明确交付文件缺失的实际观察。"""
        self.native.execute.return_value = {"thread_id": "thread-a", "turn_id": "turn-a", "status": "completed"}
        observed = await run_task(
            TaskInput("生成约定文件", deliverables=("missing.glb",)),
            self.session, create=True, timeout_seconds=5,
        )
        self.native.execute.assert_awaited_once()
        self.assertTrue(self.native.execute.await_args.kwargs["create"])
        self.assertEqual(observed.native_result["status"], "completed")
        candidate = observed.candidates[0]
        self.assertFalse(candidate.exists)
        self.assertFalse(candidate.readable)
        self.assertIsNone(candidate.size_bytes)
        self.assertIsNotNone(candidate.error)

    async def test_unreadable_input_prevents_native_submission(self) -> None:
        """实际图片路径缺失时，在任何原生提交之前明确失败。"""
        task = TaskInput("检查照片", images=(self.work / "missing.png",))
        with self.assertRaises(ValueError):
            await run_task(task, self.session, create=True, timeout_seconds=5)
        self.native.execute.assert_not_awaited()
        self.native.query.assert_not_awaited()

    async def test_unknown_execution_error_is_propagated_without_retry(self) -> None:
        """请求受理不明的原异常直接传播，不重发或通过查询伪造成功。"""
        failure = AppServerRequestOutcomeUnknown("机械替身未取得确定回执")
        self.native.execute.side_effect = failure
        with self.assertRaises(AppServerRequestOutcomeUnknown) as caught:
            await run_task(TaskInput("检查模型"), self.session, create=True, timeout_seconds=5)
        self.assertIs(caught.exception, failure)
        self.native.execute.assert_awaited_once()
        self.native.query.assert_not_awaited()

    async def test_caller_cancellation_reaches_pending_execution_once(self) -> None:
        """调用方取消传给正在等待的具体执行，不形成下一次提交。"""
        entered = asyncio.Event()
        released = asyncio.Event()
        cancelled = asyncio.Event()

        async def pending_execution(
            *, create: bool, prompt: str, images: tuple[Path, ...], timeout_seconds: float,
        ) -> dict[str, Any]:
            """保持机械执行待定，并记录是否收到调用方取消。

            :param create: 服务透传的会话创建选择。
            :param prompt: 已格式化目标文本。
            :param images: 真实文件路径引用，不在替身中解码。
            :param timeout_seconds: 服务透传的本轮期限。
            :return: 仅在显式释放后返回的机械结果。
            :raises asyncio.CancelledError: 调用方取消到达替身。
            """
            entered.set()
            try:
                await released.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return {"status": "completed"}

        self.native.execute.side_effect = pending_execution
        running = asyncio.create_task(run_task(TaskInput("检查模型"), self.session, create=False, timeout_seconds=5))
        try:
            async with asyncio.timeout(2):
                await entered.wait()
            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await running
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        self.assertTrue(cancelled.is_set())
        self.native.execute.assert_awaited_once()
        self.native.query.assert_not_awaited()

    async def test_query_preserves_one_page_cursor_and_file_facts(self) -> None:
        """空消息页及后续游标原样保留，不自动翻页或解析文本寻找文件。"""
        (self.work / "existing.blend").write_bytes(b"current-file")
        page = TurnMessages("thread-a", "turn-a", (), "opaque-next-cursor")
        self.native.query.return_value = page
        observed = await inspect_task_result(
            self.session, "turn-a", references=("existing.blend", "missing.glb"),
            cursor="opaque-current-cursor:/?x=1",
        )
        self.native.query.assert_awaited_once_with("turn-a", cursor="opaque-current-cursor:/?x=1")
        self.assertIs(observed.reply_page, page)
        self.assertEqual(observed.reply_page.messages, ())
        self.assertEqual(observed.reply_page.next_cursor, "opaque-next-cursor")
        self.assertTrue(observed.candidates[0].readable)
        self.assertFalse(observed.candidates[1].exists)
        self.native.execute.assert_not_awaited()

    async def test_invalid_query_input_never_calls_native(self) -> None:
        """越界或重复引用以及空轮次与游标在原生查询之前失败。"""
        cases = (
            ("turn-a", ("../outside.glb",), None),
            ("turn-a", ("result.glb", "./result.glb"), None),
            (" ", (), None),
            ("turn-a", (), ""),
        )
        for turn_id, references, cursor in cases:
            with self.subTest(turn_id=turn_id, references=references, cursor=cursor):
                with self.assertRaises(ValueError):
                    await inspect_task_result(self.session, turn_id, references=references, cursor=cursor)
        self.native.query.assert_not_awaited()
        self.native.execute.assert_not_awaited()

    async def test_query_failure_is_propagated_instead_of_empty_success(self) -> None:
        """原生查询失败保留真实异常，不返回伪空页或自动重试。"""
        failure = AppServerRequestOutcomeUnknown("机械查询没有取得回执")
        self.native.query.side_effect = failure
        with self.assertRaises(AppServerRequestOutcomeUnknown) as caught:
            await inspect_task_result(self.session, "turn-a")
        self.assertIs(caught.exception, failure)
        self.native.query.assert_awaited_once_with("turn-a", cursor=None)
        self.native.execute.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
