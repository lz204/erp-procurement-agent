"""无代码执行后端（P0）

当 Docker 沙箱不可用时使用，替代原先回退到 LocalShellBackend 的做法。

为什么不能回退到 LocalShell：
    LocalShellBackend 直接在执行 Agent 的宿主机上跑 shell 命令，
    等于把"代码执行"这个高危能力放到宿主机上 —— 可以读 .env、删文件、
    访问网络。这会让 7 层 Docker 隔离形同虚设。

这个后端的行为：
    - 所有文件读写/执行操作返回明确的错误（不执行任何东西）
    - Agent 仍然可以正常对话、调用 MCP 工具读 ERP 数据
    - 需要代码执行/文件操作的功能（图表、文档）会得到清晰错误提示
"""
from __future__ import annotations

from typing import Any

from deepagents.backends.protocol import (
    BackendProtocol,
    EditResult,
    FileDownloadResponse,
    FileUploadResponse,
    GlobResult,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)

_NO_SANDBOX_MSG = (
    "沙箱不可用，代码执行与文件操作已禁用（出于安全考虑不回退到宿主机）。"
    "请确认 Docker 沙箱容器运行后重试。"
)


class NoCodeExecutionBackend(BackendProtocol):
    """沙箱不可用时的占位后端：所有操作返回明确错误，不执行任何代码。"""

    def __init__(self, reason: str = ""):
        self._reason = reason or _NO_SANDBOX_MSG

    # ---- 文件读写 ----
    # ⚠️ files_update 在 deepagents 0.5.0 已弃用，0.7.0 移除。
    # 这里不传它（None 默认值即可），避免弃用警告。
    def write(self, file_path: str, content: str) -> WriteResult:
        return WriteResult(error=self._reason, path=None)

    def read(self, file_path: str, offset: int = 0,
             limit: int = 2000) -> ReadResult:
        return ReadResult(error=self._reason, file_data=None)

    def edit(self, file_path: str, old_string: str, new_string: str,
             replace_all: bool = False) -> EditResult:
        return EditResult(error=self._reason, path=None, occurrences=None)

    # ---- 目录/搜索 ----
    def ls(self, path: str) -> LsResult:
        return LsResult(error=self._reason, entries=None)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(error=self._reason, matches=None)

    def grep(self, pattern: str, path: str | None = None,
             glob: str | None = None) -> GrepResult:
        return GrepResult(error=self._reason, matches=None)

    # ---- 上传/下载 ----
    def upload_files(self, files: list[tuple[str, bytes]]
                     ) -> list[FileUploadResponse]:
        return [FileUploadResponse(path=p, error="permission_denied")
                for p, _ in files]

    def download_files(self, paths: list[str]
                       ) -> list[FileDownloadResponse]:
        return [FileDownloadResponse(path=p, content=None,
                                     error="permission_denied")
                for p in paths]
