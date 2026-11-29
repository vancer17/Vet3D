# 文件信息：Codex app-server 具体 stdio 客户端的机械测试。
# 用途：验证回执关联、协议边界、取消与控制进程所有权。
# 边界：替身只证明机械协议，不运行模型或证明原生工具、视觉及恢复效果。

"""用真实受控子进程验证具体连接的高价值异常路径。"""

import asyncio
import logging
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from vet3d.infrastructure.codex_app_server import (
    AppServerClient,
    AppServerError,
    AppServerRequestOutcomeUnknown,
    AppServerRequestRejected,
)


class _Capture(logging.Handler):
    """保留测试内有限诊断，核对敏感协议正文未进入日志。"""

    def __init__(self) -> None:
        """准备本次测试的日志接收容器。"""
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """收集客户端已生成的诊断消息。

        :param record: 客户端送往集中日志的记录。
        """
        self.messages.append(record.getMessage())


class ClientTests(unittest.IsolatedAsyncioTestCase):
    """覆盖真实管道行为，不以替身断言模型能力。"""

    def setUp(self) -> None:
        """准备独立工作目录、轻量通知消费者及日志。"""
        self.temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.capture = _Capture()
        self.logger = logging.Logger("app-server-test", level=logging.DEBUG)
        self.logger.addHandler(self.capture)
        self.notifications: list[dict[str, Any]] = []
        self.clients: list[AppServerClient] = []

    async def asyncTearDown(self) -> None:
        """关闭本用例实际创建的控制进程，随后删除临时文件。"""
        for client in self.clients:
            await client.close()
        self.temporary.cleanup()

    def _client(self, *, scenario: str = "normal", timeout: float = 2) -> AppServerClient:
        """以明确测试程序和空业务环境装配具体客户端。

        :param scenario: 固定的机械子进程场景。
        :param timeout: 当前请求回执期限。
        :return: 尚未启动且纳入本用例清理的客户端。
        """
        client = AppServerClient(
            (sys.executable, "-I", "-B", str(Path(__file__).with_name("peer.py")), scenario),
            cwd=self.directory,
            env={"PATH": os.defpath},
            logger=self.logger,
            on_notification=self.notifications.append,
            request_timeout=timeout,
            secrets_to_hide=("SECRET_PARAMETER", "SECRET_STDERR"),
        )
        self.clients.append(client)
        return client

    async def _notification(self, method: str) -> None:
        """等待实际协议通知，避免用固定 sleep 假定对端已受理。

        :param method: 本测试对端将发出的通知名称。
        :raises TimeoutError: 有限期限内未观察到通知。
        """
        async with asyncio.timeout(2):
            while not any(item.get("method") == method for item in self.notifications):
                await asyncio.sleep(0.005)

    async def test_correlates_out_of_order_responses_and_notifications(self) -> None:
        """并发请求按原生 RPC 身份关联，通知独立交付消费者。"""
        client = self._client()
        await client.start()
        results = await asyncio.gather(
            client.request("reverse", {"value": 1}),
            client.request("reverse", {"value": 2}),
        )
        self.assertEqual(results, [{"value": 1}, {"value": 2}])
        await client.notify("initialized", {})
        await self._notification("notified")
        self.assertEqual(self.notifications[-1]["params"], {"method": "initialized"})

    async def test_preserves_frames_larger_than_probe_output_limit(self) -> None:
        """超过旧 probe 64 KiB 上限的回执和通知仍完整交付。"""
        client = self._client()
        await client.start()
        result = await client.request("large", {})
        self.assertEqual(result["text"], "x" * 100_000)
        self.assertEqual(self.notifications[-1]["params"]["text"], "图" * 70_000)

    async def test_rejected_response_preserves_code_without_sensitive_body(self) -> None:
        """明确错误回执与受理不明区分，正文和参数不进入异常日志。"""
        client = self._client()
        await client.start()
        with self.assertRaises(AppServerRequestRejected) as caught:
            await client.request("reject", {"token": "SECRET_PARAMETER"})
        self.assertEqual(caught.exception.code, -32000)
        self.assertNotIn("SECRET", str(caught.exception) + "".join(self.capture.messages))
        self.assertIn("request denied", str(caught.exception))
        self.assertEqual(await client.request("echo", {"alive": True}), {"alive": True})

    async def test_unknown_server_request_is_rejected_without_approval(self) -> None:
        """未实现的服务端授权请求收到错误，不能挂起或被默认批准。"""
        client = self._client()
        await client.start()
        result = await client.request("ask-client", {})
        self.assertEqual(result["reply"]["id"], "approval-1")
        self.assertEqual(result["reply"]["error"]["code"], -32601)
        self.assertNotIn("result", result["reply"])
        self.assertNotIn("SECRET", "".join(self.capture.messages))

    async def test_timeout_ignores_late_response_and_does_not_replay(self) -> None:
        """超时保持受理不明，迟到回执不污染后续请求。"""
        client = self._client(timeout=0.15)
        await client.start()
        with self.assertRaises(AppServerRequestOutcomeUnknown):
            await client.request("late", {})
        await self._notification("late-completed")
        self.assertEqual(await client.request("echo", {"next": True}), {"next": True})

    async def test_cancelled_request_does_not_interrupt_or_close_connection(self) -> None:
        """取消本地等待不伪装成原生轮次中断，也不让迟到回执错配。"""
        client = self._client()
        await client.start()
        pending = asyncio.create_task(client.request("hang", {}))
        await self._notification("accepted")
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertEqual(await client.request("echo", {"continue": True}), {"continue": True})

    async def test_invalid_frames_and_eof_fail_all_pending_requests(self) -> None:
        """坏帧、超大帧、非对象与 EOF 都不能伪装为成功回执。"""
        for method in ("bad-json", "oversized", "non-object", "bad-result", "partial", "eof"):
            with self.subTest(method=method):
                client = self._client()
                await client.start()
                pending = asyncio.create_task(client.request("hang", {}))
                await self._notification("accepted")
                with self.assertRaises(AppServerRequestOutcomeUnknown) as caught:
                    await client.request(method, {})
                with self.assertRaises(AppServerRequestOutcomeUnknown):
                    await pending
                with self.assertRaises(AppServerError):
                    await client.wait_closed()
                self.assertNotIn("SECRET", str(caught.exception))
                await client.close()
                self.notifications.clear()

    async def test_stderr_is_bounded_and_preserves_diagnostics_while_hiding_split_secrets(self) -> None:
        """大量无换行 stderr 被排空，保留有限原因且跨块替换已知凭证。"""
        client = self._client()
        await client.start()
        self.assertEqual(await client.request("stderr", {}), {"ok": True})
        await client.close()
        self.assertNotIn("SECRET", "".join(self.capture.messages))
        self.assertIn("startup diagnostic", "".join(self.capture.messages))
        self.assertIn("64 KiB", "".join(self.capture.messages))
        self.assertLess(len("".join(self.capture.messages).encode("utf-8")), 75_000)

    async def test_eof_after_receipt_releases_terminal_notification_waiter(self) -> None:
        """请求已经回执后断连，仍让等待原生终结通知的消费者及时失败。"""
        client = self._client()
        await client.start()
        self.assertEqual(await client.request("reply-and-exit", {}), {"accepted": True})
        async with asyncio.timeout(2):
            with self.assertRaises(AppServerError):
                await client.wait_closed()

    async def test_bad_outbound_json_fails_before_writing_and_connection_remains_usable(self) -> None:
        """无法编码的本地输入不能污染协议，也不宣称已发出。"""
        client = self._client()
        await client.start()
        with self.assertRaises(AppServerError) as caught:
            await client.request("echo", {"bad": float("nan")})
        self.assertNotIsInstance(caught.exception, AppServerRequestOutcomeUnknown)
        self.assertEqual(await client.request("echo", {}), {})

    async def test_notification_callback_failure_releases_turn_waiter(self) -> None:
        """通知消费失败能被轮次等待方观察，不能无限等待终结通知。"""
        def fail_notification(message: dict[str, Any]) -> None:
            """模拟业务通知消费者明确失败。

            :param message: 已完整接收的通知，不读取或打印正文。
            :raises OSError: 测试用的接收失败。
            """
            raise OSError("SECRET_CALLBACK_ERROR")

        client = AppServerClient(
            (sys.executable, "-I", "-B", str(Path(__file__).with_name("peer.py")), "normal"),
            cwd=self.directory,
            env={"PATH": os.defpath},
            logger=self.logger,
            on_notification=fail_notification,
        )
        self.clients.append(client)
        await client.start()
        with self.assertRaises(AppServerRequestOutcomeUnknown):
            await client.request("notify", {})
        with self.assertRaises(AppServerError) as caught:
            await client.wait_closed()
        self.assertNotIn("SECRET", str(caught.exception))

    async def test_close_fails_pending_and_escalates_only_owned_control_process(self) -> None:
        """关闭时待定请求受理不明，忽略 TERM 的自有控制进程仍有限停止。"""
        client = self._client(scenario="ignore-stop")
        await client.start()
        await self._notification("ready")
        process_id = int((self.directory / "peer.pid").read_text(encoding="utf-8"))
        pending = asyncio.create_task(client.request("hang", {}))
        await asyncio.sleep(0)
        async with asyncio.timeout(4):
            await client.close()
        with self.assertRaises(AppServerRequestOutcomeUnknown):
            await pending
        await client.wait_closed()
        with self.assertRaises(ProcessLookupError):
            os.kill(process_id, 0)

    async def test_cancellation_during_creation_does_not_lose_process(self) -> None:
        """创建交接期间重复取消，仍回收真实创建的控制进程。"""
        original = asyncio.create_subprocess_exec
        created = asyncio.Event()
        release = asyncio.Event()
        processes: list[asyncio.subprocess.Process] = []

        async def delayed_create(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            """在真实进程已创建而尚未交接时暂停，触发所有权竞争。

            :param args: 客户端传给原生创建函数的位置参数。
            :param kwargs: 客户端传给原生创建函数的关键字参数。
            :return: 已创建的真实子进程。
            """
            process = await original(*args, **kwargs)
            processes.append(process)
            created.set()
            await release.wait()
            return process

        client = self._client()
        with patch("asyncio.create_subprocess_exec", side_effect=delayed_create):
            starting = asyncio.create_task(client.start())
            await asyncio.wait_for(created.wait(), timeout=2)
            starting.cancel()
            await asyncio.sleep(0)
            starting.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await starting
        self.assertIsNotNone(processes[0].returncode)
        await client.wait_closed()

    async def test_missing_executable_is_local_failure_without_fake_success(self) -> None:
        """程序不存在时启动明确失败，关闭仍可重复调用。"""
        client = AppServerClient(
            (str(self.directory / "missing-program"),),
            cwd=self.directory,
            env={},
            logger=self.logger,
            on_notification=self.notifications.append,
        )
        self.clients.append(client)
        with self.assertRaises(AppServerError):
            await client.start()
        await client.close()


if __name__ == "__main__":
    unittest.main()
