# 文件信息：腾讯 TokenHub Hi3D 的具体同步 HTTP 客户端。
# 用途：提交当前单图档位、沿原作业查询，并保留明确拒绝与受理不明的区别。
# 边界：不读配置、不重试、不调度建模、不取件；图片签名检查不等于真实解码。
"""实现公开 TokenHub 协议，不迁入桌面账号代理或另一套 Agent 循环。"""

import base64
from email.message import Message
import http.client
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
from typing import Any, BinaryIO, NoReturn
import urllib.error
import urllib.parse
import urllib.request


BASE_URL = "https://tokenhub.tencentmaas.com"
MODEL = "hi3d-3.0"
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_MAX_RESPONSE_BYTES = 1024 * 1024
# 官方文档列出 processing；实际查询也返回过 in_progress，保留两者原值。
_STATUSES = frozenset(("queued", "processing", "in_progress", "completed", "failed"))


class TokenHubError(Exception):
    """表示本地接入或查询失败，不由失败推导原作业没有执行。"""

    def __init__(
        self, message: str, *, response: dict[str, Any] | None = None,
        http_status: int | None = None,
    ) -> None:
        """保存有限诊断，禁止将原始 HTTP 正文放进异常。

        :param message: 客户端形成的诊断，不包含原始请求或凭证。
        :param response: 已移除敏感内容的有限回执字段。
        :param http_status: 实际取得的 HTTP 状态；没有回执时为 None。
        """
        self.response = response if response is not None else {}
        self.http_status = http_status
        super().__init__(message)


class TokenHubRejected(TokenHubError):
    """表示服务明确拒绝请求或报告作业失败，包括 HTTP 200 的业务错误。"""

    def __init__(self, response: dict[str, Any], http_status: int) -> None:
        """提供受控业务错误字段，供调用者保留失败依据。

        :param response: 已过滤的错误、作业或请求关联字段，不是原始响应。
        :param http_status: 实际响应状态，不由业务错误推测。
        """
        super().__init__(
            f"TokenHub 明确拒绝或作业失败（HTTP {http_status}）："
            f"{json.dumps(response, ensure_ascii=False)}",
            response=response, http_status=http_status,
        )


