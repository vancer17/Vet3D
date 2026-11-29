# 文件信息：R01 最小配置、装配与本机检查入口。
# 用途：在显式工作位置检查 Python、Blender、文件回读及诊断留存。
# 边界：只生成本地 check_id；不创建业务任务、原生会话或生产就绪资格。
"""装配具体本地依赖，输出一次有限检查的事实。"""

import argparse
import asyncio
from collections.abc import Sequence
import json
import logging
import os
from pathlib import Path
import platform
import signal
import sys
from uuid import uuid4

from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from .diagnostics import diagnostic_log
from .process import ProbeError, run_probe_process


class Settings(BaseSettings):
    """Bootstrap 独占的环境配置，不表达业务动作或任务完成资格。

    仅从明确构造参数及 VET3D_ 环境变量加载，不自动读取 .env 或 API 归档。
    """

    model_config = SettingsConfigDict(
        env_prefix="VET3D_", env_file=None, frozen=True,
        extra="forbid", hide_input_in_errors=True,
    )
    blender_executable: Path = Field(description="本次明确使用的 Blender 可执行文件")
    probe_timeout_seconds: float = Field(
        default=120.0, gt=0, le=3600, allow_inf_nan=False,
        description="每个本地检查进程的期限，不包含有界停止收尾，不代表费用上限",
    )
    log_max_bytes: int = Field(
        default=1_048_576, ge=8192, le=16_777_216,
        description="本次诊断日志单文件轮转阈值；UTF-8 写入最多额外一条有界日志",
    )
    log_backups: int = Field(default=2, ge=1, le=20, description="本次诊断日志最多保留的轮转副本数")


def _prepare(work_dir: Path, settings: Settings) -> tuple[Path, Path]:
    """校验实际本地依赖，再分配不覆盖旧文件的检查目录。

    :param work_dir: 操作者明确指定的仓库外工作位置。
    :param settings: 已加载的环境配置。
    :return: 本次检查目录和实际 Blender 路径。
    :raises ValueError: 平台、解释器或工作位置不适用。
    :raises OSError: 程序不可执行或工作位置不能创建。
    """
    if sys.platform != "linux":
        raise ValueError("R01 当前只验证 Linux 本地进程组停止行为")
    if sys.version_info[:2] != (3, 14):
        raise ValueError("产品装配入口需要 CPython 3.14；参考工具保持原有条件")
    blender = settings.blender_executable.expanduser().resolve(strict=True)
    if not blender.is_file() or not os.access(blender, os.X_OK):
        raise ValueError("指定 Blender 路径不是可执行文件")
    work = work_dir.expanduser().resolve()
    if any((parent / ".git").exists() for parent in (work, *work.parents)):
        raise ValueError("工作位置必须位于 Git 仓库之外，不能将检查输出写入源码或参考原件")
    work.mkdir(parents=True, exist_ok=True)
    directory = work / uuid4().hex
    directory.mkdir(mode=0o700)
    return directory, blender


def _save_report(directory: Path, observations: dict[str, object], *, outcome: str, error: str | None = None) -> Path:
    """一次性写出终结摘要，供操作者及后续接入定位检查事实。

    :param directory: 本次检查目录，其名称是唯一 check_id。
    :param observations: 已取得的事实，不包含命令历史或输入快照。
    :param outcome: 由实际完成或异常路径派生的本地结果。
    :param error: 当前失败原因；仅失败时提供。
    :return: 已原子替换的摘要路径。
    :raises OSError: 摘要无法保存；此时不能报告检查成功。
    """
    report: dict[str, object] = {
        "check_id": directory.name,
        "scope": "local-environment-check",
        "outcome": outcome,
        "observations": observations,
    }
    if error is not None:
        report["error"] = error[:2000]
    temporary = directory / "result.json.tmp"
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    result = directory / "result.json"
    temporary.replace(result)
    return result


def _error_text(error: BaseException) -> str:
    """保留有限异常链，使结果写入或停止失败不遮蔽原始原因。

    :param error: 当前检查边界捕获的异常。
    :return: 最多三层、总计不超过两千字符的原因说明。
    """
    parts: list[str] = []
    current: BaseException | None = error
    for _ in range(3):
        if current is None:
            break
        parts.append(f"{type(current).__name__}: {str(current)[:500]}")
        current = current.__cause__ or current.__context__
    return "；原因：".join(parts)[:2000]


