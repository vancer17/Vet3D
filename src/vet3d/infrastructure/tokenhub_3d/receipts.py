# 文件信息：TokenHub 生成的必要原作业关联。
# 用途：保存受理回执，让原生 Agent 和后续本地命令沿原作业查询、取件。
# 边界：不复制原生会话，不保存输入快照或任务状态；占位只防本入口同路径误重提。
"""保留远端受理事实，回执缺失不解释为没有执行。"""

from contextlib import suppress
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .client import BASE_URL, MODEL, TokenHubClient, TokenHubOutcomeUnknown, TokenHubRejected, validate_image


class ReceiptWriteError(RuntimeError):
    """原服务已回包但无法完成本地记录，调用方必须保留可得原回执。"""

    def __init__(self, response: dict[str, Any]) -> None:
        """保留实际回包供调用边界交接，不通过重新生成弥补存储失败。

        :param response: 客户端已解析的真实受理或拒绝回执，不包含请求图片和凭证。
        """
        super().__init__("原服务已回包，但回执写入失败；请保存返回内容，不重新提交")
        self.response = response


def _record(response: dict[str, Any] | None) -> dict[str, Any]:
    """补齐原服务未回传而查询必需的路由与模型，不复制作业 ID。

    :param response: 原始提交回包；None 仅说明此处没有持久受理事实。
    :return: 本条路线唯一的外部作业关联格式，不是执行账本。
    """
    return {"endpoint": BASE_URL, "model": MODEL, "submission": response}


def _save_response(path: Path, response: dict[str, Any]) -> None:
    """在同目录写完回执后替换占位，不承诺宿主断电后的完整恢复。

    :param path: 此次调用已独占创建的回执位置。
    :param response: 实际原提交回包。
    :raises ReceiptWriteError: 记录失败，异常仍保留已取得回包。
    """
    temporary: Path | None = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=".receipt-", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(_record(response), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    except OSError:
        raise ReceiptWriteError(response) from None
    finally:
        if temporary is not None:
            # 临时文件清理不能遮蔽已经取得但未保存的远端身份。
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def submit_job(client: TokenHubClient, image: Path, receipt: Path) -> dict[str, Any]:
    """独占使用一次回执位置并提交一次请求，任何不明结果都不自动重发。

    原生工具被停止或请求失联时可能只剩 submission=None；占位不是未提交
    证明，也不是跨路径、跨账号的硬限额或服务幂等键。

    :param client: Bootstrap 显式注入的具体客户端。
    :param image: 本次授权的本地单图，不复制或冻结内容。
    :param receipt: 新的仓库外工作文件位置；已有文件不能作为新提交重试。
    :return: 真实提交回包，是否完成仍须按原 ID 查询。
    :raises FileExistsError: 回执位置已占用，不能再次提交。
    :raises ReceiptWriteError: 回包已取得但无法持久保存。
    :raises Exception: 图片、文件或服务失败；已有占位保留，不能推定未执行。
    """
    validate_image(image)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(receipt, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(_record(None), stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    try:
        response = client.submit(image)
    except TokenHubRejected as error:
        _save_response(receipt, error.response)
        raise
    except TokenHubOutcomeUnknown as error:
        if error.response:
            _save_response(receipt, error.response)
        raise
    _save_response(receipt, response)
    return response


def read_job_id(receipt: Path) -> str:
    """从唯一原提交回执取得作业 ID，拒绝缺失、错误或不匹配的关联。

    :param receipt: 本条路线保存的回执文件。
    :return: 真实原作业 id；不是诊断 request_id 或原生 threadId。
    :raises ValueError: 文件结构、服务或模型不符合当前具体接入。
    :raises TokenHubOutcomeUnknown: 没有有效作业身份，不能据此重新提交。
    :raises OSError: 回执不可读取。
    """
    with receipt.open("rb") as stream:
        content = stream.read(1_048_577)
    if len(content) > 1_048_576:
        raise ValueError("回执文件超过本接入的读取范围")
    value = json.loads(content)
    if (
        not isinstance(value, dict) or set(value) != {"endpoint", "model", "submission"}
        or value["endpoint"] != BASE_URL or value["model"] != MODEL
    ):
        raise ValueError("回执路由、模型或结构与当前接入不匹配")
    response = value["submission"]
    if isinstance(response, dict) and response.get("error") and not response.get("id"):
        raise ValueError("原提交回执含服务拒绝事实且没有作业 id，不能查询")
    if not isinstance(response, dict):
        raise TokenHubOutcomeUnknown("回执没有可查询的原作业身份；先核查原结果，不自动重提")
    job_id = response.get("id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise TokenHubOutcomeUnknown("回执未保存有效原作业 id，不能用 request_id 替代")
    return job_id
