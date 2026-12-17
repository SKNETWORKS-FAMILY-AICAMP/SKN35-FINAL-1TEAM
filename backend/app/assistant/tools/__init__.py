"""챗봇 DB 도구. 의도(intent) → 도구 함수."""

from app.assistant.tools.base import Tool, ToolArgs, ToolResult
from app.assistant.tools.change_history import change_history
from app.assistant.tools.find_head import find_head
from app.assistant.tools.impact import impact
from app.assistant.tools.my_todo import my_todo

TOOLS: dict[str, Tool] = {
    "my_todo": my_todo,
    "find_head": find_head,
    "change_history": change_history,
    "impact": impact,
}

__all__ = ["TOOLS", "Tool", "ToolArgs", "ToolResult"]
