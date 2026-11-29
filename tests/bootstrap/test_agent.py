# 文件信息：R02 原生 Agent 装配的机械契约测试。
# 用途：验证必要关联、原生身份、通知顺序、失败与停止传递。
# 边界：具体客户端替身不证明模型理解、图片反馈效果、进程隔离或动物质量。
"""通过公共装配入口检查有限宿主行为，不启动原生运行时或模型。"""

import asyncio
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any, Literal
import unittest
from unittest.mock import patch

from vet3d.bootstrap import (
    AgentSettings,
    agent_main,
    read_association,
    run_agent,
    session_directory,
)
from vet3d.infrastructure.codex_app_server import AppServerError


def _write_association(directory: Path) -> None:
    """写入合成的原生身份关联，供恢复边界测试使用。

    :param directory: 已通过公共入口创建的临时会话目录。
    """
    (directory / "session.json").write_text(
        json.dumps({
            "thread_id": "synthetic-thread",
            "working_directory": str(directory / "work"),
            "codex_home": str(directory / "native"),
        }),
        encoding="utf-8",
    )


class _ClientDouble:
    """仅模拟本测试使用的原生响应、通知及连接结束，不模拟模型能力。"""

    def __init__(
        self,
        turn_mode: Literal["complete", "wait", "eof", "wrong-turn", "early-wrong-turn"] = "complete",
    ) -> None:
        """建立单次连接的可观察调用和通知条件。

        :param turn_mode: 提交后立即完成、持续等待、连接失效或收到异轮通知。
        """
        self.turn_mode = turn_mode
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.notifications: list[str] = []
        self.on_notification: Callable[[dict[str, Any]], None] | None = None
        self.command: tuple[str, ...] = ()
        self.environment: dict[str, str] = {}
        self.cwd = Path("/unused")
        self.environment_status = "ready"
        self.wrong_environment_directory = False
        self.metadata_status = "idle"
        self.recent_active = False
        self.history_turns: list[dict[str, Any]] = []
        self.next_cursor: str | None = None
        self.started = False
        self.closed = False
        self.submitted = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.interrupt_received = asyncio.Event()
        self.interrupt_gate: asyncio.Event | None = None

    async def start(self) -> None:
        """记录机械连接启动，不创建子进程或网络连接。"""
        self.started = True

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        """记录客户端通知，不生成请求回执。

        :param method: 原生通知方法。
        :param params: 通知参数；替身不解释其业务含义。
        """
        self.notifications.append(method)

    def _emit_turn(
        self, method: str, status: str, turn_id: str = "synthetic-turn",
    ) -> dict[str, Any]:
        """向装配入口交付属于同一原生轮次的通知。

        :param method: 原生轮次通知方法。
        :param status: 合成的原生轮次状态，不代表业务结论。
        :param turn_id: 通知携带的原生轮次身份。
        :return: 同一通知携带的轮次对象。
        """
        turn: dict[str, Any] = {"id": turn_id, "status": status}
        assert self.on_notification is not None
        self.on_notification({
            "method": method,
            "params": {"threadId": "synthetic-thread", "turn": turn},
        })
        return turn

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """响应本轮装配实际消费的方法，未知方法直接失败。

        :param method: 原生请求方法。
        :param params: 请求参数，保留以核对身份与重发行为。
        :return: 合成的原生响应对象。
        :raises AssertionError: 装配请求了本替身未声明的方法。
        """
        self.calls.append((method, params))
        if method == "initialize":
            return {
                "userAgent": "synthetic-codex",
                "codexHome": self.environment["CODEX_HOME"],
            }
        if method == "environment/status":
            return {"status": self.environment_status}
        if method == "environment/info":
            return {
                "shell": {"name": "bash", "path": "/bin/bash"},
                "cwd": "file:///unrelated/work" if self.wrong_environment_directory else self.cwd.as_uri(),
            }
        if method in ("thread/start", "thread/resume", "thread/read"):
            return {
                "thread": {
                    "id": "synthetic-thread",
                    "status": {"type": self.metadata_status},
                    "environments": [{
                        "environmentId": "local", "cwd": str(self.cwd),
                        "runtimeWorkspaceRoots": [str(self.cwd)],
                    }] if method == "thread/start" else [],
                    "historyMode": "paginated",
                    "turns": [],
                },
                "model": "deepseek-test",
                "modelProvider": "deepseek",
                "cwd": str(self.cwd),
                "approvalPolicy": "never",
                "sandbox": {"type": "dangerFullAccess"},
            }
        if method == "thread/turns/list":
            turns = [{"id": "existing-active", "status": "inProgress"}] if self.recent_active else self.history_turns
            return {"data": turns, "nextCursor": self.next_cursor, "backwardsCursor": None}
        if method == "turn/start":
            if self.turn_mode == "early-wrong-turn":
                self._emit_turn("turn/started", "inProgress", "unrelated-turn")
                self._emit_turn("turn/completed", "completed", "unrelated-turn")
                self.submitted.set()
                return {"turn": {"id": "synthetic-turn", "status": "inProgress"}}
            turn = self._emit_turn("turn/started", "inProgress")
            self.submitted.set()
            if self.turn_mode == "complete":
                self._emit_turn("turn/completed", "completed")
            elif self.turn_mode == "eof":
                self.disconnected.set()
            elif self.turn_mode == "wrong-turn":
                asyncio.get_running_loop().call_soon(
                    self._emit_turn, "turn/completed", "completed", "unrelated-turn",
                )
            return {"turn": turn}
        if method == "turn/interrupt":
            self.interrupt_received.set()
            self._emit_turn("turn/completed", "interrupted")
            if self.interrupt_gate is not None:
                await self.interrupt_gate.wait()
            return {}
        if method == "thread/backgroundTerminals/clean":
            return {}
        raise AssertionError(f"机械替身未声明请求方法：{method}")

    async def wait_closed(self) -> None:
        """等待合成 EOF，明确把无终结通知的断连报告为失败。

        :raises RuntimeError: 测试指定连接在终结通知前失效。
        """
        await self.disconnected.wait()
        raise RuntimeError("synthetic EOF without terminal")

    async def close(self) -> None:
        """记录连接关闭，不声称任何原生工具进程已经停止。"""
        self.closed = True


