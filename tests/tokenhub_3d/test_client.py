# 文件信息：TokenHub Hi3D 具体客户端的机械契约测试。
# 用途：用本地传输替身核对档位、错误回执、敏感内容与不重复提交。
# 边界：不访问真实 API，不证明账号权限、生成效果或真实动物质量。
"""覆盖已选公开协议，不以替身模拟生成服务的质量结论。"""

import base64
from email.message import Message
import http.client
import io
import json
import logging
from logging.handlers import BufferingHandler
import os
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from vet3d.infrastructure.tokenhub_3d import (
    BASE_URL,
    MODEL,
    TokenHubClient,
    TokenHubError,
    TokenHubOutcomeUnknown,
    TokenHubRejected,
    validate_image,
)


class _Response(io.BytesIO):
    """提供确定的本地 HTTP 响应流，不启动服务器。"""

    def __init__(self, body: dict[str, Any] | bytes, status: int = 200) -> None:
        """将有限测试对象转换为 urllib 可消费的字节流。

        :param body: 测试 JSON 对象或故意损坏的字节。
        :param status: 模拟的实际 HTTP 状态。
        """
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
        self.status = status
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        """记录读取上界，避免测试替身掩盖无界响应读取。

        :param size: 客户端要求的最大读取字节数。
        :return: 当前流的有限字节。
        """
        self.read_sizes.append(size)
        return super().read(size)


