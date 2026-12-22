"""조회용 SQL 만들기: 테이블정의서에 적힌 테이블·컬럼만으로 SELECT 문을 쓴다. 실행은 하지 않는다.

LLM이 쓴 SQL은 코드로 검사한다: SELECT 하나인지, 문서에 없는 테이블·컬럼·코드 값을 쓰지 않았는지.
"""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.tools import queries
from app.assistant.tools.base import ToolArgs, ToolResult
from app.organizations.models import User

MAX_TABLES = 4
_ASKS_SQL = re.compile(r"(?:SQL|쿼리|셀렉트문|select\s*문).{0,40}(?:짜|작성|만들|써\s*(?:줘|주))", re.IGNORECASE | re.DOTALL)
_CHANGES_DATA = re.compile(r"(?:지우|삭제|업데이트|수정|변경|추가|넣|바꾸)(?:는|하는|할)\s*(?:SQL|쿼리)|(?<![A-Za-z])(?:insert|update|delete|drop|truncate|alter|create)(?![A-Za-z])", re.IGNORECASE)
_TABLE_ID = re.compile(r"(?<![A-Za-z0-9_])TB_[A-Z0-9_]+")
_COLUMN_ROW = re.compile(r"테이블명\s*:\s*(TB_[A-Z0-9_]+).*?컬럼명\s*:\s*([A-Z][A-Z0-9_]*)")
_KOREAN_NAME = re.compile(r"(?:테이블|컬럼) 한글명\s*:\s*([^|\n]+)")
_CODE_GROUP = re.compile(r"공통코드\s+([A-Z][A-Z0-9_]+)")
_DBMS = re.compile(r"DBMS\s*:\s*([^,)]+)")
_WORD = re.compile(r"[가-힣]{2,}")

_KEYWORDS = frozenset(["select", "distinct", "from", "where", "and", "or", "not", "in", "is", "null", "as", "on", "using", "join", "inner", "left", "right", "full", "outer", "cross", "group", "by", "order", "having", "limit", "offset", "asc", "desc", "case", "when", "then", "else", "end", "between", "like", "exists", "union", "all", "with", "recursive", "interval", "over", "partition", "rows", "range", "unbounded", "preceding", "following", "current", "row", "true", "false", "date", "datetime", "timestamp", "time", "year", "quarter", "month", "week", "day", "hour", "minute", "second", "char", "varchar", "decimal", "signed", "unsigned", "integer", "int", "bigint", "rollup", "fetch", "first", "next", "only", "any", "sum", "count", "avg", "min", "max", "coalesce", "ifnull", "nullif", "if", "round", "floor", "ceil", "ceiling", "abs", "mod", "concat", "substring", "substr", "trim", "upper", "lower", "date_format", "date_trunc", "to_char", "to_date", "str_to_date", "extract", "cast", "convert", "now", "curdate", "current_date", "current_timestamp", "date_add", "date_sub", "last_day", "datediff", "timestampdiff", "add_months", "trunc", "nvl", "row_number", "rank", "dense_rank", "lag", "lead", "greatest", "least"])
_LITERAL = re.compile(r"'((?:[^']|'')*)'")
_FORMAT_OR_DATE = re.compile(r"[%\d\s:./TZ-]*|(?:%[A-Za-z]|[-/ :.])+|[YMDHISymdhis\d/ :.-]+")
_FORBIDDEN = re.compile(r"\b(?:insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|replace|call|exec|into)\b", re.IGNORECASE)


def asks_sql(question: str) -> bool:
    return bool(_ASKS_SQL.search(question))