class SessionDirectoryTests(unittest.TestCase):
    """通过真实临时目录与本机锁验证必要关联的使用边界。"""

    def test_create_does_not_replace_existing_session(self) -> None:
        """重复创建失败，原有关联和工作文件保持可读。"""
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "session"
            with session_directory(directory, create=True):
                _write_association(directory)
                marker = directory / "work" / "keep.txt"
                marker.write_text("保留", encoding="utf-8")
            original = (directory / "session.json").read_bytes()
            with self.assertRaises(FileExistsError), session_directory(directory, create=True):
                self.fail("已有目录不应再次创建成功")
            self.assertEqual((directory / "session.json").read_bytes(), original)
            self.assertEqual(marker.read_text(encoding="utf-8"), "保留")

    def test_moved_or_missing_environment_cannot_resume_by_identity_only(self) -> None:
        """关联移位、工作文件目录或原生状态目录丢失均不能假定恢复。"""
        for missing in ("moved", "work", "native"):
            with self.subTest(condition=missing), TemporaryDirectory() as temporary:
                directory = Path(temporary) / "session"
                with session_directory(directory, create=True):
                    _write_association(directory)
                if missing == "moved":
                    moved = directory.with_name("relocated")
                    directory.rename(moved)
                    directory = moved
                else:
                    (directory / missing).rmdir()
                with self.assertRaisesRegex(ValueError, "丢失|位置改变"):
                    read_association(directory)

    def test_session_lock_rejects_concurrent_host_and_releases(self) -> None:
        """同一会话的第二个入口不能并发使用，首个入口退出后可重新持锁。"""
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "session"
            with session_directory(directory, create=True):
                with self.assertRaisesRegex(ValueError, "已有本地宿主"), session_directory(directory, create=False):
                    self.fail("同一会话不应允许第二个持锁入口")
            with session_directory(directory, create=False) as locked:
                self.assertEqual(locked, directory)