class _Opener:
    """按明确序列返回响应或异常，并记录真实构造的请求。"""

    def __init__(self, responses: list[_Response | BaseException]) -> None:
        """保存当前用例的固定回包，不具有真实网络能力。

        :param responses: 本次用例允许的有限请求结果。
        """
        self.responses = responses
        self.requests: list[urllib.request.Request] = []
        self.timeouts: list[float] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _Response:
        """消费一个机械回包；多余请求直接使测试失败。

        :param request: 客户端构造的真实请求对象。
        :param timeout: 本次网络操作期限。
        :return: 本地响应流。
        :raises BaseException: 当前场景要求模拟的传输失败。
        """
        self.requests.append(request)
        self.timeouts.append(timeout)
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class TokenHubClientTests(unittest.TestCase):
    """验证公开契约、受理不明及有限诊断，不执行真实服务。"""

    def setUp(self) -> None:
        """准备独立图片文件和仅在测试内存在的合成凭证。"""
        self.temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.image = self.root / "photo.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\nmechanical-signature-only")
        self.key = "synthetic-tokenhub-secret"
        self.capture = BufferingHandler(100)
        self.logger = logging.Logger("tokenhub-client-test", logging.DEBUG)
        self.logger.addHandler(self.capture)

    def tearDown(self) -> None:
        """删除本地用例文件，不触及实验或归档资料。"""
        self.temporary.cleanup()

    def _client(self, responses: list[_Response | BaseException]) -> tuple[TokenHubClient, _Opener]:
        """把具体 urllib 构造点替换为不会访问网络的本地 opener。

        :param responses: 本次调用的固定机械结果。
        :return: 显式装配的客户端及请求观察者。
        """
        opener = _Opener(responses)
        with patch("vet3d.infrastructure.tokenhub_3d.client.urllib.request.build_opener", return_value=opener):
            client = TokenHubClient(self.key, logger=self.logger)
        return client, opener

    def _accepted(self, **changes: Any) -> dict[str, Any]:
        """构造公开文档中提交成功的机械回执。

        :param changes: 当前异常用例需要替换的字段。
        :return: 独立响应对象，不代表真实服务已执行。
        """
        return {"id": "job-1", "object": "3d_job", "status": "queued", "request_id": "request-1", **changes}

    def test_submit_uses_selected_profile_and_bounded_image_bytes_once(self) -> None:
        """固定单图档位进入公开 POST，原始回执返回且无额外提交。"""
        receipt = self._accepted()
        client, opener = self._client([_Response(receipt)])
        self.assertEqual(client.submit(self.image), receipt)
        self.assertEqual(len(opener.requests), 1)
        request = opener.requests[0]
        self.assertEqual(request.full_url, BASE_URL + "/v1/api/3d/submit")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.key)
        payload = json.loads(request.data or b"")
        self.assertEqual(payload, {
            "model": MODEL, "request_type": 3, "resolution": "2048quality", "pbr": 1, "format": 2,
            "image_base64": base64.b64encode(self.image.read_bytes()).decode("ascii"),
        })
        messages = "\n".join(record.getMessage() for record in self.capture.buffer)
        self.assertNotIn(self.key, messages)
        self.assertNotIn(payload["image_base64"], messages)

    def test_models_is_authenticated_get_without_creation(self) -> None:
        """查询目录不携带生成参数，也不从在线目录推导图片效果。"""
        body = {"object": "list", "data": [{"id": MODEL, "status": "online"}]}
        client, opener = self._client([_Response(body)])
        self.assertEqual(client.models(), body)
        self.assertEqual(opener.requests[0].full_url, BASE_URL + "/v1/models")
        self.assertEqual(opener.requests[0].method, "GET")
        self.assertIsNone(opener.requests[0].data)
        self.assertEqual(opener.timeouts, [30.0])

    def test_query_accepts_documented_missing_id_and_preserves_download_url(self) -> None:
        """官方查询示例没有 id；成功 URL 留给取件消费者，不写日志。"""
        url = "https://storage.example/model.glb?signature=synthetic-signed-value"
        body = {"object": "3d_job", "status": "completed", "data": {"url": url}}
        client, opener = self._client([_Response(body)])
        self.assertEqual(client.query("job-1"), body)
        self.assertEqual(opener.requests[0].full_url, BASE_URL + "/v1/api/3d/query")
        self.assertEqual(json.loads(opener.requests[0].data or b""), {"model": MODEL, "id": "job-1"})
        self.assertNotIn(url, "\n".join(record.getMessage() for record in self.capture.buffer))

    def test_query_keeps_known_pending_states(self) -> None:
        """排队和处理中仅返回真实状态，不等待或重新生成。"""
        for state in ("queued", "processing"):
            with self.subTest(state=state):
                body = self._accepted(status=state)
                client, opener = self._client([_Response(body)])
                self.assertEqual(client.query("job-1"), body)
                self.assertEqual(len(opener.requests), 1)

    def test_query_preserves_observed_in_progress_without_mapping(self) -> None:
        """实测回包使用 in_progress 且省略 id；保留该值，不映射文档 processing。"""
        body = {"object": "3d_job", "status": "in_progress", "request_id": "observed-request"}
        client, opener = self._client([_Response(body)])
        self.assertEqual(client.query("job-1"), body)
        self.assertEqual(len(opener.requests), 1)
        self.assertTrue(opener.requests[0].full_url.endswith("/query"))

    def test_http_200_business_error_is_rejected_with_safe_diagnostics(self) -> None:
        """HTTP 200 不掩盖余额等业务错误，且不回显凭证、签名或图像数据。"""
        encoded = base64.b64encode(b"synthetic-photo-content" * 30).decode("ascii")
        actual_encoded = base64.b64encode(self.image.read_bytes()).decode("ascii")
        signed = "https://storage.example/model.glb?signature=signed-sensitive-value"
        body = {
            "error": {"code": "FailedOperation.BalanceNotEnough", "type": "api_error", "message": f"{self.key} {signed} {encoded} {actual_encoded}", "data": self.key},
            "request_id": "request-1", "image_base64": encoded, "data": {"url": signed},
        }
        client, opener = self._client([_Response(body)])
        with self.assertRaises(TokenHubRejected) as caught:
            client.submit(self.image)
        self.assertEqual(caught.exception.http_status, 200)
        self.assertEqual(caught.exception.response["error"]["code"], "FailedOperation.BalanceNotEnough")
        rendered = str(caught.exception) + json.dumps(caught.exception.response)
        for secret in (self.key, signed, "signed-sensitive-value", encoded, actual_encoded):
            self.assertNotIn(secret, rendered)
        self.assertNotIn("data", caught.exception.response)
        self.assertEqual(len(opener.requests), 1)

    def test_http_error_path_preserves_explicit_rejection(self) -> None:
        """urllib 的实际 HTTPError 路径仍读取并关闭有限错误响应。"""
        body = {"error": {"code": "InvalidApiKey", "message": "凭证不适用"}}
        stream = io.BytesIO(json.dumps(body).encode("utf-8"))
        error = urllib.error.HTTPError(BASE_URL, 401, "Unauthorized", Message(), stream)
        client, opener = self._client([error])
        with self.assertRaises(TokenHubRejected) as caught:
            client.models()
        self.assertEqual(caught.exception.http_status, 401)
        self.assertEqual(caught.exception.response, body)
        self.assertTrue(stream.closed)
        self.assertEqual(len(opener.requests), 1)

    def test_non_json_client_rejection_is_not_success(self) -> None:
        """明确 4xx 即使没有可用 JSON 也返回拒绝，不保留网页正文。"""
        client, opener = self._client([_Response(b"sensitive raw error body", 400)])
        with self.assertRaises(TokenHubRejected) as caught:
            client.submit(self.image)
        self.assertEqual(caught.exception.response, {})
        self.assertEqual(caught.exception.http_status, 400)
        self.assertNotIn("sensitive", str(caught.exception))
        self.assertEqual(len(opener.requests), 1)

    def test_server_failure_and_redirect_leave_submit_unknown(self) -> None:
        """5xx 和重定向不是没有受理的证据，客户端不重发 POST。"""
        for status in (301, 302, 307, 500, 503):
            with self.subTest(status=status):
                client, opener = self._client([_Response({"error": {"code": "InternalError", "message": "暂不可用"}}, status)])
                with self.assertRaises(TokenHubOutcomeUnknown) as caught:
                    client.submit(self.image)
                self.assertEqual(caught.exception.http_status, status)
                self.assertEqual(len(opener.requests), 1)

    def test_transport_failures_distinguish_creation_from_query(self) -> None:
        """传输错误不泄露原始异常内容，查询失败也不会重新提交。"""
        for error in (urllib.error.URLError(self.key), TimeoutError(self.key), http.client.IncompleteRead(b"partial")):
            with self.subTest(error=type(error).__name__):
                client, opener = self._client([error])
                with self.assertRaises(TokenHubOutcomeUnknown) as caught:
                    client.submit(self.image)
                self.assertNotIn(self.key, str(caught.exception))
                self.assertEqual(len(opener.requests), 1)
                client, opener = self._client([error])
                with self.assertRaises(TokenHubError) as caught:
                    client.query("job-1")
                self.assertNotIsInstance(caught.exception, TokenHubOutcomeUnknown)
                self.assertEqual(len(opener.requests), 1)
                self.assertTrue(opener.requests[0].full_url.endswith("/query"))

    def test_bad_submit_receipts_remain_unknown_with_available_identity(self) -> None:
        """缺字段、未知状态或破损对象不能成为成功回执。"""
        bodies = [
            b"not json", b"[]", b'{"status": NaN}', b"\xff",
            self._accepted(status="new-state"), self._accepted(status=[]),
            self._accepted(id=""), self._accepted(object="other"),
            self._accepted(id="x" * 1025), self._accepted(id="job\n1"),
            {"object": "3d_job", "status": "queued"}, self._accepted(error={}),
        ]
        for body in bodies:
            with self.subTest(body=body):
                client, opener = self._client([_Response(body)])
                with self.assertRaises(TokenHubOutcomeUnknown) as caught:
                    client.submit(self.image)
                if isinstance(body, dict) and body.get("id") == "job-1":
                    self.assertEqual(caught.exception.response["id"], "job-1")
                self.assertEqual(len(opener.requests), 1)

    def test_response_read_has_a_hard_byte_bound(self) -> None:
        """超大回包只读取上限加一字节，不能作为有效受理事实。"""
        response = _Response(b"x" * (1024 * 1024 + 2))
        client, opener = self._client([response])
        with self.assertRaises(TokenHubOutcomeUnknown):
            client.submit(self.image)
        self.assertEqual(response.read_sizes, [1024 * 1024 + 1])
        self.assertTrue(response.closed)
        self.assertEqual(len(opener.requests), 1)

    def test_query_rejects_mismatched_identity_unknown_status_and_bad_completion(self) -> None:
        """原 ID 不匹配、未知状态或没有可用链接时不声称生成已完成。"""
        bodies = [
            self._accepted(id="different-job"), self._accepted(status="ready"),
            self._accepted(status="completed"),
            self._accepted(status="completed", data={"url": "file:///tmp/model.glb"}),
            self._accepted(status="completed", data={"url": "https://user:secret@example.com/model.glb"}),
        ]
        for body in bodies:
            with self.subTest(body=body):
                client, opener = self._client([_Response(body)])
                with self.assertRaises(TokenHubError) as caught:
                    client.query("job-1")
                self.assertNotIsInstance(caught.exception, TokenHubOutcomeUnknown)
                self.assertEqual(len(opener.requests), 1)

    def test_failed_job_without_error_is_still_reported_as_failed(self) -> None:
        """服务状态 failed 不因错误详情缺失变成成功。"""
        client, _ = self._client([_Response(self._accepted(status="failed"))])
        with self.assertRaises(TokenHubRejected) as caught:
            client.query("job-1")
        self.assertEqual(caught.exception.response["status"], "failed")

    def test_invalid_directory_and_query_identity_fail_without_send(self) -> None:
        """输入和目录结构的错误不能触发其他调用来伪造成功。"""
        client, opener = self._client([])
        for identity in ("", " ", "job\n1", "x" * 1025):
            with self.assertRaises(ValueError):
                client.query(identity)
        self.assertEqual(opener.requests, [])
        for body in ({}, {"object": "list", "data": ["bad"]}, {"object": "list", "data": [{"id": ""}]}):
            client, opener = self._client([_Response(body)])
            with self.assertRaises(TokenHubError):
                client.models()
            self.assertEqual(len(opener.requests), 1)

    def test_transport_omits_environment_proxy_and_rejects_redirects(self) -> None:
        """具体传输禁用环境代理和鉴权重定向，无需另建网关。"""
        opener = _Opener([])
        with patch("vet3d.infrastructure.tokenhub_3d.client.urllib.request.build_opener", return_value=opener) as builder:
            TokenHubClient(self.key, logger=self.logger)
        proxy, redirect = builder.call_args.args
        self.assertIsInstance(proxy, urllib.request.ProxyHandler)
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirect.redirect_request(
            urllib.request.Request(BASE_URL), io.BytesIO(), 302, "Found", Message(), "https://other.example/",
        ))

    def test_invalid_connection_configuration_is_rejected_before_transport(self) -> None:
        """不允许携带秘密的 URL、明文传输或无界网络期限。"""
        with patch("vet3d.infrastructure.tokenhub_3d.client.urllib.request.build_opener") as builder:
            for address in ("http://example.com", "https://user:secret@example.com", "https://example.com?token=x", "https://example.com/v1"):
                with self.assertRaises(ValueError):
                    TokenHubClient(self.key, base_url=address, logger=self.logger)
            for timeout in (0, -1, float("inf"), float("nan")):
                with self.assertRaises(ValueError):
                    TokenHubClient(self.key, timeout_seconds=timeout, logger=self.logger)
            for key in ("", "key\n", " key", "中文"):
                with self.assertRaises(ValueError):
                    TokenHubClient(key, logger=self.logger)
            builder.assert_not_called()

    def test_other_https_endpoint_is_rejected_before_transport(self) -> None:
        """回执归属只支持已选广州路线，合法 HTTPS 也不能隐式改用其他服务。"""
        with patch("vet3d.infrastructure.tokenhub_3d.client.urllib.request.build_opener") as builder:
            for address in ("https://other.example", "https://tokenhub.tencentmaas.cn", BASE_URL + "/"):
                with self.subTest(address=address), self.assertRaises(ValueError):
                    TokenHubClient(self.key, base_url=address, logger=self.logger)
            builder.assert_not_called()

    def test_image_validation_accepts_only_supported_signatures(self) -> None:
        """签名允许 PNG、JPEG、WebP，明确没有宣称完成真实解码。"""
        for content in (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF\x04\x00\x00\x00WEBP"):
            self.image.write_bytes(content)
            validate_image(self.image)
        for content in (b"", b"GIF89a", b"RIFF0000WAVE", b"plain text"):
            self.image.write_bytes(content)
            with self.assertRaises(ValueError):
                validate_image(self.image)

    def test_image_validation_rejects_special_files_and_size_overflow(self) -> None:
        """普通文件与 20 MiB 边界在发送前生效，FIFO 不造成阻塞。"""
        fifo = self.root / "pipe.png"
        os.mkfifo(fifo)
        for path in (self.root, fifo, self.root / "missing.png"):
            with self.assertRaises(ValueError):
                validate_image(path)
        with self.image.open("r+b") as stream:
            stream.truncate(20 * 1024 * 1024)
        validate_image(self.image)
        with self.image.open("r+b") as stream:
            stream.truncate(20 * 1024 * 1024 + 1)
        client, opener = self._client([])
        with self.assertRaises(ValueError):
            client.submit(self.image)
        self.assertEqual(opener.requests, [])


if __name__ == "__main__":
    unittest.main()
