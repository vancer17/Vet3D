# 文件信息：R03 应用级任务的本地装配入口。
# 用途：接收明确要求或结果查询，装配具体会话并输出彼此独立的事实。
# 边界：不提供 HTTP、任务数据库、业务验收或按身份远程取消，不解释建模修法。
"""把本地调用接到薄任务应用；设置、凭证、日志与信号留在 Bootstrap。"""

import asyncio
from collections.abc import Sequence
from dataclasses import asdict
import json
import math
from pathlib import Path
import sys

from pydantic import ValidationError

from vet3d.infrastructure.codex_app_server import session_directory
from vet3d.tasks import TaskInput, inspect_task_result, run_task, validate_image_files, validate_references

from .agent import AgentSettings, _ArgumentParser, assemble_agent
from .diagnostics import diagnostic_log
from .signals import run_with_signals


def task_main(argv: Sequence[str] | None = None) -> int:
    """执行一次任务输入或一页结果查询，不重试模型提交。

    :param argv: 明确命令行参数；省略时使用当前进程参数。
    :return: 0 表示原生 completed 或查询完成，1 表示原生失败或未知，
        2 表示输入或配置失败，130 表示取消并已完成原生收尾；均不是验收结论。
    """
    parser = _ArgumentParser(description="R03 本地任务接口；文件可读和原生完成均不代表业务验收")
    parser.add_argument("action", choices=("start", "continue", "query"))
    parser.add_argument("--session-dir", type=Path, required=True)
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--model-catalog", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--credential-file", type=Path)
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--image", type=Path, action="append", default=[])
    parser.add_argument("--expect-file", action="append", default=[], help="工作目录内明确文件引用；查询只观察这些文件")
    parser.add_argument("--source", help="本次要求或评估事实的来源说明，不是授权凭证")
    parser.add_argument("--timeout", type=float, help="单轮秒数，默认 900；不包含收尾，不是金额硬上限")
    parser.add_argument("--turn-id", help="query 必需的原生轮次身份")
    parser.add_argument("--cursor", help="原生上一页游标；每次 query 只读取一页")
    try:
        args = parser.parse_args(argv)
        references = tuple(args.expect_file)
        validate_references(references)
        task: TaskInput | None = None
        timeout = 900.0 if args.timeout is None else args.timeout
        if args.action == "query":
            if not args.turn_id or not args.turn_id.strip() or args.cursor == "":
                raise ValueError("query 必须指定非空原生轮次，游标只能省略或使用原回包")
            if args.prompt_file is not None or args.image or args.source is not None or args.timeout is not None:
                raise ValueError("query 不接受任务输入、来源或轮次期限")
        else:
            if args.prompt_file is None or args.turn_id is not None or args.cursor is not None:
                raise ValueError("start／continue 需要目标文件，不接受查询轮次或游标")
            if not math.isfinite(timeout) or not 0 < timeout <= 900:
                raise ValueError("轮次期限必须为有限正数且不超过 900 秒")
            task = TaskInput(
                instructions=args.prompt_file.read_text(encoding="utf-8"),
                images=tuple(path.expanduser().resolve() for path in args.image),
                deliverables=references,
                source="用户要求" if args.source is None else args.source,
            )
            validate_image_files(task.images)
        overrides = {name: value for name, value in (
            ("codex_executable", args.codex), ("model_catalog", args.model_catalog), ("model", args.model),
        ) if value is not None}
        settings = AgentSettings(**overrides)
        with session_directory(args.session_dir, create=args.action == "start") as directory:
            print(f"实验目录：{directory}；原生工具具有本机权限，目录不是隔离边界", file=sys.stderr)
            with diagnostic_log(directory, max_bytes=1_048_576, backups=2) as logger:
                try:
                    session = assemble_agent(
                        directory, settings, credential_file=args.credential_file,
                        authenticate=args.action != "query", logger=logger,
                    )
                    if task is None:
                        result = asyncio.run(run_with_signals(inspect_task_result(
                            session, args.turn_id, references=references, cursor=args.cursor,
                        )))
                        exit_code = 0
                    else:
                        result = asyncio.run(run_with_signals(run_task(
                            task, session, create=args.action == "start", timeout_seconds=timeout,
                        )))
                        exit_code = 0 if result.native_result["status"] == "completed" else 1
                except Exception:
                    logger.exception("任务接入未完成；保留原生记录与工作文件，不自动重发")
                    raise
        print(json.dumps(asdict(result), ensure_ascii=False))
        return exit_code
    except ValidationError as error:
        for item in error.errors(include_input=False, include_url=False):
            print(f"配置错误 {item['loc']}: {item['msg']}", file=sys.stderr)
        return 2
    except TimeoutError:
        print("任务等待超时；停止事实见诊断，文件保留，不自动重发", file=sys.stderr)
        return 1
    except (ValueError, OSError) as error:
        print(f"输入或文件失败：{type(error).__name__}；已有目录和原生记录保留", file=sys.stderr)
        return 2
    except (asyncio.CancelledError, KeyboardInterrupt):
        print("宿主已取消；具体原生停止事实见诊断，文件保留", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"任务接入未完成：{type(error).__name__}；请查阅有界诊断与原生会话", file=sys.stderr)
        return 1
