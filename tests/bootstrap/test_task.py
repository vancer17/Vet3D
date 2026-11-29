# 文件信息：R03 本地任务入口的公共行为测试。
# 用途：验证参数拒绝、显式装配、输入来源及查询和退出结果的真实边界。
# 边界：具体会话替身不运行模型或原生工具，不证明业务验收、隔离或恢复能力。
"""以真实临时文件和会话替身验证 task_main，不启动运行时或服务。"""

import asyncio
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from vet3d.bootstrap import agent_main, task_main
from vet3d.infrastructure.codex_app_server import (
    AppServerRequestOutcomeUnknown,
    CodexSession,
    TurnMessages,
    session_directory,
)
from vet3d.tasks import TaskInput, inspect_task_result, run_task


class TaskEntryTests(unittest.TestCase):
    """验证本地入口与薄应用的衔接，原生执行和查询使用具体会话替身。"""

    def setUp(self) -> None:
        """创建仓库外输入文件，不创建会话或加载任何真实凭证。"""
        temporary = TemporaryDirectory(prefix="vet3d-task-entry-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "session"
        self.prompt = self.root / "requirements.txt"
        self.instructions = "  保留照片中的比例。\n检查最终交付文件。  "
        self.prompt.write_text(self.instructions, encoding="utf-8")
        self.image = self.root / "input.png"
        self.image.write_bytes(b"synthetic-readable-image-without-decoding")

    def _call(self, arguments: list[str]) -> tuple[int, str, str]:
        """在空宿主环境中调用公共入口，捕获标准输出和诊断。

        :param arguments: 当前测试提供的动作及选项。
        :return: 入口退出码、标准输出与标准错误，不解释成验收结果。
        """
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = task_main([
                *arguments,
                "--session-dir", str(self.directory),
                "--codex", sys.executable,
                "--model", "deepseek-test",
            ])
        return code, stdout.getvalue(), stderr.getvalue()

    def _session(self) -> AsyncMock:
        """准备带实际工作目录的具体会话替身，不装配原生客户端。

        :return: 只用于调用形状与原生事实返回的会话替身。
        """
        session = AsyncMock(spec=CodexSession)
        session.working_directory = self.directory / "work"
        return session

    def test_invalid_arguments_are_rejected_before_directory_or_assembly(self) -> None:
        """动作不匹配、非法期限及无效输入均在创建会话或装配接入前失败。"""
        empty_prompt = self.root / "empty.txt"
        empty_prompt.write_text(" \n", encoding="utf-8")
        prompt = ["--prompt-file", str(self.prompt)]
        cases: tuple[list[str], ...] = (
            ["start"],
            ["start", *prompt, "--turn-id", "unrelated-turn"],
            ["continue", *prompt, "--cursor", "unrelated-cursor"],
            ["query"],
            ["query", "--turn-id", " "],
            ["query", "--turn-id", "turn-a", *prompt],
            ["query", "--turn-id", "turn-a", "--image", str(self.image)],
            ["query", "--turn-id", "turn-a", "--source", "用户要求"],
            ["query", "--turn-id", "turn-a", "--timeout", "10"],
            ["query", "--turn-id", "turn-a", "--cursor", ""],
            ["query", "--turn-id", "turn-a", "--expect-file", "../outside.glb"],
            ["start", *prompt, "--timeout", "nan"],
            ["start", *prompt, "--timeout", "0"],
            ["start", *prompt, "--timeout", "synthetic-private-invalid-value"],
            ["start", *prompt, "--source", " "],
            ["start", *prompt, "--image", str(self.root / "missing.png")],
            ["start", "--prompt-file", str(empty_prompt)],
        )
        for arguments in cases:
            with self.subTest(arguments=arguments):
                with (
                    patch("vet3d.bootstrap.task.session_directory") as directory,
                    patch("vet3d.bootstrap.task.assemble_agent") as assemble,
                ):
                    code, stdout, stderr = self._call(arguments)
                self.assertEqual(code, 2)
                self.assertEqual(stdout, "")
                self.assertNotIn("synthetic-private-invalid-value", stderr)
                directory.assert_not_called()
                assemble.assert_not_called()
                self.assertFalse(self.directory.exists())

    def test_start_and_continue_preserve_input_source_and_missing_file_fact(self) -> None:
        """任务输入显式注入且来源保真，completed 退出零仍保留缺失候选事实。"""
        for action, source in (("start", None), ("continue", "领域评估事实：左侧轮廓偏窄")):
            with self.subTest(action=action):
                session = self._session()
                session.execute.return_value = {
                    "thread_id": "thread-a", "turn_id": f"turn-{action}", "status": "completed",
                }
                arguments = [
                    action, "--prompt-file", str(self.prompt),
                    "--image", str(self.image), "--expect-file", "missing.glb",
                    "--timeout", "12.5",
                ]
                if source is not None:
                    arguments.extend(("--source", source))
                with (
                    patch("vet3d.bootstrap.task.assemble_agent", return_value=session) as assemble,
                    patch("vet3d.bootstrap.task.run_task", wraps=run_task) as operation,
                ):
                    code, stdout, _ = self._call(arguments)
                self.assertEqual(code, 0)
                assemble.assert_called_once()
                self.assertEqual(assemble.call_args.args[0], self.directory)
                self.assertTrue(assemble.call_args.kwargs["authenticate"])
                operation.assert_awaited_once()
                task, injected_session = operation.await_args.args
                self.assertIsInstance(task, TaskInput)
                self.assertEqual(task.instructions, self.instructions)
                self.assertEqual(task.source, "用户要求" if source is None else source)
                self.assertEqual(task.images, (self.image.resolve(),))
                self.assertEqual(task.deliverables, ("missing.glb",))
                self.assertIs(injected_session, session)
                self.assertEqual(operation.await_args.kwargs, {
                    "create": action == "start", "timeout_seconds": 12.5,
                })
                session.execute.assert_awaited_once()
                session.query.assert_not_awaited()
                result = json.loads(stdout)
                self.assertEqual(result["native_result"]["status"], "completed")
                self.assertEqual(len(result["candidates"]), 1)
                missing = result["candidates"][0]
                self.assertEqual(missing["reference"], "missing.glb")
                self.assertIs(missing["exists"], False)
                self.assertIs(missing["readable"], False)
                self.assertIsNotNone(missing["error"])

    def test_query_needs_no_key_and_preserves_page_and_candidate_observations(self) -> None:
        """无密钥查询保持原生轮次、游标与明确引用，JSON 不丢失回复页或文件事实。"""
        with session_directory(self.directory, create=True):
            (self.directory / "work" / "existing.glb").write_bytes(b"current-candidate")
        session = self._session()
        session.query.return_value = TurnMessages(
            "thread-a", "turn-a", ("原生最终答复",), "next-page-cursor",
        )
        credential_file = self.root / "nonexistent-credentials.env"
        references = ("existing.glb", "missing.blend")
        with (
            patch("vet3d.bootstrap.task.assemble_agent", return_value=session) as assemble,
            patch("vet3d.bootstrap.task.inspect_task_result", wraps=inspect_task_result) as operation,
        ):
            code, stdout, _ = self._call([
                "query", "--turn-id", "turn-a", "--cursor", "opaque-current-cursor:/?x=1",
                "--expect-file", references[0], "--expect-file", references[1],
                "--credential-file", str(credential_file),
            ])
        self.assertEqual(code, 0)
        assemble.assert_called_once()
        self.assertFalse(assemble.call_args.kwargs["authenticate"])
        self.assertEqual(assemble.call_args.kwargs["credential_file"], credential_file)
        operation.assert_awaited_once_with(
            session, "turn-a", references=references, cursor="opaque-current-cursor:/?x=1",
        )
        session.query.assert_awaited_once_with("turn-a", cursor="opaque-current-cursor:/?x=1")
        session.execute.assert_not_awaited()
        result = json.loads(stdout)
        self.assertEqual(result["reply_page"], {
            "thread_id": "thread-a", "turn_id": "turn-a",
            "messages": ["原生最终答复"], "next_cursor": "next-page-cursor",
        })
        self.assertEqual([item["reference"] for item in result["candidates"]], list(references))
        self.assertTrue(result["candidates"][0]["readable"])
        self.assertFalse(result["candidates"][1]["exists"])

    def test_busy_session_lock_prevents_assembly(self) -> None:
        """另一入口持有实际会话锁时查询明确失败，不创建第二个原生连接。"""
        with session_directory(self.directory, create=True):
            with patch("vet3d.bootstrap.task.assemble_agent") as assemble:
                code, stdout, _ = self._call(["query", "--turn-id", "turn-a"])
            self.assertEqual(code, 2)
            self.assertEqual(stdout, "")
            assemble.assert_not_called()

    def test_cancellation_timeout_and_unknown_outcome_keep_distinct_exit_codes(self) -> None:
        """取消返回 130，运行超时和受理不明返回 1，均不补发或输出伪结果。"""
        cases: tuple[tuple[str, BaseException, int], ...] = (
            ("cancelled", asyncio.CancelledError(), 130),
            ("timed-out", TimeoutError("合成执行等待超时"), 1),
            ("unknown", AppServerRequestOutcomeUnknown("合成回执不明"), 1),
        )
        for name, failure, expected_code in cases:
            with self.subTest(outcome=name):
                self.directory = self.root / name
                session = self._session()
                session.execute.side_effect = failure
                with patch("vet3d.bootstrap.task.assemble_agent", return_value=session) as assemble:
                    code, stdout, _ = self._call(["start", "--prompt-file", str(self.prompt)])
                self.assertEqual(code, expected_code)
                self.assertEqual(stdout, "")
                assemble.assert_called_once()
                session.execute.assert_awaited_once()
                session.query.assert_not_awaited()
                self.assertTrue((self.directory / "work").is_dir())

    def test_native_agent_cli_reports_execution_timeout_as_failure(self) -> None:
        """R02 入口将运行超时报为失败，不因 TimeoutError 继承 OSError 而误报输入错误。"""
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch("vet3d.bootstrap.agent.run_agent", new_callable=AsyncMock) as operation,
            patch.dict(os.environ, {}, clear=True),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            operation.side_effect = TimeoutError("合成原生等待超时")
            code = agent_main([
                "start", "--session-dir", str(self.directory),
                "--codex", sys.executable, "--model", "deepseek-test",
                "--prompt-file", str(self.prompt),
            ])
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        operation.assert_awaited_once()
        self.assertTrue((self.directory / "work").is_dir())
