"""从仓库 `.env` 读取在线模型三字段；供验收脚本与 e2e 夹具使用，不写回环境。"""

from __future__ import annotations

import json
import re
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from hastings.server.provider_runtime import is_loopback_url

_ENV_KEYS = {"OPENAI_API_KEY", "OPENAI_BASE_URL", "HASTINGS_MODEL"}


def online_endpoint(url: str) -> bool:
    parsed = urlsplit(url)
    host = parsed.hostname
    if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
        return False
    if is_loopback_url(url) or host.endswith(".localhost"):
        return False
    try:
        address = ip_address(host)
    except ValueError:
        return True
    return not address.is_loopback and not address.is_unspecified


def read_env(path: Path) -> dict[str, str]:
    """只读取三个字段；支持单行引号与注释，不执行变量展开或修改进程环境。"""
    values: dict[str, str] = {}
    for number, original in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, raw = line.partition("=")
        key = key.strip()
        if key not in _ENV_KEYS:
            continue
        if not separator or key in values:
            raise ValueError(f"模型配置第 {number} 行字段缺少等号或重复")
        raw = raw.strip()
        if raw.startswith(("'", '"')):
            match = re.fullmatch(r"""("(?:\\.|[^"\\])*"|'[^']*')\s*(?:\#.*)?""", raw)
            if match is None:
                raise ValueError(f"模型配置第 {number} 行引号未闭合或含多行值")
            quoted = match[1]
            try:
                value = json.loads(quoted) if quoted.startswith('"') else quoted[1:-1]
            except ValueError:
                raise ValueError(f"模型配置第 {number} 行引号内容格式不合法") from None
        else:
            value = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not value or "\n" in value or "\r" in value:
            raise ValueError(f"模型配置第 {number} 行需要非空单行值")
        values[key] = value
    return values
