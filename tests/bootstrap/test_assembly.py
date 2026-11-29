# 文件信息：R01 装配公共行为测试。
# 用途：验证配置来源、检查关联、输出保留和失败边界。
# 边界：进程替身只证明机械协议，不证明 Blender、模型、动物质量或真实隔离。
"""通过公共入口验证最小装配，不启动真实 Blender 或远端服务。"""

from contextlib import chdir, redirect_stderr, redirect_stdout
import io
import json
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from vet3d.bootstrap import ProbeError, Settings, check_environment, main


async def _synthetic_process(
    command: tuple[str, ...],
    *,
    directory: Path,
    timeout_seconds: float,
    logger: logging.Logger,
) -> None:
    """模拟机械进程的文件协议，不运行渲染或解析真实资产。

    :param command: 装配入口发出的命令，以末尾参数区分检查步骤。
    :param directory: 当前检查独占的工作目录。
    :param timeout_seconds: 接收的期限，仅用于验证依赖调用形状。
    :param logger: 接收的诊断输出，本替身不模拟真实进程输出。
    """
    if command[-1] == "create":
        (directory / "probe.blend").write_bytes(b"synthetic-blend")
        (directory / "probe.png").write_bytes(b"synthetic-png")
    elif command[-1] == "reopen":
        evidence: dict[str, object] = {
            "scope": "synthetic-protocol-only",
            "checks": {
                "scene_reopened": True,
                "mesh": True,
                "camera": True,
                "material": True,
                "png_decoded": True,
                "pixels_valid": True,
            },
        }
        (directory / "probe.json").write_text(
            json.dumps(evidence), encoding="utf-8"
        )
    else:
        (directory / "python.txt").write_text("python-ok\n", encoding="utf-8")


async def _failed_process(
    command: tuple[str, ...],
    *,
    directory: Path,
    timeout_seconds: float,
    logger: logging.Logger,
) -> None:
    """模拟带底层原因的进程失败，验证公共检查边界保留异常链。

    :param command: 当前机械命令，本替身不执行它。
    :param directory: 当前检查目录。
    :param timeout_seconds: 本次进程期限。
    :param logger: 当前诊断输出，由装配边界记录异常。
    :raises ProbeError: 携带合成 OSError 原因的检查失败。
    """
    raise ProbeError("synthetic probe failed") from OSError("synthetic underlying I/O failure")


