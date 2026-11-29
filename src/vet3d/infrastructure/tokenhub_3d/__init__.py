# 文件信息：TokenHub Hi3D 具体接入的公共导出。
# 用途：向本地装配入口和普通 Python 调用方提供提交、原作业查询与取件能力。
# 边界：不装配凭证、不提供通用供应商平台或业务验收。
"""公开一条选定生成路线，不接管原生 Agent 的规划。"""

from .artifacts import fetch_glb
from .client import BASE_URL, MODEL, TokenHubClient, TokenHubError, TokenHubOutcomeUnknown, TokenHubRejected, validate_image
from .receipts import ReceiptWriteError, read_job_id, submit_job

__all__ = [
    "BASE_URL", "MODEL", "TokenHubClient", "TokenHubError", "TokenHubOutcomeUnknown",
    "TokenHubRejected", "validate_image", "fetch_glb", "ReceiptWriteError", "read_job_id", "submit_job",
]