async def _inspect(directory: Path, blender: Path, settings: Settings, logger: logging.Logger, observations: dict[str, object]) -> None:
    """按实际依赖顺序执行命令、Blender 创建与独立回读。

    :param directory: 唯一本地检查输出位置。
    :param blender: 已确认存在的 Blender 可执行文件。
    :param settings: 仅由装配边界持有的环境配置。
    :param logger: 已装配的有界诊断输出。
    :param observations: 将取得的事实累积到一次终结摘要。
    :raises ProbeError: 检查进程失败或输出不满足约定。
    """
    logger.info("检查开始 check_id=%s，结果位置=%s", directory.name, directory)
    await run_probe_process(
        (sys.executable, "-I", "-B", "-c", "from pathlib import Path; Path('python.txt').write_text('python-ok\\n', encoding='utf-8')"),
        directory=directory, timeout_seconds=settings.probe_timeout_seconds, logger=logger,
    )
    if (directory / "python.txt").read_text(encoding="utf-8") != "python-ok\n":
        raise ProbeError("Python 子进程文件回读不符合预期")
    observations["python_file_roundtrip"] = True
    script = Path(__file__).with_name("blender_probe.py")
    command = (
        str(blender), "--background", "--factory-startup", "--disable-autoexec",
        "--python-exit-code", "1", "--python", str(script), "--", str(directory),
    )
    for action in ("create", "reopen"):
        logger.info("Blender 机械检查：%s", action)
        await run_probe_process(
            (*command, action), directory=directory,
            timeout_seconds=settings.probe_timeout_seconds, logger=logger,
        )
        observations[f"blender_{action}_exited"] = True
    evidence = directory / "probe.json"
    if not evidence.is_file() or not 0 < evidence.stat().st_size <= 16_384:
        raise ProbeError("Blender 回读证据缺失或大小异常")
    facts = json.loads(evidence.read_text(encoding="utf-8"))
    required = ("scene_reopened", "mesh", "camera", "material", "png_decoded", "pixels_valid")
    if not isinstance(facts, dict) or not isinstance(facts.get("checks"), dict):
        raise ProbeError("Blender 回读证据格式不正确")
    if any(facts["checks"].get(name) is not True for name in required):
        raise ProbeError("Blender 回读证据存在未通过的检查")
    for name in ("probe.blend", "probe.png"):
        if not (directory / name).is_file() or (directory / name).stat().st_size == 0:
            raise ProbeError(f"检查结果文件缺失或为空：{name}")
    # 具体 Blender 事实只保留在 probe.json；汇总仅引用，不复制检查枚举。
    observations["blender_evidence"] = evidence.name
    logger.info("本地文件检查通过；不代表 Agent 或动物资产验收通过")


async def check_environment(work_dir: Path, settings: Settings) -> Path:
    """装配并运行一次本地检查，保留成功或失败的有限结果。

    :param work_dir: 明确指定的仓库外位置，每次新建独立检查子目录。
    :param settings: 由调用入口加载一次的配置。
    :return: 成功检查的 result.json 路径。
    :raises Exception: 检查或写出失败；已有文件保留，异常不转为成功。
    :raises asyncio.CancelledError: 收尾后继续向调用者传播取消。
    """
    directory, blender = _prepare(work_dir, settings)
    # 即使日志初始化或摘要写入失败，操作者也能定位已经创建的文件。
    print(f"本次检查目录：{directory}", file=sys.stderr)
    observations: dict[str, object] = {
        "host_python_version": platform.python_version(),
        "host_python_executable": sys.executable,
        "blender_executable": str(blender),
    }
    try:
        with diagnostic_log(directory, max_bytes=settings.log_max_bytes, backups=settings.log_backups) as logger:
            try:
                await _inspect(directory, blender, settings, logger, observations)
            except TimeoutError as error:
                logger.warning("%s", error)
                raise
            except Exception:
                # 底层仅传播异常，此边界一次记录完整异常链；文件故障继续向上传播。
                logger.exception("本地检查未通过")
                raise
    except asyncio.CancelledError:
        print(f"检查取消，保留结果：{directory}", file=sys.stderr)
        _save_report(directory, observations, outcome="cancelled", error="检查被取消；不代表远端作业或原生轮次已停止")
        raise
    except Exception as error:
        print(f"检查失败，保留结果：{directory}", file=sys.stderr)
        _save_report(directory, observations, outcome="timed_out" if isinstance(error, TimeoutError) else "failed", error=_error_text(error))
        raise
    return _save_report(directory, observations, outcome="passed")


async def _run_cli(work_dir: Path, settings: Settings) -> Path:
    """将终端停止信号传给同一个检查协程，保留统一收尾路径。

    :param work_dir: 本次命令指定的工作位置。
    :param settings: 启动时加载的环境配置。
    :return: 成功检查的摘要位置。
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()

    def cancel_check() -> None:
        """请求取消当前检查，由其负责自己拥有的进程收尾。"""
        if task is not None:
            task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, cancel_check)
    try:
        return await check_environment(work_dir, settings)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令输入并装配一次检查，不加载服务凭证或开始建模。

    :param argv: 显式参数；省略时读取当前命令行。
    :return: 零表示本地检查通过；一为失败，二为配置错误，130 为取消。
    """
    parser = argparse.ArgumentParser(description="R01 本地环境检查；不启动 Agent 或收费服务")
    parser.add_argument("--work-dir", type=Path, required=True, help="仓库外工作位置；不得使用 API 或照片归档目录")
    parser.add_argument("--blender", type=Path, help="覆盖 VET3D_BLENDER_EXECUTABLE")
    parser.add_argument("--timeout", type=float, help="覆盖每个检查进程的期限（秒），不包括停止收尾")
    args = parser.parse_args(argv)
    overrides: dict[str, object] = {}
    if args.blender is not None:
        overrides["blender_executable"] = args.blender
    if args.timeout is not None:
        overrides["probe_timeout_seconds"] = args.timeout
    try:
        settings = Settings(**overrides)
    except ValidationError as error:
        for item in error.errors(include_input=False, include_url=False):
            print(f"配置错误 {item['loc']}: {item['msg']}", file=sys.stderr)
        return 2
    try:
        report = asyncio.run(_run_cli(args.work_dir, settings))
    except (asyncio.CancelledError, KeyboardInterrupt):
        return 130
    except Exception as error:
        print(f"本地检查未通过：{_error_text(error)}", file=sys.stderr)
        return 1
    print(report)
    return 0