class SettingsTests(unittest.TestCase):
    """核对显式配置优先级、有限值校验和不泄露输入的错误输出。"""

    def test_explicit_values_override_environment(self) -> None:
        """显式参数覆盖同名环境值，其余配置按环境正常加载。"""
        environment = {
            "VET3D_BLENDER_EXECUTABLE": "/environment/blender",
            "VET3D_PROBE_TIMEOUT_SECONDS": "30",
            "VET3D_LOG_BACKUPS": "3",
        }
        with patch.dict(os.environ, environment, clear=True):
            settings = Settings(
                blender_executable=Path("/explicit/blender"),
                probe_timeout_seconds=12.5,
            )
        self.assertEqual(settings.blender_executable, Path("/explicit/blender"))
        self.assertEqual(settings.probe_timeout_seconds, 12.5)
        self.assertEqual(settings.log_backups, 3)

    def test_dotenv_is_not_loaded(self) -> None:
        """当前目录中的无效 .env 不参与配置加载。"""
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / ".env").write_text(
                "VET3D_PROBE_TIMEOUT_SECONDS=invalid-dotenv-value\n",
                encoding="utf-8",
            )
            with chdir(directory), patch.dict(os.environ, {}, clear=True):
                settings = Settings(blender_executable=Path("/explicit/blender"))
        self.assertEqual(settings.probe_timeout_seconds, 120.0)

    def test_nonfinite_and_out_of_range_limits_are_rejected(self) -> None:
        """期限必须有限且为正，日志轮转副本不能设为零。"""
        with patch.dict(os.environ, {}, clear=True):
            for value in (float("nan"), float("inf"), float("-inf"), 0.0, -1.0, 3601.0):
                with self.subTest(timeout=value), self.assertRaises(ValidationError):
                    Settings(
                        blender_executable=Path("/unused/blender"),
                        probe_timeout_seconds=value,
                    )
            with self.assertRaises(ValidationError):
                Settings(blender_executable=Path("/unused/blender"), log_backups=0)

    def test_cli_configuration_error_omits_sensitive_input(self) -> None:
        """配置错误给出失败状态，但不把无效原始输入打印到终端。"""
        marker = "synthetic-sensitive-value-do-not-print"
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.dict(os.environ, {"VET3D_PROBE_TIMEOUT_SECONDS": marker}, clear=True),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            result = main(["--work-dir", "/unused/work", "--blender", "/unused/blender"])
        self.assertEqual(result, 2)
        self.assertIn("配置错误", stderr.getvalue())
        self.assertNotIn(marker, stdout.getvalue() + stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")


@unittest.skipUnless(
    sys.platform == "linux" and sys.version_info[:2] == (3, 14),
    "装配公共行为依赖当前声明的 Linux／CPython 3.14 条件",
)
class AssemblyTests(unittest.IsolatedAsyncioTestCase):
    """通过检查入口验证实际临时文件与终结摘要，进程执行采用协议替身。"""

    def setUp(self) -> None:
        """建立仓库外的测试位置，使用现有可执行文件满足机械依赖检查。"""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work_dir = Path(temporary.name)
        self.settings = Settings(
            blender_executable=Path(sys.executable),
            probe_timeout_seconds=5.0,
            log_max_bytes=8192,
            log_backups=1,
        )

    async def test_unique_checks_preserve_files_and_result_association(self) -> None:
        """两次检查分配独立身份，摘要引用真实留存文件且不覆盖旧结果。"""
        with (
            patch("vet3d.bootstrap.assembly.run_probe_process", new=_synthetic_process),
            redirect_stderr(io.StringIO()),
        ):
            first = await check_environment(self.work_dir, self.settings)
            first_report = first.read_bytes()
            first_blend = (first.parent / "probe.blend").read_bytes()
            sentinel = first.parent / "operator-note.txt"
            sentinel.write_text("保留第一轮结果", encoding="utf-8")
            second = await check_environment(self.work_dir, self.settings)

        self.assertNotEqual(first.parent, second.parent)
        self.assertEqual(first.read_bytes(), first_report)
        self.assertEqual((first.parent / "probe.blend").read_bytes(), first_blend)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "保留第一轮结果")
        for result in (first, second):
            with self.subTest(result=result):
                report = json.loads(result.read_text(encoding="utf-8"))
                self.assertEqual(report["check_id"], result.parent.name)
                self.assertEqual(report["outcome"], "passed")
                self.assertEqual(report["scope"], "local-environment-check")
                evidence = result.parent / report["observations"]["blender_evidence"]
                self.assertTrue(evidence.is_file())
                self.assertEqual(
                    json.loads(evidence.read_text(encoding="utf-8"))["scope"],
                    "synthetic-protocol-only",
                )
                for filename in ("python.txt", "probe.blend", "probe.png", "check.log"):
                    self.assertGreater((result.parent / filename).stat().st_size, 0)

    async def test_git_repository_work_directory_is_rejected(self) -> None:
        """仓库内目标在创建检查文件和调用进程前被拒绝。"""
        repository = self.work_dir / "repository"
        repository.mkdir()
        (repository / ".git").write_text("gitdir: /synthetic/worktree\n", encoding="utf-8")
        target = repository / "nested" / "checks"
        with patch("vet3d.bootstrap.assembly.run_probe_process", new_callable=AsyncMock) as process:
            with self.assertRaisesRegex(ValueError, "Git 仓库之外"):
                await check_environment(target, self.settings)
            process.assert_not_awaited()
        self.assertFalse(target.exists())

    async def test_missing_outputs_fail_and_preserve_partial_results(self) -> None:
        """进程声称退出成功但缺少证据或产物时，仍保留失败摘要和已有文件。"""
        for missing_name in ("probe.json", "probe.png"):
            with self.subTest(missing=missing_name):
                parent = self.work_dir / missing_name.replace(".", "-")

                async def incomplete_process(
                    command: tuple[str, ...],
                    *,
                    directory: Path,
                    timeout_seconds: float,
                    logger: logging.Logger,
                ) -> None:
                    """按协议生成部分输出，再模拟缺失回读证据或最终文件。

                    :param command: 当前步骤的机械命令。
                    :param directory: 当前检查目录。
                    :param timeout_seconds: 传给协议替身的期限。
                    :param logger: 当前诊断输出。
                    """
                    await _synthetic_process(
                        command,
                        directory=directory,
                        timeout_seconds=timeout_seconds,
                        logger=logger,
                    )
                    if command[-1] == "reopen":
                        (directory / missing_name).unlink()

                with (
                    patch("vet3d.bootstrap.assembly.run_probe_process", new=incomplete_process),
                    redirect_stderr(io.StringIO()),
                    self.assertRaises(ProbeError),
                ):
                    await check_environment(parent, self.settings)
                directories = list(parent.iterdir())
                self.assertEqual(len(directories), 1)
                directory = directories[0]
                report = json.loads((directory / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(report["outcome"], "failed")
                self.assertEqual(report["check_id"], directory.name)
                self.assertNotIn("blender_evidence", report["observations"])
                self.assertEqual((directory / "probe.blend").read_bytes(), b"synthetic-blend")
                self.assertEqual((directory / "python.txt").read_text(encoding="utf-8"), "python-ok\n")
                self.assertFalse((directory / missing_name).exists())

    async def test_probe_failure_keeps_underlying_reason_in_report_and_log(self) -> None:
        """进程失败的终结摘要与日志均保留封装错误及底层原因。"""
        with (
            patch("vet3d.bootstrap.assembly.run_probe_process", new=_failed_process),
            redirect_stderr(io.StringIO()),
            self.assertRaises(ProbeError),
        ):
            await check_environment(self.work_dir, self.settings)
        directories = list(self.work_dir.iterdir())
        self.assertEqual(len(directories), 1)
        directory = directories[0]
        report = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        diagnostic = (directory / "check.log").read_text(encoding="utf-8")
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(report["check_id"], directory.name)
        for reason in ("synthetic probe failed", "synthetic underlying I/O failure"):
            self.assertIn(reason, report["error"])
            self.assertIn(reason, diagnostic)

    async def test_large_repeated_logs_rotate_with_bounded_retention(self) -> None:
        """通过实际装配日志输出验证轮转、旧内容淘汰和总量上界。"""

        async def noisy_process(
            command: tuple[str, ...],
            *,
            directory: Path,
            timeout_seconds: float,
            logger: logging.Logger,
        ) -> None:
            """模拟产生多条长诊断的检查进程，随后完成机械文件协议。

            :param command: 当前步骤的命令。
            :param directory: 当前检查目录。
            :param timeout_seconds: 传给协议替身的期限。
            :param logger: 实际装配的有界轮转日志。
            """
            if command[-1] == "create":
                for index in range(40):
                    logger.info("synthetic-entry-%02d %s", index, "x" * 15_000)
            await _synthetic_process(
                command,
                directory=directory,
                timeout_seconds=timeout_seconds,
                logger=logger,
            )

        with (
            patch("vet3d.bootstrap.assembly.run_probe_process", new=noisy_process),
            redirect_stderr(io.StringIO()),
        ):
            result = await check_environment(self.work_dir, self.settings)
        logs = list(result.parent.glob("check.log*"))
        self.assertEqual({path.name for path in logs}, {"check.log", "check.log.1"})
        self.assertLessEqual(
            sum(path.stat().st_size for path in logs),
            self.settings.log_max_bytes * (self.settings.log_backups + 1),
        )
        text = "\n".join(path.read_text(encoding="utf-8") for path in logs)
        self.assertIn("synthetic-entry-39", text)
        self.assertNotIn("synthetic-entry-00", text)
        self.assertIn("本条截断", text)


@unittest.skipUnless(
    sys.platform == "linux" and sys.version_info[:2] == (3, 14),
    "装配命令依赖当前声明的 Linux／CPython 3.14 条件",
)
class AssemblyCliFailureTests(unittest.TestCase):
    """验证摘要故障仍通过公共命令返回可定位的失败。"""

    def test_summary_write_failure_keeps_directory_and_both_reasons(self) -> None:
        """摘要写出失败不能遮蔽原检查错误，也不能返回成功或丢失目录。"""
        stdout, stderr = io.StringIO(), io.StringIO()
        with TemporaryDirectory() as temporary:
            work_dir = Path(temporary)
            with (
                patch.dict(os.environ, {}, clear=True),
                patch("vet3d.bootstrap.assembly.run_probe_process", new=_failed_process),
                patch(
                    "vet3d.bootstrap.assembly._save_report",
                    side_effect=OSError("synthetic summary write failure"),
                ),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                status = main([
                    "--work-dir", str(work_dir),
                    "--blender", sys.executable,
                ])
            directories = list(work_dir.iterdir())
            self.assertEqual(len(directories), 1)
            directory = directories[0]
            self.assertEqual(status, 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertFalse((directory / "result.json").exists())
            self.assertTrue((directory / "check.log").is_file())
            self.assertIn(str(directory), stderr.getvalue())
            for reason in (
                "synthetic probe failed",
                "synthetic underlying I/O failure",
                "synthetic summary write failure",
            ):
                self.assertIn(reason, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
