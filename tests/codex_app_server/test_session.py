# 文件信息：具体原生会话的单次连接所有权回归测试。
# 用途：验证同一实例的重复操作不能取得已有操作的中断与收尾职责。
# 边界：沿用真实客户端启动排他逻辑，其余机械回执不证明运行时或模型能力。
"""通过公共会话入口验证并发误用被拒绝且不取消原操作。"""

import asyncio
from collections.abc import Callable
from contextlib import redirect_stderr
import io
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch

from vet3d.infrastructure.codex_app_server import AppServerClient, AppServerError, CodexSession, session_directory


class _MechanicalClient(AppServerClient):
    """保留真实 start 的一次性规则，仅代替进程与协议外部依赖。"""

    def __init__(
        self, command: tuple[str, ...], *, cwd: Path, env: dict[str, str],
        logger: logging.Logger, on_notification: Callable[[dict[str, Any]], None],
        secrets_to_hide: tuple[str, ...],
    ) -> None:
        """创建真实客户端内部生命周期并设置可观察的机械回执条件。

        :param command: 具体会话传入的程序参数，本替身不执行。
        :param cwd: 真实临时工作目录。
        :param env: 合成原生状态目录所在的进程环境。
        :param logger: 本地测试日志。
        :param on_notification: 会话的真实原生通知消费者。
        :param secrets_to_hide: 调用方已知凭证列表，本测试为空。
        """
        super().__init__(command, cwd=cwd, env=env, logger=logger, on_notification=on_notification, secrets_to_hide=secrets_to_hide)
        self.submitted = asyncio.Event()
        self.methods: list[str] = []
        self.close_count = 0

    async def _launch(self) -> None:
        """只完成真实 start 持有的创建任务，不创建进程或读流。"""

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        """接收会话握手通知，不发送网络消息。

        :param method: 当前具体通知方法。
        :param params: 通知参数；替身不解释业务内容。
        """

    def finish(self, status: str = "completed") -> dict[str, Any]:
        """向真实消费者发出原操作的终结通知。

        :param status: 本次合成终结状态。
        :return: 通知中的同一原生轮次对象。
        """
        turn: dict[str, Any] = {"id": "owned-turn", "status": status}
        self._on_notification({"method": "turn/completed", "params": {"threadId": "owned-thread", "turn": turn}})
        return turn

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """生成本测试所需的具体回执，并记录实际提交及停止调用。

        :param method: 会话请求的原生方法。
        :param params: 实际发送的原生参数。
        :return: 合成原生回执。
        :raises AssertionError: 出现不属于此机械场景的方法。
        """
        self.methods.append(method)
        if method == "initialize":
            return {"codexHome": self._env["CODEX_HOME"], "userAgent": "mechanical-peer"}
        if method == "environment/status":
            return {"status": "ready"}
        if method == "environment/info":
            return {"cwd": self._cwd.as_uri()}
        if method == "thread/start":
            return {
                "thread": {"id": "owned-thread", "environments": params["environments"]},
                "model": "mechanical-model", "modelProvider": "deepseek", "cwd": str(self._cwd),
                "approvalPolicy": "never", "sandbox": {"type": "dangerFullAccess"},
            }
        if method == "turn/start":
            turn = {"id": "owned-turn", "status": "inProgress"}
            self._on_notification({"method": "turn/started", "params": {"threadId": "owned-thread", "turn": turn}})
            self.submitted.set()
            return {"turn": turn}
        if method == "turn/interrupt":
            self.finish("interrupted")
            return {}
        if method == "thread/backgroundTerminals/clean":
            return {}
        raise AssertionError(f"机械客户端未声明方法：{method}")

    async def close(self) -> None:
        """记录谁取得了关闭职责，不创建真实进程的替代清理系统。"""
        self.close_count += 1
        self._disconnected.set()


class SessionOwnershipTests(unittest.IsolatedAsyncioTestCase):
    """核对重复会话操作不能关闭已启动的原操作。"""

    async def test_rejected_reuse_cannot_interrupt_or_close_original_operation(self) -> None:
        """同一实例第二次查询或执行被拒绝，原轮次仍独立完成并收尾一次。"""
        with TemporaryDirectory(prefix="vet3d-session-owner-") as temporary:
            directory = Path(temporary) / "session"
            client: _MechanicalClient | None = None

            def make_client(
                command: tuple[str, ...], *, cwd: Path, env: dict[str, str],
                logger: logging.Logger, on_notification: Callable[[dict[str, Any]], None],
                secrets_to_hide: tuple[str, ...],
            ) -> _MechanicalClient:
                """在具体会话原本的装配点替换外部依赖，保留真实 start。

                :param command: 待装配的具体客户端参数。
                :param cwd: 本次工作目录。
                :param env: 合成进程环境。
                :param logger: 当前测试日志。
                :param on_notification: 会话的真实通知处理器。
                :param secrets_to_hide: 当前已知秘密，本测试为空。
                :return: 可观察的机械客户端。
                """
                nonlocal client
                client = _MechanicalClient(command, cwd=cwd, env=env, logger=logger, on_notification=on_notification, secrets_to_hide=secrets_to_hide)
                return client

            with session_directory(directory, create=True), patch("vet3d.infrastructure.codex_app_server.session.AppServerClient", side_effect=make_client), redirect_stderr(io.StringIO()):
                session = CodexSession(
                    ("unused-codex",), directory=directory,
                    environment={"CODEX_HOME": str(directory / "native")},
                    model="mechanical-model", logger=logging.Logger("session-owner-test"),
                )
                assert client is not None
                owner = asyncio.create_task(session.execute(create=True, prompt="原操作", images=(), timeout_seconds=5))
                try:
                    async with asyncio.timeout(2):
                        await client.submitted.wait()
                    with self.assertRaisesRegex(AppServerError, "不能重复启动"):
                        await session.query("owned-turn")
                    with self.assertRaisesRegex(AppServerError, "不能重复启动"):
                        await session.execute(create=False, prompt="重复操作", images=(), timeout_seconds=5)
                    self.assertFalse(owner.done())
                    self.assertNotIn("turn/interrupt", client.methods)
                    self.assertNotIn("thread/backgroundTerminals/clean", client.methods)
                    self.assertEqual(client.close_count, 0)
                    client.finish()
                    async with asyncio.timeout(2):
                        result = await owner
                finally:
                    owner.cancel()
                    await asyncio.gather(owner, return_exceptions=True)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(client.methods.count("turn/start"), 1)
                self.assertEqual(client.methods.count("thread/backgroundTerminals/clean"), 1)
                self.assertNotIn("turn/interrupt", client.methods)
                self.assertEqual(client.close_count, 1)


if __name__ == "__main__":
    unittest.main()