class AgentAssemblyTests(unittest.IsolatedAsyncioTestCase):
    """用具体客户端替身验证一次用户轮次的装配及停止责任。"""

    def setUp(self) -> None:
        """创建仓库外目录、合成模型目录与不含真实秘密的测试配置。"""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "session"
        with session_directory(self.directory, create=True):
            pass
        catalog = self.root / "models.json"
        catalog.write_text(json.dumps({"models": [{
            "slug": "deepseek-test", "input_modalities": ["text", "image"],
        }]}), encoding="utf-8")
        self.settings = AgentSettings(
            codex_executable=Path(sys.executable), model_catalog=catalog, model="deepseek-test",
        )
        self.logger = logging.Logger("synthetic-agent-test")
        self.logger.addHandler(logging.NullHandler())
        self.stderr = ""

    async def _run(
        self, client: _ClientDouble, *, create: bool = True, timeout_seconds: float = 2.0,
        credential_file: Path | None = None,
        prompt: str | None = "合成目标，仅测试机械协议",
        host_environment: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """以合成密钥和指定客户端执行公共装配入口。

        :param client: 本次连接的具体机械替身。
        :param create: 新建关联或续接已有合成关联。
        :param timeout_seconds: 本轮机械等待期限。
        :param credential_file: 显式指定的合成鉴权文件；省略时使用测试环境变量。
        :param prompt: 合成目标；None 表示只查询原生记录。
        :param host_environment: 指定测试宿主环境；省略时使用合成密钥。
        :return: 装配入口返回的原生结果，不代表目标验收。
        """
        def construct(
            arguments: tuple[str, ...], *, cwd: Path, env: dict[str, str],
            logger: logging.Logger, on_notification: Callable[[dict[str, Any]], None],
            secrets_to_hide: tuple[str, ...],
        ) -> _ClientDouble:
            """捕获实际传给原生客户端的非交互装配参数。

            :param arguments: 原生进程命令行，不应包含秘密值。
            :param cwd: 实际工具工作目录。
            :param env: 仅交给原生客户端的环境。
            :param logger: 装配日志，本替身不转储其内容。
            :param on_notification: 原生通知的直接消费者。
            :param secrets_to_hide: 当前实际密钥的诊断遮蔽值，本替身不输出它。
            :return: 本次测试指定的具体客户端。
            """
            client.command = arguments
            client.cwd = cwd
            client.environment = env
            client.on_notification = on_notification
            return client

        stream = io.StringIO()
        environment = host_environment if host_environment is not None else {
            "DEEPSEEK_API_KEY": "synthetic-api-secret",
            "UNRELATED_SECRET": "unrelated-secret-not-for-native-client",
        }
        try:
            with (
                patch("vet3d.infrastructure.codex_app_server.session.AppServerClient", side_effect=construct),
                patch.dict(os.environ, environment, clear=True),
                redirect_stderr(stream),
                session_directory(self.directory, create=False),
            ):
                return await run_agent(
                    self.directory, self.settings, create=create,
                    prompt=prompt, images=(),
                    timeout_seconds=timeout_seconds, credential_file=credential_file, logger=self.logger,
                )
        finally:
            self.stderr = stream.getvalue()

    async def test_completion_before_start_reply_is_consumed(self) -> None:
        """完成通知早于提交回执时仍按同一身份返回，并保留原生关联。"""
        client = _ClientDouble()
        result = await self._run(client)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["turn_id"], "synthetic-turn")
        self.assertEqual(read_association(self.directory)["thread_id"], "synthetic-thread")
        self.assertEqual(client.notifications, ["initialized"])
        self.assertEqual(sum(method == "turn/start" for method, _ in client.calls), 1)
        selection = [{
            "environmentId": "local", "cwd": str(self.directory / "work"),
            "runtimeWorkspaceRoots": [str(self.directory / "work")],
        }]
        for method, params in client.calls:
            if method in ("thread/start", "turn/start"):
                self.assertEqual(params["environments"], selection)
        self.assertTrue(client.closed)

    async def test_unavailable_or_misplaced_native_environment_prevents_submission(self) -> None:
        """原生环境未就绪或实际目录不匹配时，不创建会话或提交模型轮次。"""
        for status, wrong_directory in (
            ("pending", False), ("disconnected", False), ("unknown", False), ("ready", True),
        ):
            with self.subTest(status=status, wrong_directory=wrong_directory):
                client = _ClientDouble()
                client.environment_status = status
                client.wrong_environment_directory = wrong_directory
                with self.assertRaisesRegex(RuntimeError, "环境不可用|目录不匹配"):
                    await self._run(client)
                methods = [method for method, _ in client.calls]
                self.assertNotIn("thread/start", methods)
                self.assertNotIn("thread/resume", methods)
                self.assertNotIn("turn/start", methods)
                self.assertFalse((self.directory / "session.json").exists())
                self.assertTrue(client.closed)

    async def test_resume_rebinds_local_environment_for_the_next_turn(self) -> None:
        """恢复身份后由新轮次显式重绑本地环境，不假定恢复回执已保留环境。"""
        _write_association(self.directory)
        client = _ClientDouble()
        result = await self._run(client, create=False)
        self.assertEqual(result["status"], "completed")
        resumed = next(params for method, params in client.calls if method == "thread/resume")
        self.assertNotIn("environments", resumed)
        submitted = next(params for method, params in client.calls if method == "turn/start")
        self.assertEqual(submitted["environments"], [{
            "environmentId": "local", "cwd": str(self.directory / "work"),
            "runtimeWorkspaceRoots": [str(self.directory / "work")],
        }])
        self.assertEqual(read_association(self.directory)["thread_id"], "synthetic-thread")

    async def test_inspect_without_credentials_reads_recent_native_turns_only(self) -> None:
        """无密钥查询返回原生近期记录及分页游标，不读鉴权文件或提交目标。"""
        _write_association(self.directory)
        client = _ClientDouble()
        client.history_turns = [{"id": "previous-native-turn", "status": "failed"}]
        client.next_cursor = "synthetic-older-turns-cursor"
        result = await self._run(
            client, create=False, prompt=None, host_environment={},
            credential_file=self.root / "nonexistent-credentials.env",
        )
        self.assertEqual(result, {
            "thread_id": "synthetic-thread",
            "status": {"type": "idle"},
            "recent_turns": [{"id": "previous-native-turn", "status": "failed"}],
            "next_cursor": "synthetic-older-turns-cursor",
        })
        self.assertNotIn("DEEPSEEK_API_KEY", client.environment)
        methods = [method for method, _ in client.calls]
        self.assertNotIn("thread/start", methods)
        self.assertNotIn("thread/resume", methods)
        self.assertNotIn("turn/start", methods)
        self.assertTrue(client.closed)

    async def test_known_native_identity_is_not_resubmitted_when_save_fails(self) -> None:
        """真实回执后的关联写入失败保留身份，不补发创建或开始目标轮次。"""
        marker = self.directory / "session.json.tmp"
        marker.write_text("保留失败现场", encoding="utf-8")
        client = _ClientDouble()
        with self.assertRaises(FileExistsError):
            await self._run(client)
        methods = [method for method, _ in client.calls]
        self.assertEqual(methods.count("thread/start"), 1)
        self.assertNotIn("turn/start", methods)
        self.assertIn("synthetic-thread", self.stderr)
        self.assertEqual(marker.read_text(encoding="utf-8"), "保留失败现场")
        self.assertTrue(client.closed)

    async def test_other_turn_completion_cannot_replace_accepted_identity(self) -> None:
        """回执后同会话的异轮完成通知不能替换当前身份或把当前轮次报成功。"""
        client = _ClientDouble("wrong-turn")
        with self.assertRaises((TimeoutError, RuntimeError)):
            await self._run(client, timeout_seconds=0.02)
        interrupts = [params for method, params in client.calls if method == "turn/interrupt"]
        self.assertEqual(interrupts, [{
            "threadId": "synthetic-thread", "turnId": "synthetic-turn",
        }])
        self.assertTrue(client.closed)

    async def test_early_mismatched_notification_does_not_skip_accepted_turn_stop(self) -> None:
        """早到通知与真实回执身份不一致时报告失败，并按回执身份中断。"""
        client = _ClientDouble("early-wrong-turn")
        with self.assertRaises(RuntimeError):
            await self._run(client)
        interrupts = [params for method, params in client.calls if method == "turn/interrupt"]
        self.assertEqual(interrupts, [{
            "threadId": "synthetic-thread", "turnId": "synthetic-turn",
        }])
        self.assertTrue(client.closed)

    async def test_recovery_with_active_or_uncertain_native_work_does_not_submit(self) -> None:
        """元数据活动、系统错误或最近轮次运行中时，不自动恢复后再次提交。"""
        _write_association(self.directory)
        for status, recent_active in (("active", False), ("systemError", False), ("idle", True)):
            with self.subTest(status=status, recent_active=recent_active):
                client = _ClientDouble()
                client.metadata_status = status
                client.recent_active = recent_active
                with self.assertRaises(RuntimeError):
                    await self._run(client, create=False)
                methods = [method for method, _ in client.calls]
                self.assertNotIn("thread/resume", methods)
                self.assertNotIn("turn/start", methods)
                self.assertTrue(client.closed)

    async def test_eof_without_terminal_is_failure_and_preserves_association(self) -> None:
        """连接 EOF 不合成为成功，也不重发已经受理的目标。"""
        client = _ClientDouble("eof")
        with self.assertRaisesRegex(RuntimeError, "EOF"):
            await self._run(client)
        self.assertEqual(sum(method == "turn/start" for method, _ in client.calls), 1)
        self.assertEqual(read_association(self.directory)["thread_id"], "synthetic-thread")
        self.assertTrue(client.closed)

    async def test_timeout_interrupts_native_turn_and_cleans_managed_terminals(self) -> None:
        """本轮期限耗尽后传递原生中断和受管终端清理，仍向调用者报告超时。"""
        client = _ClientDouble("wait")
        with self.assertRaises(TimeoutError):
            await self._run(client, timeout_seconds=0.02)
        methods = [method for method, _ in client.calls]
        self.assertEqual(methods.count("turn/interrupt"), 1)
        self.assertEqual(methods.count("thread/backgroundTerminals/clean"), 1)
        self.assertLess(methods.index("turn/interrupt"), methods.index("thread/backgroundTerminals/clean"))
        interrupt = next(params for method, params in client.calls if method == "turn/interrupt")
        self.assertEqual(interrupt, {"threadId": "synthetic-thread", "turnId": "synthetic-turn"})
        self.assertTrue(client.closed)

    async def test_repeated_cancellation_does_not_skip_native_cleanup(self) -> None:
        """收尾期间再次取消不能打断同一连接负责的原生中断和清理。"""
        client = _ClientDouble("wait")
        client.interrupt_gate = asyncio.Event()
        task = asyncio.create_task(self._run(client))
        try:
            await asyncio.wait_for(client.submitted.wait(), 1)
            task.cancel()
            await asyncio.wait_for(client.interrupt_received.wait(), 1)
            task.cancel()
            client.interrupt_gate.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            client.interrupt_gate.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        methods = [method for method, _ in client.calls]
        self.assertEqual(methods.count("turn/interrupt"), 1)
        self.assertEqual(methods.count("thread/backgroundTerminals/clean"), 1)
        self.assertTrue(client.closed)

    async def test_cleanup_cancellation_preserves_existing_protocol_failure(self) -> None:
        """主体已失败时收尾阶段新收到的取消不能覆盖原始失败类型。"""
        client = _ClientDouble("early-wrong-turn")
        client.interrupt_gate = asyncio.Event()
        task = asyncio.create_task(self._run(client))
        try:
            await asyncio.wait_for(client.interrupt_received.wait(), 1)
            task.cancel()
            client.interrupt_gate.set()
            with self.assertRaisesRegex(AppServerError, "提前通知与提交回执"):
                await task
        finally:
            client.interrupt_gate.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        methods = [method for method, _ in client.calls]
        self.assertEqual(methods.count("thread/backgroundTerminals/clean"), 1)
        self.assertTrue(client.closed)

    async def test_secret_is_only_passed_to_native_client_environment(self) -> None:
        """合成密钥不进入命令、关联或提示输出，宿主无关秘密也不被继承。"""
        client = _ClientDouble()
        await self._run(client)
        self.assertEqual(client.environment["DEEPSEEK_API_KEY"], "synthetic-api-secret")
        self.assertNotIn("UNRELATED_SECRET", client.environment)
        persisted = (self.directory / "session.json").read_text(encoding="utf-8")
        self.assertNotIn("synthetic-api-secret", " ".join(client.command) + persisted + self.stderr)
        self.assertNotIn("unrelated-secret-not-for-native-client", " ".join(client.command) + persisted)

    async def test_explicit_credential_file_overrides_host_environment(self) -> None:
        """明确选取鉴权文件时使用其中密钥，不被宿主同名环境变量切换账号。"""
        credential_file = self.root / "synthetic-credentials.env"
        credential_file.write_text("DEEPSEEK_API_KEY=synthetic-file-secret\n", encoding="utf-8")
        client = _ClientDouble()
        await self._run(client, credential_file=credential_file)
        self.assertEqual(client.environment["DEEPSEEK_API_KEY"], "synthetic-file-secret")
        persisted = (self.directory / "session.json").read_text(encoding="utf-8")
        self.assertNotIn("synthetic-file-secret", " ".join(client.command) + persisted + self.stderr)

    async def test_explicit_file_without_key_does_not_fall_back_to_environment(self) -> None:
        """所选文件缺失密钥时失败，不回退使用宿主已有凭证或启动连接。"""
        credential_file = self.root / "synthetic-empty-credentials.env"
        credential_file.write_text("UNRELATED_SETTING=synthetic-value\n", encoding="utf-8")
        client = _ClientDouble()
        with self.assertRaises(ValueError):
            await self._run(client, credential_file=credential_file)
        self.assertFalse(client.started)
        self.assertEqual(client.calls, [])
        self.assertFalse((self.directory / "session.json").exists())


class AgentCliTests(unittest.TestCase):
    """检查失败入口的返回值与输入保护，不启动任何原生连接。"""

    def test_invalid_cli_value_is_not_echoed(self) -> None:
        """无法解析的期限返回输入失败，不在 CLI 错误中回显原始内容。"""
        marker = "synthetic-sensitive-cli-value"
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = agent_main(["start", "--session-dir", "/unused", "--timeout", marker])
        self.assertEqual(result, 2)
        self.assertNotIn(marker, stdout.getvalue() + stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
