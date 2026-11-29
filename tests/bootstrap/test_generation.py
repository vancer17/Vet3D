# 文件信息：R04 具体生成服务命令的公共行为测试。
# 用途：验证动作校验、明确凭证来源、原回执关联、取件门槛及失败退出。
# 边界：服务由 TokenHubClient 机械替身提供，不请求网络，不证明动物生成效果。
"""通过公共 CLI 入口配合真实临时图片、回执和文件核对接入事实。"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import Mock, patch

from vet3d.bootstrap import generation_main
from vet3d.infrastructure.tokenhub_3d import (
    BASE_URL, MODEL, ReceiptWriteError, TokenHubClient, TokenHubError,
    TokenHubOutcomeUnknown, TokenHubRejected, read_job_id, submit_job,
)


class GenerationEntryTests(unittest.TestCase):
    """核对装配、原作业关联及单次命令的结果，不进入真实服务。"""

    def setUp(self) -> None:
        """创建机械照片和虚构凭证文件，并排除宿主实际环境的干扰。"""
        temporary = TemporaryDirectory(prefix="vet3d-generation-entry-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.credentials = self.directory / "synthetic.env"
        self.file_key = "file-only-synthetic-key"
        self.host_key = "host-only-synthetic-key"
        self.credentials.write_text(f"TOKENHUB_API_KEY={self.file_key}\nTOKENHUB_BASE_URL={BASE_URL}\n", encoding="utf-8")
        self.image = self.directory / "input.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic-image-signature-only")
        self.receipt = self.directory / "receipt.json"
        self.target = self.directory / "candidate.glb"
        self.job_id = "original-job.with-dots"
        self.signed_url = "https://assets.example.invalid/model.glb?signature=synthetic-private-url"
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def _call(self, arguments: list[str]) -> tuple[int, str, str]:
        """调用公共入口并捕获输出，不替代命令内部的真实文件处理。

        :param arguments: 测试提供的动作和业务选项。
        :return: 退出码、标准输出和标准错误。
        """
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = generation_main([*arguments, "--credential-file", str(self.credentials)])
        return code, stdout.getvalue(), stderr.getvalue()

    def _client(self) -> Mock:
        """创建具体客户端的机械替身，未声明动作不能被视为真实服务。

        :return: 保留具体客户端规格的同步替身。
        """
        return Mock(spec=TokenHubClient)

    def _response(self, status: str = "queued") -> dict[str, Any]:
        """提供可关联到同一原作业的最小机械回包。

        :param status: 测试需要观察的服务状态。
        :return: 合成服务回执，不包含真实账号或图片。
        """
        response: dict[str, Any] = {
            "object": "3d_job", "id": self.job_id, "status": status,
            "request_id": "request-distinct-from-job",
        }
        if status == "completed":
            response["data"] = {"url": self.signed_url}
            response["result_credit_consumed"] = 11
        return response

    def _prepare_receipt(self, client: Mock) -> None:
        """通过公共提交函数建立真实回执供后续只读查询使用。

        :param client: 提供一次机械受理回包的具体客户端替身。
        """
        client.submit.return_value = self._response()
        submit_job(client, self.image, self.receipt)
        client.reset_mock()

    def test_action_argument_mismatch_is_rejected_before_assembly_or_key_read(self) -> None:
        """动作与选项不匹配时不装配客户端，也不开始解析鉴权文件。"""
        receipt = ["--receipt", str(self.receipt)]
        image = ["--image", str(self.image)]
        output = ["--output", str(self.target)]
        cases: tuple[list[str], ...] = (
            ["unknown"], ["models", *receipt], ["models", *image],
            ["submit", *receipt], ["submit", *image],
            ["submit", *receipt, *image, *output], ["query"],
            ["query", *receipt, *image], ["query", *receipt, *output],
            ["download", *receipt], ["download", *receipt, *image, *output],
        )
        for arguments in cases:
            with self.subTest(arguments=arguments), patch("vet3d.bootstrap.generation.assemble_generation") as assemble, patch("vet3d.bootstrap.generation._TokenHubCredentials") as credentials:
                code, stdout, stderr = self._call(arguments)
                self.assertEqual(code, 2)
                self.assertEqual(stdout, "")
                self.assertNotIn(self.file_key, stderr)
                assemble.assert_not_called()
                credentials.assert_not_called()
                self.assertFalse(self.receipt.exists())

    def test_explicit_credential_file_wins_and_missing_key_cannot_fall_back(self) -> None:
        """明确文件独占账号来源，宿主另一密钥不能覆盖或补齐该文件。"""
        client = self._client()
        client.models.return_value = {"object": "list", "data": [{"id": MODEL}]}
        with patch.dict(os.environ, {"TOKENHUB_API_KEY": self.host_key}), patch("vet3d.bootstrap.generation.TokenHubClient", return_value=client) as constructor:
            code, stdout, stderr = self._call(["models"])
        self.assertEqual(code, 0)
        constructor.assert_called_once()
        self.assertEqual(constructor.call_args.args, (self.file_key,))
        self.assertEqual(constructor.call_args.kwargs["base_url"], BASE_URL)
        self.assertNotIn(self.file_key, stdout + stderr)
        self.assertNotIn(self.host_key, stdout + stderr)

        self.credentials.write_text(f"TOKENHUB_BASE_URL={BASE_URL}\n", encoding="utf-8")
        with patch.dict(os.environ, {"TOKENHUB_API_KEY": self.host_key}), patch("vet3d.bootstrap.generation.TokenHubClient") as constructor:
            code, stdout, stderr = self._call(["models"])
        self.assertEqual(code, 2)
        constructor.assert_not_called()
        self.assertEqual(stdout, "")
        self.assertNotIn(self.host_key, stderr)

    def test_models_only_reads_catalog_and_selects_the_authoritative_model(self) -> None:
        """目录只读筛选当前选定模型，缺少该型号时不能返回成功。"""
        selected = {"id": MODEL, "object": "model", "owned_by": "synthetic-provider"}
        for entries, expected in (([{"id": "unrelated-model"}, selected], 0), ([{"id": "unrelated-model"}], 1)):
            client = self._client()
            client.models.return_value = {"object": "list", "data": entries}
            with self.subTest(found=expected == 0), patch("vet3d.bootstrap.generation.assemble_generation", return_value=client):
                code, stdout, _ = self._call(["models"])
            self.assertEqual(code, expected)
            self.assertEqual(json.loads(stdout), {"requested_model": MODEL, "matches": [selected] if expected == 0 else []})
            client.models.assert_called_once_with()
            client.submit.assert_not_called()
            client.query.assert_not_called()
            self.assertFalse(self.receipt.exists())

    def test_submit_writes_real_receipt_and_reusing_its_path_never_resubmits(self) -> None:
        """提交只调用一次客户端，已有真实回执不能作为第二次提交的路径。"""
        client = self._client()
        response = self._response()
        client.submit.return_value = response
        arguments = ["submit", "--image", str(self.image), "--receipt", str(self.receipt)]
        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client):
            code, stdout, _ = self._call(arguments)
            repeated, _, _ = self._call(arguments)
        self.assertEqual(code, 0)
        self.assertEqual(repeated, 2)
        client.submit.assert_called_once_with(self.image)
        client.query.assert_not_called()
        self.assertEqual(read_job_id(self.receipt), self.job_id)
        self.assertEqual(json.loads(stdout)["submission"]["id"], self.job_id)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["submission"], response)

    def test_query_uses_original_id_and_hides_the_download_url(self) -> None:
        """只读查询沿原 id，完整响应中的签名地址不进入工具输出。"""
        client = self._client()
        self._prepare_receipt(client)
        client.query.return_value = self._response("completed")
        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client), patch("vet3d.bootstrap.generation.fetch_glb") as download:
            code, stdout, stderr = self._call(["query", "--receipt", str(self.receipt)])
        self.assertEqual(code, 0)
        client.query.assert_called_once_with(self.job_id)
        client.submit.assert_not_called()
        download.assert_not_called()
        result = json.loads(stdout)
        self.assertEqual(result["id"], self.job_id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["result_credit_consumed"], 11)
        self.assertNotIn("data", result)
        self.assertNotIn("signature", stdout + stderr)

    def test_download_queries_original_job_then_publishes_actual_file_facts(self) -> None:
        """取件先查询原作业，只把新鲜成功回包地址交给具体下载函数。"""
        client = self._client()
        self._prepare_receipt(client)
        client.query.return_value = self._response("completed")
        received: list[str] = []

        def write_candidate(url: str, target: Path, *, logger: logging.Logger, timeout_seconds: float) -> Path:
            """合成下载器实际写出的文件，仅证明 CLI 文件结果交接。

            :param url: 本次查询回包中的地址。
            :param target: 明确的新候选文件位置。
            :param logger: 装配层提供的有界诊断输出。
            :param timeout_seconds: CLI 传入的网络期限。
            :return: 真实存在的机械候选路径，不证明 GLB 或动物质量。
            """
            client.query.assert_called_once_with(self.job_id)
            received.append(url)
            self.assertEqual(timeout_seconds, 12.5)
            target.write_bytes(b"mechanical-file-from-download-double")
            return target

        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client), patch("vet3d.bootstrap.generation.fetch_glb", side_effect=write_candidate) as download:
            code, stdout, stderr = self._call([
                "download", "--receipt", str(self.receipt), "--output", str(self.target), "--timeout", "12.5",
            ])
        self.assertEqual(code, 0)
        download.assert_called_once()
        self.assertEqual(received, [self.signed_url])
        client.submit.assert_not_called()
        result = json.loads(stdout)
        self.assertEqual(result["file"], str(self.target.resolve()))
        self.assertEqual(result["size_bytes"], self.target.stat().st_size)
        self.assertNotIn("signature", stdout + stderr)

    def test_download_does_not_fetch_queued_processing_or_failed_observations(self) -> None:
        """未完成及失败的服务事实不触发取件，也不通过重新生成补救。"""
        client = self._client()
        self._prepare_receipt(client)
        for status in ("queued", "processing", "failed"):
            client.reset_mock()
            client.query.return_value = self._response(status)
            with self.subTest(status=status), patch("vet3d.bootstrap.generation.assemble_generation", return_value=client), patch("vet3d.bootstrap.generation.fetch_glb") as download:
                code, stdout, _ = self._call(["download", "--receipt", str(self.receipt), "--output", str(self.target)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout)["status"], status)
            client.query.assert_called_once_with(self.job_id)
            client.submit.assert_not_called()
            download.assert_not_called()
            self.assertFalse(self.target.exists())

    def test_service_failure_and_local_cancellation_have_distinct_exit_codes(self) -> None:
        """服务明确失败、查询故障与本地中断分别退出，均不调用取件或重提。"""
        client = self._client()
        self._prepare_receipt(client)
        failures: tuple[tuple[BaseException, int], ...] = (
            (TokenHubRejected({"id": self.job_id, "status": "failed", "error": {"code": "synthetic-failure"}}, 200), 1),
            (TokenHubError("未取得可靠查询结果"), 1),
            (KeyboardInterrupt(), 130),
        )
        for failure, expected in failures:
            client.reset_mock()
            client.query.side_effect = failure
            with self.subTest(failure=type(failure).__name__), patch("vet3d.bootstrap.generation.assemble_generation", return_value=client), patch("vet3d.bootstrap.generation.fetch_glb") as download:
                code, _, stderr = self._call(["download", "--receipt", str(self.receipt), "--output", str(self.target)])
            self.assertEqual(code, expected)
            client.query.assert_called_once_with(self.job_id)
            client.submit.assert_not_called()
            download.assert_not_called()
            self.assertEqual(read_job_id(self.receipt), self.job_id)
            if expected == 130:
                self.assertIn("远端作业停止未确认", stderr)

    def test_uncertain_submit_preserves_placeholder_and_never_retries(self) -> None:
        """提交受理不明保留占位，原命令重入不能发出第二次收费提交。"""
        client = self._client()
        client.submit.side_effect = TokenHubOutcomeUnknown("连接断开，受理未确认")
        arguments = ["submit", "--image", str(self.image), "--receipt", str(self.receipt)]
        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client):
            code, stdout, stderr = self._call(arguments)
            repeated, _, _ = self._call(arguments)
        self.assertEqual(code, 3)
        self.assertEqual(repeated, 2)
        self.assertEqual(stdout, "")
        self.assertIn("不重新提交", stderr)
        client.submit.assert_called_once_with(self.image)
        self.assertIsNone(json.loads(self.receipt.read_text(encoding="utf-8"))["submission"])

    def test_invalid_query_returns_available_provider_facts_for_native_diagnosis(self) -> None:
        """协议不符也交接已有安全事实，避免只给抽象失败而隐藏实际状态。"""
        client = self._client()
        self._prepare_receipt(client)
        facts = {"object": "3d_job", "status": "unknown-provider-state", "request_id": "diagnostic-only"}
        client.query.side_effect = TokenHubError("回包状态无法解释", response=facts, http_status=200)
        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client):
            code, stdout, stderr = self._call(["query", "--receipt", str(self.receipt)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout), {"http_status": 200, "response": facts})
        self.assertIn("回包状态无法解释", stderr)
        client.submit.assert_not_called()

    def test_immediate_completed_submission_preserves_receipt_but_hides_signed_url(self) -> None:
        """即时完成仍保留原回执，向原生工具的摘要不携带临时签名地址。"""
        client = self._client()
        response = self._response("completed")
        client.submit.return_value = response
        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client):
            code, stdout, stderr = self._call(["submit", "--image", str(self.image), "--receipt", str(self.receipt)])
        self.assertEqual(code, 0)
        client.submit.assert_called_once_with(self.image)
        self.assertEqual(json.loads(stdout)["submission"]["id"], self.job_id)
        self.assertNotIn("signature", stdout + stderr)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["submission"], response)

    def test_receipt_write_failure_keeps_identity_in_safe_cli_output(self) -> None:
        """已受理但写入失败返回独立退出码，交接 id 而不输出签名地址。"""
        client = self._client()
        response = self._response("completed")
        with patch("vet3d.bootstrap.generation.assemble_generation", return_value=client), patch("vet3d.bootstrap.generation.submit_job", side_effect=ReceiptWriteError(response)) as operation:
            code, stdout, stderr = self._call(["submit", "--image", str(self.image), "--receipt", str(self.receipt)])
        self.assertEqual(code, 3)
        operation.assert_called_once_with(client, self.image, self.receipt)
        result = json.loads(stdout)
        self.assertTrue(result["receipt_write_failed"])
        self.assertEqual(result["submission"]["id"], self.job_id)
        self.assertNotIn("signature", stdout + stderr)
        client.submit.assert_not_called()
        client.query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
