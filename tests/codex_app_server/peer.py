# 文件信息：Codex stdio 机械协议测试的受控子进程。
# 用途：生成确定的回执、通知、坏帧和停止行为。
# 边界：不连接模型、供应商或真实 Codex，不证明 Agent 语义与工具能力。

"""以有限测试场景模拟协议对端。"""

import json
import os
from pathlib import Path
import signal
import sys
import time
from typing import Any


def emit(message: dict[str, Any]) -> None:
    """向 stdout 写入完整机械协议帧。

    :param message: 当前测试场景构造的消息。
    """
    print(json.dumps(message), flush=True)


def main() -> None:
    """处理命令行选定的固定机械场景，不读取任何凭证或服务配置。"""
    scenario = sys.argv[1]
    Path("peer.pid").write_text(str(os.getpid()), encoding="utf-8")
    if scenario == "ignore-stop":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        emit({"method": "ready", "params": {}})
        time.sleep(60)
        return
    held: list[dict[str, Any]] = []
    server_request: dict[str, Any] | None = None
    for line in sys.stdin:
        message: dict[str, Any] = json.loads(line)
        if server_request is not None:
            emit({"id": server_request["id"], "result": {"reply": message}})
            server_request = None
            continue
        if "id" not in message:
            emit({"method": "notified", "params": {"method": message["method"]}})
            continue
        method = message["method"]
        if method == "reject":
            emit({"id": message["id"], "error": {"code": -32000, "message": "request denied: SECRET_PARAMETER", "data": {"sensitive": "SECRET_ERROR_DATA"}}})
        elif method == "ask-client":
            server_request = message
            emit({"id": "approval-1", "method": "item/commandExecution/requestApproval", "params": {"command": "SECRET_COMMAND"}})
        elif method == "late":
            time.sleep(0.25)
            emit({"id": message["id"], "result": {"late": True}})
            emit({"method": "late-completed", "params": {}})
        elif method == "hang":
            emit({"method": "accepted", "params": {}})
        elif method == "reverse":
            held.append(message)
            if len(held) == 2:
                for previous in reversed(held):
                    emit({"id": previous["id"], "result": previous["params"]})
                held.clear()
        elif method == "large":
            emit({"method": "large-notification", "params": {"text": "图" * 70_000}})
            emit({"id": message["id"], "result": {"text": "x" * 100_000}})
        elif method == "stderr":
            sys.stderr.write("startup diagnostic: SECRET_STDERR\n" + "SECRET_STDERR" * 30_000)
            sys.stderr.flush()
            emit({"id": message["id"], "result": {"ok": True}})
        elif method == "bad-json":
            print("SECRET_INVALID_JSON", flush=True)
        elif method == "oversized":
            sys.stdout.write("x" * (16 * 1024 * 1024 + 1) + "\n")
            sys.stdout.flush()
        elif method == "non-object":
            print("[]", flush=True)
        elif method == "bad-result":
            emit({"id": message["id"], "result": None})
        elif method == "partial":
            sys.stdout.write('{"id":')
            sys.stdout.flush()
            return
        elif method == "eof":
            return
        elif method == "reply-and-exit":
            emit({"id": message["id"], "result": {"accepted": True}})
            return
        elif method == "notify":
            emit({"method": "callback", "params": {}})
        else:
            emit({"id": message["id"], "result": message["params"]})


if __name__ == "__main__":
    main()
