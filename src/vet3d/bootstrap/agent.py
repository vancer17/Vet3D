# 文件信息：原生 Agent 的具体配置装配与既有本地入口。
# 用途：在 Bootstrap 解析部署配置与鉴权，显式构造唯一原生会话执行者。
# 边界：不承载建模循环，不持有业务状态，不提供生产隔离或金额硬限额。
"""保留 R02 已有调用入口，并为薄任务应用显式注入同一具体接入。"""

import argparse
import asyncio
from collections.abc import Sequence
import json
import logging
import math
import os
from pathlib import Path
import sys
from typing import Any

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from vet3d.infrastructure.codex_app_server import CodexSession, read_association, session_directory

from .diagnostics import diagnostic_log
from .signals import run_with_signals


class AgentSettings(BaseSettings):
    """仅由原生接入入口加载的部署配置，不改变 R01 配置契约。"""

    model_config = SettingsConfigDict(
        env_prefix="VET3D_AGENT_", env_file=None, frozen=True,
        extra="forbid", hide_input_in_errors=True,
    )
    codex_executable: Path = Field(description="实际接入的 Codex 可执行文件")
    model_catalog: Path = Field(default=Path(__file__).with_name("deepseek-models.json"), description="所选版本可解析的原生模型目录文件")
    model: str = Field(min_length=1, description="明确选择的 DeepSeek 模型标识")



class _Credentials(BaseSettings):
    """只在装配时读取明确的 DeepSeek 鉴权字段，不序列化秘密。"""

    model_config = SettingsConfigDict(
        env_file=None, extra="ignore", frozen=True, hide_input_in_errors=True,
    )
    deepseek_api_key: SecretStr = Field(description="仅交给原生模型客户端的 API 密钥")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls: type[BaseSettings], init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource, dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """显式文件独占鉴权来源，避免宿主同名环境变量切换已授权账号。

        :param settings_cls: Pydantic 当前构造的配置类。
        :param init_settings: 显式构造来源。
        :param env_settings: 未选文件时使用的环境变量来源。
        :param dotenv_settings: 选定的外部文件来源，只解析不执行。
        :param file_secret_settings: 此入口不使用隐式秘密目录。
        :return: 本次唯一选定的来源，不回退到另一账号。
        """
        if getattr(dotenv_settings, "env_file", None) is not None:
            return (init_settings, dotenv_settings)
        return (init_settings, env_settings)



class _ArgumentParser(argparse.ArgumentParser):
    """在入口拒绝无效参数时不回显其原始值。"""

    def error(self, message: str) -> None:
        """将解析错误交给装配入口，省略可能包含凭证的原始参数。

        :param message: argparse 生成的说明；不转储其原始输入。
        :raises ValueError: 参数语法不符合此入口。
        """
        raise ValueError("命令参数无效；使用 --help 查看要求")



def _command(settings: AgentSettings) -> tuple[str, ...]:
    """构造当前具体原生接入参数；秘密不进入命令行或配置文件。

    :param settings: Bootstrap 已加载的配置。
    :return: 直接启动 app-server 的 argv，不经过 shell。
    :raises ValueError: 可执行文件或所选模型目录不适用。
    """
    executable = settings.codex_executable.expanduser().resolve(strict=True)
    catalog = settings.model_catalog.expanduser().resolve(strict=True)
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("Codex 路径不是可执行文件")
    models = json.loads(catalog.read_text(encoding="utf-8"))
    if not isinstance(models, dict) or not isinstance(models.get("models"), list):
        raise ValueError("模型目录缺少原生 models 数组")
    selected = [item for item in models["models"] if isinstance(item, dict) and item.get("slug") == settings.model]
    if len(selected) != 1 or "image" not in selected[0].get("input_modalities", []):
        raise ValueError("R02 所选模型必须在实际模型目录中唯一声明图片输入；仍需实测")
    overrides = {
        "model": settings.model,
        "model_provider": "deepseek",
        "model_catalog_json": str(catalog),
        "model_providers.deepseek.name": "DeepSeek",
        "model_providers.deepseek.base_url": "https://api.deepseek.com",
        "model_providers.deepseek.wire_api": "responses",
        "model_providers.deepseek.env_key": "DEEPSEEK_API_KEY",
        "model_providers.deepseek.requires_openai_auth": False,
        "model_providers.deepseek.supports_websockets": False,
        "web_search": "disabled",
        "shell_environment_policy.exclude": ["DEEPSEEK_API_KEY"],
    }
    arguments = [str(executable), "app-server"]
    for key, value in overrides.items():
        arguments.extend(("-c", f"{key}={json.dumps(value, ensure_ascii=False)}"))
    return tuple(arguments)



