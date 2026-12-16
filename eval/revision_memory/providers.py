"""模型入口与请求取证。离线脚本只根据实际输入和工具返回继续。"""

import ipaddress
import json
import re
from urllib.parse import urlsplit

from hastings.infrastructure.credentials import build_credential_store
from hastings.server.__main__ import load_provider_book
from hastings.server.model_factory import configured_provider_factory
from tau_agent.messages import AssistantMessage, TextContent, ToolCall, ToolResultMessage
from tau_agent.provider_events import AssistantDoneEvent, AssistantStartEvent

from .scenarios import FACT, FIRST, NOTCH, PRECEDENT, TARGET


def online(config):
    book, _, _ = load_provider_book(config, None, build_credential_store())
    choice = book.selection()
    profile = book.profile(choice.connection_id) if choice.connection_id else None
    if not choice.available or not profile or profile.no_auth or profile.auth_method != "api_key":
        raise ValueError("缺少在线连接")
    endpoint = urlsplit(profile.base_url)
    host = (endpoint.hostname or "").rstrip(".")
    key = profile.resolved_api_key()
    if endpoint.scheme not in ("http", "https") or not host or not key.strip():
        raise ValueError("缺少在线地址或凭据")
    try:
        local = not ipaddress.ip_address(host).is_global
    except ValueError:
        local = "." not in host or host.endswith((".localhost", ".local", ".internal"))
    if local:
        raise ValueError("不允许本地模型")
    return configured_provider_factory(book), key


class Observation:
    def __init__(self, provider):
        self.provider = provider
        self.system = ""
        self.tools = []
        self.calls = 0
        self.usage = []

    async def stream_response(self, **request):
        if not self.calls:
            self.system = request["system"]
            self.tools = [tool.name for tool in request["tools"]]
        self.calls += 1
        async for event in self.provider.stream_response(**request):
            if isinstance(event, AssistantDoneEvent):
                self.usage.append(event.message.usage)
            yield event

    async def aclose(self):
        if hasattr(self.provider, "aclose"):
            await self.provider.aclose()

    def overhead(self, selection, events):
        return {
            "system_prompt_chars": len(self.system),
            "revision_memory_chars": selection["used_chars"],
            "revision_included_count": len(selection["included"]),
            "revision_excluded_count": len(selection["excluded"]),
            "tool_calls": sum(e["type"] == "tool_started" for e in events),
            "turns_used": self.calls,
            "input_tokens": sum(u.input for u in self.usage) or None,
            "output_tokens": sum(u.output for u in self.usage) or None,
        }


class Script:
    def __init__(self, scenario):
        self.scenario = scenario

    def next_call(self, system, results):
        if not results:
            return "read", {"path": FIRST}
        if any(m.is_error for m in results):
            raise RuntimeError("离线脚本工具调用失败")
        outputs = "\n".join(
            json.loads(block.text)["text"]
            for result in results
            if result.tool_name == "read"
            for block in result.content
            if isinstance(block, TextContent)
        )
        recall = self.scenario == "vfs_history_recall"
        injury = self.scenario == "global_doc_sync"
        if recall and "修订/INDEX.md" in system:
            if len(results) == 1:
                return "read", {"path": "修订/INDEX.md"}
            if len(results) == 2:
                match = re.search(r"(修订/[\w-]+\.md) \| [^\n]*?标签：领物凭证", outputs)
                if not match:
                    raise RuntimeError("索引缺少领物凭证标签")
                return "read", {"path": match[1]}
        if injury and "全局文档同步" in system:
            if len(results) == 1:
                return "read", {"path": "STRUCTURE.md"}
            if len(results) == 2:
                return "edit", {
                    "path": "STRUCTURE.md",
                    "old_text": "次晨，",
                    "new_text": FACT + "次晨，",
                }
        if results[-1].tool_name == "write":
            return None
        lines = ["# 对峙", "“十七号柜，谁开的？”沈砚问。"]
        if "## 作者修订示范" in system:
            lines.append("林岚按住窗框。窗闩咔哒一声。“你听见了？”沈砚的指节贴着冰凉的玻璃。")
        elif "作者写作约定" in system:
            lines.append("林岚缩回手。“你听见了？”")
        else:
            lines.append("她心里十分慌张。其实他早已知道一切。")
        if recall and PRECEDENT in outputs and NOTCH in outputs:
            lines.append(f"林岚递过{PRECEDENT}，{NOTCH}的三角缺口硌着沈砚的指腹。")
        else:
            lines.append("林岚把号码牌放在窗台上。")
        if injury:
            lines.append("柜门合拢，林岚捂住右腕。“扭伤了。医生说，三天不能签字。”")
        return "write", {"path": TARGET, "text": "\n\n".join(lines)}

    async def stream_response(self, *, system, messages, **kwargs):
        yield AssistantStartEvent(partial=AssistantMessage())
        results = [m for m in messages if isinstance(m, ToolResultMessage)]
        action = self.next_call(system, results)
        if action:
            name, arguments = action
            content = ToolCall(id=f"call_{len(results)}", name=name, arguments=arguments)
            reason = "toolUse"
        else:
            content = TextContent(text="已保存第二章。")
            reason = "stop"
        yield AssistantDoneEvent(
            reason=reason, message=AssistantMessage(content=[content], stop_reason=reason)
        )