class TokenHubOutcomeUnknown(TokenHubError):
    """表示提交可能已受理但未取得可靠回执；调用者不能自动重提。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """拒绝将携带鉴权的请求转发至重定向目标。"""

    def redirect_request(
        self, req: urllib.request.Request, fp: BinaryIO, code: int,
        msg: str, headers: Message, newurl: str,
    ) -> None:
        """阻止所有重定向，由 HTTP 错误路径保留原响应状态。

        :param req: 原始请求，不检查或输出其鉴权。
        :param fp: 原始响应流，由 urllib 负责关闭。
        :param code: 实际重定向状态。
        :param msg: 原始说明，不输出。
        :param headers: 原响应头，不输出。
        :param newurl: 未被访问的目标，不输出签名 URL。
        :return: None，明确禁止后续请求。
        """
        return None


def _read_image(path: Path) -> bytes:
    """有界读取本次实际图片，拒绝特殊文件与不支持的签名。

    :param path: 本次调用选择的文件，不生成快照或内容指纹。
    :return: 至多 20 MiB 的实际输入字节，仍未进行图片解码。
    :raises ValueError: 文件不可读、非普通文件、大小或签名不符合要求。
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= _MAX_IMAGE_BYTES:
                raise ValueError("图片必须是非空且不超过 20 MiB 的普通文件")
            content = stream.read(_MAX_IMAGE_BYTES + 1)
    except OSError:
        raise ValueError("图片无法作为普通文件读取") from None
    if not 0 < len(content) <= _MAX_IMAGE_BYTES:
        raise ValueError("实际读取的图片为空或超过 20 MiB")
    if not (
        content.startswith(b"\x89PNG\r\n\x1a\n")
        or content.startswith(b"\xff\xd8\xff")
        or (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP")
    ):
        raise ValueError("仅接收具有 PNG、JPEG 或 WebP 签名的图片；签名不证明可解码")
    return content


def validate_image(path: Path) -> None:
    """供提交入口在预留回执位置前检查图片，不冻结随后使用的内容。

    :param path: 用户选择的实际图片路径。
    :raises ValueError: 普通文件、非空、大小或签名检查失败。
    """
    _read_image(path)


def _invalid_constant(value: str) -> NoReturn:
    """拒绝 JSON 标准之外的浮点常量，不把坏回包当作有效事实。

    :param value: 解码器识别的非标准常量，不转储。
    :raises ValueError: 响应不是标准 JSON。
    """
    raise ValueError("响应含非标准 JSON 常量")


class TokenHubClient:
    """直接使用一个 TokenHub 账号和固定 Hi3D 档位，不持有业务任务状态。"""

    def __init__(
        self, api_key: str, *, base_url: str = BASE_URL,
        timeout_seconds: float = 30.0, logger: logging.Logger,
    ) -> None:
        """接收装配提供的依赖，建立不继承宿主代理的具体传输。

        :param api_key: 明确账号的凭证，只写入 Authorization 请求头。
        :param base_url: 当前选定的广州端点；其他地址不属于本期已装配路线。
        :param timeout_seconds: 单次网络操作超时，不是整个远端作业的期限。
        :param logger: 已集中初始化的有界日志，不记录原始载荷。
        :raises ValueError: 地址、密钥或超时不符合此入口约定。
        """
        if not isinstance(api_key, str) or not api_key or any(not 33 <= ord(char) <= 126 for char in api_key):
            raise ValueError("TokenHub 凭证必须为非空且无空白控制字符的 ASCII 文本")
        if base_url != BASE_URL:
            raise ValueError("本期 TokenHub 客户端仅接入已选定的广州端点")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("TokenHub 网络超时必须为有限正数")
        self._api_key = api_key
        self._base_url = BASE_URL
        self._timeout = timeout_seconds
        self._logger = logger
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def _safe_text(self, text: str) -> str:
        """过滤已知密钥、URL 和大段编码内容，再限制单字段长度。

        :param text: 服务错误中的文本，不用于修改成功响应。
        :return: 最多 1000 字符的诊断，不保留签名 URL 或图片 Base64。
        """
        cleaned = text.replace(self._api_key, "[凭证已移除]")
        cleaned = re.sub(r"(?:https?://|data:)[^\s<>\"']+", "[URL或内联数据已移除]", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"[A-Za-z0-9+/]{96,}={0,2}", "[长编码内容已移除]", cleaned)
        return cleaned[:1000]

    def _diagnostic(self, response: dict[str, Any]) -> dict[str, Any]:
        """只保留错误与必要关联，不复制响应数据、输入或签名取件链接。

        :param response: 有界解码后的原服务对象。
        :return: 错误 code/message/type 和有限关联字段的安全投影。
        """
        result: dict[str, Any] = {}
        for field in ("id", "object", "status", "request_id"):
            value = response.get(field)
            if isinstance(value, str):
                result[field] = self._safe_text(value)
        error = response.get("error")
        if isinstance(error, dict):
            safe_error: dict[str, Any] = {}
            for field in ("code", "message", "type"):
                value = error.get(field)
                if isinstance(value, str):
                    safe_error[field] = self._safe_text(value)
                elif type(value) is int:
                    safe_error[field] = value
            result["error"] = safe_error
        return result

    def _fail(
        self, message: str, *, submitting: bool, response: dict[str, Any] | None = None,
        http_status: int | None = None,
    ) -> NoReturn:
        """按当前操作区别提交未知与只读查询失败，不重新发送。

        :param message: 本地形成的说明，不含原始异常文本。
        :param submitting: 该请求是否可能创建收费作业。
        :param response: 已取得但不足以判定成功的对象。
        :param http_status: 已取得的 HTTP 状态。
        :raises TokenHubOutcomeUnknown: 创建请求的结果无法可靠判断。
        :raises TokenHubError: 查询或目录请求未完成。
        """
        failure = TokenHubOutcomeUnknown if submitting else TokenHubError
        raise failure(
            message, response=self._diagnostic(response or {}), http_status=http_status,
        ) from None

    def _request(
        self, path: str, payload: dict[str, Any] | None = None, *, submitting: bool = False,
    ) -> tuple[dict[str, Any], int]:
        """只发送一次 HTTP 请求，有界读取并解释完整业务错误。

        :param path: 本客户端固定的 API 路径。
        :param payload: 本次 JSON 参数；None 表示 GET，不输出正文。
        :param submitting: 请求是否可能创建远端作业。
        :return: 有效 JSON 对象与实际 HTTP 状态。
        :raises TokenHubRejected: 明确 HTTP 拒绝或 HTTP 200 业务错误。
        :raises TokenHubOutcomeUnknown: 提交断连、服务器异常或回包不可靠。
        :raises TokenHubError: 查询或目录传输、协议失败。
        """
        data = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
        request = urllib.request.Request(
            self._base_url + path, data=data, method="GET" if data is None else "POST",
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json", "Accept": "application/json"},
        )
        http_status: int | None = None
        self._logger.info("TokenHub 请求开始：%s %s", request.method, path)
        try:
            try:
                response = self._opener.open(request, timeout=self._timeout)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                http_status = response.status
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException):
            self._fail("TokenHub 网络请求未取得完整回执；不自动重发", submitting=submitting, http_status=http_status)
        self._logger.info("TokenHub 已收到 HTTP 回执：%s %s", path, http_status)
        if len(raw) > _MAX_RESPONSE_BYTES:
            self._fail("TokenHub 响应超过 1 MiB 上限", submitting=submitting, http_status=http_status)
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant)
        except (ValueError, UnicodeError, RecursionError):
            body = None
        if not isinstance(body, dict):
            if http_status is not None and 400 <= http_status < 500:
                raise TokenHubRejected({}, http_status)
            self._fail("TokenHub 回执不是有效 JSON 对象", submitting=submitting, http_status=http_status)
        # 服务可能在错误中回显本次输入；即使短图片编码也按已知值移除。
        if payload is not None and isinstance(payload.get("image_base64"), str) and isinstance(body.get("error"), dict):
            for field in ("code", "message", "type"):
                value = body["error"].get(field)
                if isinstance(value, str):
                    body["error"][field] = value.replace(payload["image_base64"], "[图片数据已移除]")
        if http_status is None or not 200 <= http_status < 300:
            if submitting and (http_status is None or http_status >= 500 or 300 <= http_status < 400):
                self._fail("TokenHub 提交未取得可靠受理回执；不自动重发", submitting=True, response=body, http_status=http_status)
            raise TokenHubRejected(self._diagnostic(body), http_status or 0)
        if body.get("error") is not None:
            if not isinstance(body["error"], dict) or not body["error"]:
                self._fail("TokenHub 错误对象无效", submitting=submitting, response=body, http_status=http_status)
            raise TokenHubRejected(self._diagnostic(body), http_status)
        return body, http_status

    def models(self) -> dict[str, Any]:
        """查询真实账号可见的模型目录，不创建生成作业。

        :return: 原始有界目录对象，不由目录存在推定生成效果已通过。
        :raises TokenHubError: 服务拒绝、连接失败或目录回执无效。
        """
        body, status = self._request("/v1/models")
        items = body.get("data")
        if body.get("object") != "list" or not isinstance(items, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"].strip()
            for item in items
        ):
            self._fail("TokenHub 模型目录回执无效", submitting=False, response=body, http_status=status)
        return body

    def _check_job(
        self, body: dict[str, Any], http_status: int, *, submitting: bool,
        job_id: str | None = None,
    ) -> None:
        """校验最少作业契约，未知状态或身份不解释为成功。

        :param body: 服务原始对象，不用于复制业务状态。
        :param http_status: 实际 HTTP 状态。
        :param submitting: 是否正在处理创建回执。
        :param job_id: 查询所使用的原标识；查询回包允许省略 id。
        :raises TokenHubError: 对象、状态、身份或完成下载链接不可靠。
        """
        identity = body.get("id")
        state = body.get("status")
        if (
            body.get("object") != "3d_job" or not isinstance(state, str) or state not in _STATUSES
            or (submitting and (
                not isinstance(identity, str) or not identity.strip() or len(identity) > 1024
                or any(ord(char) < 32 or ord(char) == 127 for char in identity)
            ))
            or (not submitting and "id" in body and identity != job_id)
        ):
            self._fail("TokenHub 作业回执的对象、身份或状态无效", submitting=submitting, response=body, http_status=http_status)
        if body["status"] == "failed":
            raise TokenHubRejected(self._diagnostic(body), http_status)
        if not submitting and body["status"] == "completed":
            data = body.get("data")
            url = data.get("url") if isinstance(data, dict) else None
            if not isinstance(url, str) or not url:
                self._fail("TokenHub 完成回执缺少下载 URL", submitting=False, response=body, http_status=http_status)
            try:
                parsed = urllib.parse.urlsplit(url)
                valid = (
                    parsed.scheme in ("http", "https") and bool(parsed.hostname)
                    and parsed.username is None and parsed.password is None
                    and not any(char.isspace() for char in url)
                )
            except ValueError:
                valid = False
            if not valid:
                self._fail("TokenHub 完成回执下载 URL 无效", submitting=False, response=body, http_status=http_status)

    def submit(self, image: Path) -> dict[str, Any]:
        """提交一次选定图片生成几何与 PBR 纹理，不自动补图或重试。

        :param image: 本次实际单图；签名检查不保证服务能解码或生成动物。
        :return: 含真实作业 id 的原回执，排队或完成都不代表动物验收。
        :raises ValueError: 发送前的本地图片检查失败。
        :raises TokenHubRejected: 服务明确拒绝或报告作业失败。
        :raises TokenHubOutcomeUnknown: 可能已经提交，必须保留未知而非再提交。
        """
        content = _read_image(image)
        body, status = self._request("/v1/api/3d/submit", {
            "model": MODEL, "request_type": 3, "resolution": "2048quality",
            "pbr": 1, "format": 2, "image_base64": base64.b64encode(content).decode("ascii"),
        }, submitting=True)
        self._check_job(body, status, submitting=True)
        return body

    def query(self, job_id: str) -> dict[str, Any]:
        """沿原服务标识查询一次，不轮询、不替换原作业、不伪造取消。

        :param job_id: 提交回执中的真实 id，不是 request_id 或原生 threadId。
        :return: 当前原始回执；完成链接仍需另行取件与核验。
        :raises ValueError: 查询身份为空或含控制字符。
        :raises TokenHubError: 服务拒绝、查询失败或回执不可靠。
        """
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 1024 or any(ord(char) < 32 or ord(char) == 127 for char in job_id):
            raise ValueError("TokenHub 查询需要非空且无控制字符的原作业 id")
        body, status = self._request("/v1/api/3d/query", {"model": MODEL, "id": job_id})
        self._check_job(body, status, submitting=False, job_id=job_id)
        return body
