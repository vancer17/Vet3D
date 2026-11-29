# 文件信息：R01 本地机械探测进程的行为测试。
# 用途：以真实受控 Python 进程核对输出、异常及同组后代收尾。
# 边界：不启动模型，不证明隔离、宿主崩溃恢复或脱离进程组的停止。

"""验证有限 probe 的实际进程边界及创建期取消竞争。"""

import asyncio
import logging
import os
from pathlib import Path
import signal
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from vet3d.bootstrap import ProbeError, run_probe_process


class _CaptureHandler(logging.Handler):
    """保留本测试的有限日志记录，供结果断言使用。"""

    def __init__(self) -> None:
        """初始化独立日志容器，不改动应用日志配置。"""
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """接收本次 probe 交给集中日志的消息。

        :param record: 待检查的日志记录。
        """
        self.messages.append(record.getMessage())


class _FailingHandler(logging.Handler):
    """模拟日志写入明确失败，不把它伪装为有效输出。"""

    def emit(self, record: logging.LogRecord) -> None:
        """报告日志设施写入失败。

        :param record: 本应写入的消息。
        :raises OSError: 模拟磁盘写入失败。
        """
        raise OSError("测试日志写入失败")


@unittest.skipUnless(sys.platform == "linux", "仅验证 Linux 进程组")
class ProbeProcessTests(unittest.IsolatedAsyncioTestCase):
    """使用真实受控进程验证 R01 机械边界。"""

    def setUp(self) -> None:
        """为单个用例准备工作目录、日志及失败后的清理关联。"""
        self.temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name)
        self.capture = _CaptureHandler()
        self.logger = logging.Logger("probe-test", level=logging.DEBUG)
        self.logger.addHandler(self.capture)
        self.groups: list[int] = []

    def tearDown(self) -> None:
        """只清理本用例确实创建的组，避免失败测试遗留长时进程。"""
        for group_id in self.groups:
            if group_id == os.getpgrp():
                raise AssertionError("测试不能停止自己的进程组")
            try:
                os.killpg(group_id, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.temporary.cleanup()

    async def _run(self, script: str, timeout_seconds: float = 5.0) -> None:
        """经公共入口运行本用例的受控 Python 脚本。

        :param script: 不含外部业务副作用的机械脚本。
        :param timeout_seconds: 本次探测期限。
        """
        await run_probe_process(
            (sys.executable, "-c", script),
            directory=self.directory,
            timeout_seconds=timeout_seconds,
            logger=self.logger,
        )

    def _family_script(self, *, parent_exits: bool, redirect: bool = False) -> str:
        """构造带忽略 TERM 子进程的机械脚本。

        :param parent_exits: 父进程是否在子进程准备后自行退出。
        :param redirect: 子进程是否主动关闭继承的输出管道。
        :return: 在本次进程组内创建后代的脚本文本。
        """
        child = textwrap.dedent("""
            import os
            from pathlib import Path
            import signal
            import time
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            Path('child.pid').write_text(f'{os.getpid()} {os.getpgrp()}')
            time.sleep(60)
        """)
        return textwrap.dedent(f"""
            from pathlib import Path
            import subprocess
            import sys
            import time
            subprocess.Popen(
                [sys.executable, '-c', {child!r}],
                stdout={'subprocess.DEVNULL' if redirect else 'None'},
                stderr={'subprocess.DEVNULL' if redirect else 'None'},
            )
            while not Path('child.pid').exists():
                time.sleep(0.01)
            print('family ready', flush=True)
            {'sys.exit(0)' if parent_exits else 'time.sleep(60)'}
        """)

    async def _child_identity(self) -> tuple[int, int]:
        """等待真实子进程写入身份，避免仅凭固定 sleep 假定就绪。

        :return: 子进程 PID 与本次进程组标识。
        :raises TimeoutError: 子进程未在有限期限内准备完成。
        """
        async with asyncio.timeout(3):
            while True:
                try:
                    parts = (self.directory / "child.pid").read_text().split()
                    if len(parts) == 2:
                        child_id, group_id = map(int, parts)
                        self.groups.append(group_id)
                        return child_id, group_id
                except FileNotFoundError:
                    pass
                await asyncio.sleep(0.01)

    async def _assert_not_running(self, process_id: int) -> None:
        """确认进程已不存在或仅剩不再计算的僵尸身份。

        :param process_id: 本用例实际创建的进程标识。
        """
        async with asyncio.timeout(2):
            while True:
                try:
                    state = Path(f"/proc/{process_id}/stat").read_text().rsplit(")", 1)[1].split()[0]
                except FileNotFoundError:
                    return
                if state in {"Z", "X", "x"}:
                    return
                await asyncio.sleep(0.01)

    async def test_success_preserves_both_output_streams(self) -> None:
        """成功探测应交付 stdout 与 stderr，而不修改退出结果。"""
        await self._run("import sys; print('标准输出'); print('错误输出', file=sys.stderr)")
        messages = "".join(self.capture.messages)
        self.assertIn("标准输出", messages)
        self.assertIn("错误输出", messages)

    async def test_nonzero_exit_is_failure(self) -> None:
        """非零退出不能因为已有输出而成为成功。"""
        with self.assertRaisesRegex(ProbeError, "7"):
            await self._run("import sys; print('partial'); sys.exit(7)")
        self.assertIn("partial", "".join(self.capture.messages))

    async def test_missing_executable_is_failure(self) -> None:
        """缺失程序应报告创建失败，不伪造有效探测。"""
        with self.assertRaises(ProbeError):
            await run_probe_process(
                (str(self.directory / "missing-python"),),
                directory=self.directory,
                timeout_seconds=1,
                logger=self.logger,
            )

    async def test_large_unbroken_output_is_bounded_and_drained(self) -> None:
        """超过保存上限的无换行输出仍排空，不堵住真实进程。"""
        await self._run("import os; os.write(1, b'x' * 3_000_000)")
        messages = "".join(self.capture.messages)
        self.assertIn("截断", messages)
        self.assertLess(len(messages), 100_000)

    async def test_timeout_kills_term_ignoring_descendant(self) -> None:
        """超时后必须强停同组忽略 TERM 的子进程。"""
        running = asyncio.create_task(self._run(self._family_script(parent_exits=False), 1))
        try:
            child_id, group_id = await self._child_identity()
            with self.assertRaises(TimeoutError):
                await running
            await self._assert_not_running(child_id)
            await self._assert_not_running(group_id)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    async def test_repeated_cancellation_waits_for_group_cleanup(self) -> None:
        """清理期间的再次取消不能遗失同组子进程。"""
        running = asyncio.create_task(self._run(self._family_script(parent_exits=False), 30))
        try:
            child_id, group_id = await self._child_identity()
            running.cancel()
            await asyncio.sleep(0.05)
            running.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await running
            await self._assert_not_running(child_id)
            await self._assert_not_running(group_id)
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    async def test_parent_exit_still_reaps_group_with_or_without_pipe(self) -> None:
        """父进程正常退出后，继承管道与关闭管道的后代均收尾。"""
        for redirect in (False, True):
            with self.subTest(redirect=redirect):
                await self._run(self._family_script(parent_exits=True, redirect=redirect))
                child_id, group_id = await self._child_identity()
                await self._assert_not_running(child_id)
                await self._assert_not_running(group_id)
                (self.directory / "child.pid").unlink()

    async def test_cancellation_with_failed_cleanup_reports_failure(self) -> None:
        """取消后的停止无法确认时必须报告失败，而非普通取消完成。"""
        running = asyncio.create_task(self._run(self._family_script(parent_exits=False), 30))
        child_id, group_id = await self._child_identity()
        try:
            with patch("os.killpg", side_effect=PermissionError("测试拒绝停止")):
                running.cancel()
                with self.assertRaisesRegex(ProbeError, "取消.*停止情况无法确认"):
                    await running
        finally:
            os.killpg(group_id, signal.SIGKILL)
            await self._assert_not_running(child_id)
            await self._assert_not_running(group_id)
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    async def test_logging_failure_stops_group(self) -> None:
        """日志设施失败也应停止真实组，不能留下堵塞的执行。"""
        self.logger.handlers = [_FailingHandler()]
        with self.assertRaises(ProbeError):
            await self._run(self._family_script(parent_exits=False))
        child_id, group_id = await self._child_identity()
        await self._assert_not_running(child_id)
        await self._assert_not_running(group_id)

    async def test_creation_cancellation_keeps_actual_process_ownership(self) -> None:
        """创建已发生而句柄未交付时取消，仍需取得并停止实际进程组。"""
        created = asyncio.Event()
        release = asyncio.Event()
        original_create = asyncio.create_subprocess_exec

        async def delayed_create(
            *arguments: str,
            cwd: Path,
            stdin: int,
            stdout: int,
            stderr: int,
            start_new_session: bool,
            limit: int,
        ) -> asyncio.subprocess.Process:
            """延迟真实创建后的句柄交接，精确覆盖取消窗口。

            :param arguments: 原入口提供的命令参数。
            :param cwd: 原工作目录。
            :param stdin: 标准输入配置。
            :param stdout: 标准输出配置。
            :param stderr: 标准错误配置。
            :param start_new_session: 原新建会话选项。
            :param limit: 原管道缓冲上限。
            :return: 延迟交付的真实进程。
            """
            process = await original_create(
                *arguments, cwd=cwd, stdin=stdin, stdout=stdout, stderr=stderr,
                start_new_session=start_new_session, limit=limit,
            )
            created.set()
            await release.wait()
            return process

        with patch("asyncio.create_subprocess_exec", new=delayed_create):
            running = asyncio.create_task(self._run(self._family_script(parent_exits=False), 30))
            try:
                await asyncio.wait_for(created.wait(), 3)
                child_id, group_id = await self._child_identity()
                running.cancel()
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await running
                await self._assert_not_running(child_id)
                await self._assert_not_running(group_id)
            finally:
                release.set()
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
