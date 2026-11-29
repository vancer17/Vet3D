# 文件信息：R04 TokenHub Hi3D 的具体本地装配入口。
# 用途：读取指定鉴权文件，注入具体客户端，交付原回执、查询事实或粗模文件。
# 边界：由原生工具拥有此命令进程；不创建 Agent 循环、后台作业或费用控制平台。
"""供原生 Agent 和操作者使用的单次生成服务命令。"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import json
import logging
import math
from pathlib import Path
import sys
from typing import Any

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from vet3d.infrastructure.tokenhub_3d import (
    BASE_URL, MODEL, ReceiptWriteError, TokenHubClient, TokenHubError,
    TokenHubOutcomeUnknown, TokenHubRejected, fetch_glb, read_job_id, submit_job,
)

from .agent import _ArgumentParser
from .diagnostics import _BoundedFormatter


class _TokenHubCredentials(BaseSettings):
    """只解析明确文件中的当前服务凭据，不回退到宿主的其他账号。"""

    model_config = SettingsConfigDict(
        env_prefix="TOKENHUB_", env_file=None, extra="ignore", frozen=True,
        hide_input_in_errors=True,
    )
    api_key: SecretStr = Field(description="只交给 TokenHub 请求客户端的鉴权密钥")
    base_url: str = Field(default=BASE_URL, description="此次已授权的 TokenHub 广州服务地址")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls: type[BaseSettings], init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource, dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """让明确文件独占来源，不将其他环境变量用于本次鉴权。

        :param settings_cls: 当前构造的配置类。
        :param init_settings: 显式参数来源。
        :param env_settings: 宿主环境来源，本入口不采用。
        :param dotenv_settings: 明确文件的解析来源，不执行文件内容。
        :param file_secret_settings: 隐式秘密目录来源，本入口不采用。
        :return: 实际选用的显式来源。
        """
        return (init_settings, dotenv_settings)


def assemble_generation(
    credential_file: Path, *, timeout_seconds: float, logger: logging.Logger,
) -> TokenHubClient:
    """由装配边界读取鉴权，向具体客户端注入本次必需依赖。

    :param credential_file: 明确的外部文件，不复制进源码或任务目录。
    :param timeout_seconds: 单次网络等待限制，不是远端任务期限或费用上限。
    :param logger: 已初始化的有界诊断输出。
    :return: 只支持本次选定路线的具体客户端，不在此请求服务。
    :raises ValueError: 凭证、端点或期限不满足当前授权路线。
    """
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 120:
        raise ValueError("网络等待期限须为有限正数且不超过 120 秒")
    if not credential_file.is_file():
        raise ValueError("明确指定的 TokenHub 鉴权文件不存在")
    settings = _TokenHubCredentials(_env_file=credential_file)
    if settings.base_url != BASE_URL:
        raise ValueError("鉴权文件端点与本次选定广州路线不同，不自动切换")
    key = settings.api_key.get_secret_value().strip()
    if not key:
        raise ValueError("TokenHub 鉴权字段为空")
    return TokenHubClient(key, base_url=settings.base_url, timeout_seconds=timeout_seconds, logger=logger)


@contextmanager
def _generation_log() -> Iterator[logging.Logger]:
    """将有限诊断交给命令拥有者，不让多个工具进程争用同一轮转文件。

    :yield: 仅输出到 stderr 的 Logger；原生完整工具记录仍由原生运行时保存。
    """
    logger = logging.Logger("vet3d.generation", level=logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_BoundedFormatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    try:
        yield logger
    finally:
        logger.removeHandler(handler)
        handler.close()


def _query_summary(response: dict[str, Any], job_id: str) -> dict[str, Any]:
    """对命令消费者投影查询事实，省略不需打印的临时签名地址。

    :param response: 当前原服务查询回包，未写成另一份任务状态。
    :param job_id: 从原提交回执单向取得的真实作业身份。
    :return: 当前观察结果，不作为验收或下一次提交依据。
    """
    return {
        "model": MODEL, "id": job_id,
        **{name: response[name] for name in (
            "status", "request_id", "created_at", "completed_at", "result_credit_consumed",
        ) if name in response},
    }


def _submission_summary(response: dict[str, Any]) -> dict[str, Any]:
    """输出恢复关联所需事实，完整成功回包只保留在原回执文件中。

    :param response: 原提交回包或客户端已经收窄的错误事实。
    :return: 不含临时下载地址的身份、状态和错误信息。
    """
    return {name: response[name] for name in (
        "id", "object", "status", "request_id", "created_at", "completed_at",
        "result_credit_consumed", "error",
    ) if name in response}


def generation_main(argv: Sequence[str] | None = None) -> int:
    """执行一次模型查询、提交、原作业查询或取件，不安排建模和自动重提。

    :param argv: 明确命令参数；省略时读取当前进程参数。
    :return: 0 为该技术动作完成，1 为服务或取件失败，2 为输入或本地文件错误，
        3 为提交受理或保存不明，130 为收到键盘中断；均不是资产验收。
    """
    parser = _ArgumentParser(description="TokenHub Hi3D 单图 GLB 接入；本地停止不取消远端收费作业")
    parser.add_argument("action", choices=("models", "submit", "query", "download"))
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, help="本次生成原回执；submit 必须为新文件")
    parser.add_argument("--image", type=Path, help="submit 使用的一张授权照片")
    parser.add_argument("--output", type=Path, help="download 的新 GLB 文件，不覆盖已有文件")
    parser.add_argument("--timeout", type=float, default=30.0, help="单次网络等待秒数，不是远端任务期限")
    try:
        args = parser.parse_args(argv)
        if (args.receipt is not None) != (args.action != "models"):
            raise ValueError("模型查询不接收回执，其余动作必须指定原回执位置")
        if (args.image is not None) != (args.action == "submit"):
            raise ValueError("仅 submit 必须提供一张图片")
        if (args.output is not None) != (args.action == "download"):
            raise ValueError("仅 download 必须提供新 GLB 输出位置")
        with _generation_log() as logger:
            client = assemble_generation(args.credential_file, timeout_seconds=args.timeout, logger=logger)
            try:
                logger.info("开始具体生成服务动作 action=%s model=%s", args.action, MODEL)
                if args.action == "models":
                    models = client.models()
                    matches = [entry for entry in models["data"] if entry["id"] == MODEL]
                    result = {"requested_model": MODEL, "matches": matches}
                    code = 0 if matches else 1
                elif args.action == "submit":
                    response = submit_job(client, args.image, args.receipt)
                    result = {"receipt": str(args.receipt.resolve()), "submission": _submission_summary(response)}
                    code = 1 if response.get("status") == "failed" else 0
                else:
                    job_id = read_job_id(args.receipt)
                    response = client.query(job_id)
                    result = _query_summary(response, job_id)
                    code = 1 if response["status"] == "failed" else 0
                    if args.action == "download":
                        if response["status"] != "completed":
                            logger.warning("原作业尚无可取件的成功结果，不重新生成")
                            code = 1
                        else:
                            target = fetch_glb(response["data"]["url"], args.output, logger=logger, timeout_seconds=args.timeout)
                            result["file"] = str(target.resolve())
                            result["size_bytes"] = target.stat().st_size
                logger.info("具体动作结束 action=%s；执行、文件和业务验收仍分别判断", args.action)
            except (TokenHubError, ReceiptWriteError, ValueError, OSError, RuntimeError):
                raise
            except Exception:
                logger.exception("生成接入异常；保留已知回执和文件，不自动重提")
                raise
        print(json.dumps(result, ensure_ascii=False))
        return code
    except ReceiptWriteError as error:
        print(json.dumps({"receipt_write_failed": True, "submission": _submission_summary(error.response)}, ensure_ascii=False))
        print(str(error), file=sys.stderr)
        return 3
    except TokenHubOutcomeUnknown as error:
        print(f"受理或原作业身份不明：{error}；保留回执，不重新提交", file=sys.stderr)
        return 3
    except TokenHubRejected as error:
        print(json.dumps({"http_status": error.http_status, "response": error.response}, ensure_ascii=False))
        print(f"服务明确拒绝：{error}", file=sys.stderr)
        return 1
    except TokenHubError as error:
        print(json.dumps({"http_status": error.http_status, "response": error.response}, ensure_ascii=False))
        print(f"服务查询或协议失败：{error}；本地失败不表示远端已停止", file=sys.stderr)
        return 1
    except (TimeoutError, RuntimeError) as error:
        print(f"服务或取件失败：{error}；本地失败不表示远端已停止", file=sys.stderr)
        return 1
    except ValidationError as error:
        for item in error.errors(include_input=False, include_url=False):
            print(f"配置错误 {item['loc']}: {item['msg']}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as error:
        print(f"输入或文件失败：{type(error).__name__}；已有回执和文件保留", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("本地命令中断；远端作业停止未确认，沿已有回执核查", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"生成接入失败：{type(error).__name__}；不重新提交", file=sys.stderr)
        return 1