def sql_problems(sql: str, columns: dict[str, set[str]], evidence: str) -> list[str]:
    """쓸 수 없는 SQL인 이유. 비어 있으면 통과."""
    body = sql.strip().rstrip(";").strip()
    bare = _LITERAL.sub(" ", body)
    if not re.match(r"(?:select|with)\b", bare, re.IGNORECASE) or ";" in bare or _FORBIDDEN.search(bare):
        return ["SELECT 문 하나만 쓸 수 있습니다."]
    if "--" in bare or "/*" in bare or "#" in bare:
        return ["SQL에 주석을 쓰지 마세요."]
    problems = [f"문서에 없는 값 '{value}'" for value in _LITERAL.findall(body)
                if value and not _FORMAT_OR_DATE.fullmatch(value) and value not in evidence]
    names = {table.lower(): table for table in columns}
    # 별칭: AS 뒤, 테이블 이름 뒤, WITH 이름
    aliases = {alias.lower() for alias in re.findall(r"\bas\s+[`\"]?([^\W\d]\w*)", bare, re.IGNORECASE)}
    tables: dict[str, str] = {name: name for name in names}
    for table, alias in re.findall(r"\b(?:from|join)\s+(\w+)(?:\s+(?:as\s+)?(\w+))?", bare, re.IGNORECASE):
        if alias and alias.lower() not in _KEYWORDS:
            aliases.add(alias.lower())
            tables[alias.lower()] = table.lower()
    aliases |= {name.lower() for name in re.findall(r"(?:\bwith|,)\s+(\w+)\s+as\s*\(", bare, re.IGNORECASE)}
    known = {column.lower() for found in columns.values() for column in found}
    for owner, column in re.findall(r"\b([^\W\d]\w*)\s*\.\s*([^\W\d]\w*)", bare):
        table = names.get(tables.get(owner.lower(), ""))
        if table and column.lower() not in {name.lower() for name in columns[table]}:
            problems.append(f"{table}에 없는 컬럼 {column}")
    for word in dict.fromkeys(re.findall(r"(?<![\w.])[^\W\d]\w*|(?<=\.)[^\W\d]\w*", bare)):
        if word.lower() not in _KEYWORDS | known | aliases | set(names):
            problems.append(f"문서에 없는 이름 {word}")
    if not any(re.search(rf"\b{name}\b", bare, re.IGNORECASE) for name in names):
        problems.append("문서에 있는 테이블을 쓰지 않았습니다.")
    return list(dict.fromkeys(problems))


_CODE_ROW = re.compile(r"코드\s*:\s*([A-Z][A-Z0-9_]*)\s*\|\s*코드명\s*:\s*([^|\n]+)")
_EXCLUDES = re.compile(r"제외|빼|뺀|포함하지\s*않|포함되지\s*않|안\s*넣")
_CLAUSE = re.compile(r"(?<=하고)\s|(?<=이고)\s|(?<=이며)\s|(?<=하며)\s|(?<=되고)\s|[,;]\s*|\.\s+")
# 결과에 넣는 조건: IN (…)(NOT IN 제외), = '값'
_INCLUDED = re.compile(r"(?<!not)\s+in\s*\(([^)]*)\)|(?<![<>!])=\s*('(?:[^']|'')*')", re.IGNORECASE)


def contradictions(sql: str, assumptions: list[str], evidence: str) -> list[str]:
    """설명에서 뺀다고 한 코드 값을 SQL 조건으로 넣었는지 ("취소는 제외"라고 쓰고 IN ('CONFIRMED', 'CANCELED')).
    설명에는 코드(CANCELED)나 코드명(취소)으로 적는다."""
    names = {code: name.strip() for code, name in _CODE_ROW.findall(evidence)}
    included = {value for found in _INCLUDED.finditer(sql)
                for value in _LITERAL.findall(found.group(1) or found.group(2) or "")}
    problems = []
    for note in assumptions:
        for clause in _CLAUSE.split(note):
            if not _EXCLUDES.search(clause):
                continue
            for code in included:
                if re.search(rf"(?<![A-Z0-9_]){re.escape(code)}(?![A-Z0-9_])", clause) or (
                        names.get(code) and names[code] in clause):
                    problems.append(f"설명에서 {names.get(code, code)}({code})을(를) 뺀다고 했는데 SQL 조건에 넣었습니다. 설명과 SQL을 맞추세요.")
    return list(dict.fromkeys(problems))


def pick_tables(question: str, lines: list[str]) -> list[str]:
    """질문이 말한 테이블. 이름(TB_ORDER)이 없으면 테이블·컬럼의 한글 이름으로 고른다."""
    known = list(dict.fromkeys(found.group(1) for line in lines if (found := _COLUMN_ROW.search(line))))
    if ids := _TABLE_ID.findall(question.upper()):
        return [table for table in dict.fromkeys(ids) if table in known][:MAX_TABLES]
    words = set(_WORD.findall(question))
    scores: dict[str, int] = {}
    for line in lines:
        if not (row := _COLUMN_ROW.search(line)):
            continue
        for index, name in enumerate(_KOREAN_NAME.findall(line)):
            if any(name.strip() in word for word in words):  # "주문을" ⊃ 주문
                scores[row.group(1)] = max(scores.get(row.group(1), 0), 2 if index == 0 else 1)
    return sorted(scores, key=lambda table: -scores[table])[:MAX_TABLES]


