"""챗봇 DB 도구. 의도(intent) → 도구 함수."""

from app.assistant.tools.base import Tool, ToolArgs, ToolResult
from app.assistant.tools.change_history import change_history
from app.assistant.tools.find_head import find_head
from app.assistant.tools.impact import impact
from app.assistant.tools.my_todo import my_todo
from app.assistant.tools.reflection import reflection
from app.assistant.tools.sql import sql
from app.assistant.tools.team_lead import team_lead

TOOLS: dict[str, Tool] = {
    "my_todo": my_todo,
    "find_head": find_head,
    "change_history": change_history,
    "impact": impact,
    # 아래 셋은 분류 LLM이 아니라 route_intent의 규칙이 고른다
    "reflection": reflection,
    "sql": sql,
    "team_lead": team_lead,
}

__all__ = ["TOOLS", "Tool", "ToolArgs", "ToolResult"]
