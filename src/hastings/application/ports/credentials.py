"""桌面应用通过此端口在操作系统凭据存储中读写密钥。"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

__all__ = ["CredentialStore"]


@runtime_checkable
class CredentialStore(Protocol):
    """操作系统凭据存储的最小端口（keyring / Windows 凭据管理器等）。"""

    def save(self, ref: str, secret: str) -> None:
        """写入或覆盖 ref 对应的密钥；失败抛异常（调用方保持旧连接）。"""

    def load(self, ref: str) -> str | None:
        """读取 ref 对应的密钥；不存在返回 None（合法空结果）。"""

    def delete(self, ref: str) -> None:
        """删除 ref；不存在时静默成功。"""
