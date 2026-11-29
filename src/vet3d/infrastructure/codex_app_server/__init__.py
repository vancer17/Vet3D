# 文件信息：Codex app-server 具体 stdio 接入的公共入口。
# 用途：向装配和应用提供具体会话、必要关联与回执异常。
# 边界：不加载配置，不定义业务任务、会话历史或建模控制循环。

"""提供具体原生运行时接入，不定义第二套执行循环。"""

from .association import read_association, session_directory

from .client import (
    AppServerClient,
    AppServerError,
    AppServerRequestOutcomeUnknown,
    AppServerRequestRejected,
)
from .session import CodexSession
from .query import TurnMessages, read_turn_result

__all__ = [
    "AppServerClient",
    "AppServerError",
    "AppServerRequestOutcomeUnknown",
    "AppServerRequestRejected",
    "CodexSession",
    "TurnMessages",
    "read_turn_result",
    "read_association",
    "session_directory",
]