async def sql(
    db: AsyncSession, user: User, project_id: int, team_id: int | None, args: ToolArgs
) -> ToolResult:
    from app.assistant import llm  # llm이 tools.base를 쓴다 (순환 참조)

    question = args.question or ""
    if _CHANGES_DATA.search(question):
        return ToolResult(empty=True, text="데이터를 바꾸거나 지우는 SQL은 만들지 않아요. 조회용(SELECT) SQL은 만들어 드릴 수 있어요.")
    rows = await queries.head_passages_with(db, user, project_id, team_id, ["컬럼명:"])
    lines = [line for row in rows for line in row["text"].splitlines()]
    tables = pick_tables(question, lines)
    if not tables:
        asked = ", ".join(dict.fromkeys(_TABLE_ID.findall(question.upper())))
        return ToolResult(empty=True, text=(
            f"볼 수 있는 HEAD 문서에서 {asked}의 컬럼 정의를 찾지 못해 SQL을 만들 수 없어요." if asked else
            "볼 수 있는 HEAD 문서에서 이 SQL에 쓸 테이블 정의를 찾지 못했어요. 테이블 이름(예: TB_ORDER)을 넣어 다시 물어봐 주세요."))
    columns: dict[str, set[str]] = {table: set() for table in tables}
    kept: list[str] = []
    source = None
    for row in rows:
        for line in row["text"].splitlines():
            if (found := _COLUMN_ROW.search(line)) and found.group(1) in columns:
                columns[found.group(1)].add(found.group(2))
                kept.append(line)
                source = source or {"doc": row["document_name"], "version": f"HEAD v{row['version_number']}", "section": ", ".join(tables), "version_id": row["version_id"]}
    groups = list(dict.fromkeys(group for line in kept for group in _CODE_GROUP.findall(line)))
    codes = await queries.head_passages_with(db, user, project_id, team_id, [f"코드그룹:{group}" for group in groups])
    kept += [line for row in codes for line in row["text"].splitlines()
             if any(re.search(rf"코드그룹\s*:\s*{group}\s*\|", line) for group in groups)]
    kept = list(dict.fromkeys(kept))
    heads = await queries.head_passages_with(db, user, project_id, team_id, ["DBMS:"])
    dbms = next((found.group(1).strip() for row in heads if (found := _DBMS.search(f"{row['heading']}\n{row['text']}"))), None)
    evidence = "\n".join(kept)

    feedback: list[str] = []
    for _ in range(3):
        output = await llm.write_sql(question, kept, dbms, feedback)
        if output is None or output.insufficient or not output.sql.strip():
            break
        feedback = (sql_problems(output.sql, columns, f"{evidence}\n{question}")
                    or contradictions(output.sql, output.assumptions, evidence))
        if not feedback:
            notes = "\n".join(f"- {note.strip()}" for note in output.assumptions if note.strip())
            return ToolResult(
                items=[{"테이블 정의": kept}], sources=[source], final=True,
                text=f"테이블정의서에 적힌 컬럼으로 만든 조회용 SQL이에요 [1]. 실행해 보지는 않았으니 쓰기 전에 확인해 주세요.\n\n"
                     f"{output.sql.strip().rstrip(';')};" + (f"\n\n문서에 없어 이렇게 정했어요. 다르면 알려 주세요.\n{notes}" if notes else ""))
    names = " / ".join(f"{table}: {', '.join(_ordered(kept, table))}" for table in tables)
    return ToolResult(
        items=[{"테이블 정의": kept}], sources=[source], final=True,
        text=f"문서에 적힌 컬럼만으로는 물어본 SQL을 만들지 못했어요. 쓸 수 있는 컬럼은 이래요 [1].\n{names}")


def _ordered(lines: list[str], table: str) -> list[str]:
    return list(dict.fromkeys(row.group(2) for line in lines if (row := _COLUMN_ROW.search(line)) and row.group(1) == table))