def _environment(directory: Path, credential_file: Path | None, *, authenticate: bool) -> dict[str, str]:
    """向原生客户端提供最少主机变量及鉴权，不继承整份宿主环境。

    :param directory: 当前独立实验状态目录，不等于隔离环境。
    :param credential_file: 明确选取的外部 env 文件；省略时只读取环境变量。
    :param authenticate: 只有提交模型轮次才加载凭证；本地历史查询不需要密钥。
    :return: 仅用于启动 app-server 的环境，不写入日志或关联。
    :raises ValueError: 密钥为空或文件不可读取。
    """
    environment = {name: os.environ[name] for name in ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR") if name in os.environ}
    environment["CODEX_HOME"] = str(directory / "native")
    if not authenticate:
        return environment
    if credential_file is not None and not credential_file.is_file():
        raise ValueError("明确指定的鉴权文件不存在")
    credential = _Credentials(_env_file=credential_file)
    key = credential.deepseek_api_key.get_secret_value().strip()
    if not key:
        raise ValueError("DeepSeek 鉴权字段为空")
    environment["DEEPSEEK_API_KEY"] = key
    return environment



def assemble_agent(
    directory: Path, settings: AgentSettings, *, credential_file: Path | None,
    authenticate: bool, logger: logging.Logger,
) -> CodexSession:
    """从明确配置构造具体会话，不在装配期间启动进程或提交目标。

    :param directory: 调用方持锁的会话目录，不构成隔离边界。
    :param settings: 只由 Bootstrap 加载的原生配置。
    :param credential_file: 明确外部鉴权来源；查询不读取它。
    :param authenticate: 仅模型提交需要加载鉴权。
    :param logger: 已初始化的有界诊断输出。
    :return: 可注入应用函数的一次操作会话，不向应用传递 Settings。
    :raises ValueError: 可执行文件、模型目录或凭证不适用。
    """
    command = _command(settings)
    environment = _environment(directory, credential_file, authenticate=authenticate)
    key = environment.get("DEEPSEEK_API_KEY")
    return CodexSession(
        command, directory=directory, environment=environment, model=settings.model,
        logger=logger, secrets_to_hide=(key,) if key else (),
    )


async def run_agent(
    directory: Path, settings: AgentSettings, *, create: bool, prompt: str | None,
    images: tuple[Path, ...], timeout_seconds: float, credential_file: Path | None,
    logger: logging.Logger,
) -> dict[str, Any]:
    """为已有本地原生调用装配一次操作，执行职责由具体接入单处维护。

    :param directory: 调用方持锁的仓库外会话目录。
    :param settings: 入口明确加载的配置，不传入任务应用层。
    :param create: 是否创建新会话；查询不能创建。
    :param prompt: 明确目标；None 只查询原生摘要。
    :param images: 本轮选中的真实图片文件。
    :param timeout_seconds: 本轮期限，不超过 900 秒，不是金额硬上限。
    :param credential_file: 外部鉴权来源；查询不读取凭证。
    :param logger: 集中初始化的诊断输出。
    :return: 已有 R02 入口消费的原生事实，不转换为业务验收。
    :raises Exception: 校验、接入或停止失败，不自动重发。
    :raises asyncio.CancelledError: 原生收尾后传播取消。
    """
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 900:
        raise ValueError("轮次期限必须为有限正数且不超过 900 秒")
    if prompt is None and (create or images):
        raise ValueError("查询不能创建会话或提交图片")
    if prompt is not None and not prompt.strip():
        raise ValueError("目标不能为空")
    for path in images:
        if not path.is_file():
            raise ValueError("图片文件不存在")
    session = assemble_agent(
        directory, settings, credential_file=credential_file,
        authenticate=prompt is not None, logger=logger,
    )
    if prompt is None:
        return await session.inspect()
    return await session.execute(
        create=create, prompt=prompt, images=images, timeout_seconds=timeout_seconds,
    )


def agent_main(argv: Sequence[str] | None = None) -> int:
    """运行一次显式实验输入或原生查询，不自动重试业务提交。

    :param argv: 明确的命令行参数；省略时读取当前命令行。
    :return: 0 为原生 completed／查询成功，1 为失败或未知，2 为输入错误，130 为取消。
    """
    parser = _ArgumentParser(description="R02 本机原生 Agent 实验；无生产隔离或金额硬限额")
    parser.add_argument("action", choices=("start", "continue", "inspect"))
    parser.add_argument("--session-dir", type=Path, required=True)
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--model-catalog", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--credential-file", type=Path)
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--image", type=Path, action="append", default=[])
    parser.add_argument("--timeout", type=float, default=900.0, help="本轮秒数；不包含停止收尾，不是金额硬上限")
    try:
        args = parser.parse_args(argv)
        if not 0 < args.timeout <= 900:
            raise ValueError("本轮期限必须为有限正数且不超过 900 秒")
        if (args.action == "inspect") != (args.prompt_file is None):
            raise ValueError("start／continue 必须提供目标文件；inspect 不提交目标")
        if args.action == "inspect" and args.image:
            raise ValueError("inspect 不接受图片输入")
        prompt = None if args.prompt_file is None else args.prompt_file.read_text(encoding="utf-8")
        if prompt is not None and not prompt.strip():
            raise ValueError("目标不能为空")
        for path in args.image:
            if not path.is_file():
                raise ValueError("图片文件不存在")
        overrides = {name: value for name, value in (("codex_executable", args.codex), ("model_catalog", args.model_catalog), ("model", args.model)) if value is not None}
        settings = AgentSettings(**overrides)
        with session_directory(args.session_dir, create=args.action == "start") as directory:
            print(f"实验目录：{directory}；原生工具具有本机权限，目录不是隔离边界", file=sys.stderr)
            with diagnostic_log(directory, max_bytes=1_048_576, backups=2) as logger:
                try:
                    result = asyncio.run(run_with_signals(run_agent(
                        directory=directory, settings=settings, create=args.action == "start",
                        prompt=prompt, images=tuple(args.image), timeout_seconds=args.timeout,
                        credential_file=args.credential_file, logger=logger,
                    )))
                except Exception:
                    logger.exception("原生接入未完成；保留原生记录与工作文件，不自动重发")
                    raise
        print(json.dumps(result, ensure_ascii=False))
        return 0 if args.action == "inspect" or result["status"] == "completed" else 1
    except ValidationError as error:
        for item in error.errors(include_input=False, include_url=False):
            print(f"配置错误 {item['loc']}: {item['msg']}", file=sys.stderr)
        return 2
    except TimeoutError:
        print("原生等待超时；停止事实见诊断，文件保留，不自动重发", file=sys.stderr)
        return 1
    except (ValueError, OSError) as error:
        print(f"输入或文件失败：{type(error).__name__}；已有目录和原生记录保留", file=sys.stderr)
        return 2
    except (asyncio.CancelledError, KeyboardInterrupt):
        print("宿主已取消；具体原生停止事实见诊断，文件保留", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"原生接入未完成：{type(error).__name__}；请查阅有界诊断与原生会话", file=sys.stderr)
        return 1
