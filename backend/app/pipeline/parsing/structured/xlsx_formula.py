"""조건부 서식 판정에 쓰는 작은 Excel 수식 계산기.

비교·사칙연산·& 와 조건부 서식에서 흔한 함수만 계산한다. 참조 값은 파일에 저장된 계산값을 쓴다.
shortcut: 이름 정의, 배열 수식, 목록에 없는 함수는 Unsupported. 실제 문서에서 경고가 나오면 함수를 추가할 것.
"""

import re
from collections import Counter
from datetime import date, datetime

from openpyxl.formula.tokenizer import Token, Tokenizer
from openpyxl.formula.translate import Translator
from openpyxl.utils.cell import range_boundaries


class Unsupported(Exception):
    """계산할 수 없는 수식."""


class _Error:
    """#VALUE! 같은 오류 값. 연산에 섞이면 그대로 전파된다."""


ERROR = _Error()
_EPOCH = datetime(1899, 12, 30)
_WORK_LIMIT = 5_000_000     # 한 시트의 조건부 서식이 참조 범위를 훑는 값의 총량
# 낮은 것부터. 같은 줄은 우선순위가 같다.
_LEVELS = (("=", "<>", "<", ">", "<=", ">="), ("&",), ("+", "-"), ("*", "/"), ("^",))


# 셀 값을 수식 계산에 쓰는 숫자·글자·논리값 형태로 맞춘다.
def scalar(value):
    if isinstance(value, datetime):
        return (value - _EPOCH).total_seconds() / 86400
    if isinstance(value, date):
        return float((value - _EPOCH.date()).days)
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if value is not None and not isinstance(value, (str, float, bool, _Error)):
        return str(value)       # 칸 안 부분 서식(CellRichText)
    return value


# 값과 범위(목록)가 섞인 인자를 한 줄로 펼친다.
def _flat(values):
    for value in values:
        if isinstance(value, list):
            yield from value
        else:
            yield value


# 값 하나가 필요한 자리에서 범위를 값 하나로 바꾼다.
def _one(value):
    if isinstance(value, list):
        if len(value) != 1:
            raise Unsupported("범위를 값 하나로 쓸 수 없음")
        return value[0]
    return value


# 값을 숫자로 바꾼다. 바꿀 수 없으면 오류 값이다.
def _number(value):
    value = _one(value)
    if value is ERROR:
        return ERROR
    if value is None:
        return 0.0
    try:
        return float(value)
    except ValueError:
        return ERROR


# 값을 Excel에서 글자로 이어 붙일 때의 모습으로 바꾼다.
def _text(value):
    value = _one(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return value if value is ERROR else str(value)


# 수식 결과가 조건을 만족하는 참인지 판정한다.
def truth(value) -> bool:
    value = _one(value)
    if value is ERROR or value is None:
        return False
    if isinstance(value, str):
        return value.upper() == "TRUE"
    return bool(value)


def compare(operator: str, left, right):
    """Excel 비교. 빈 칸은 상대 형식의 빈 값, 서로 다른 형식은 숫자 < 글자 < 논리값."""
    left, right = _one(left), _one(right)
    if left is ERROR or right is ERROR:
        return ERROR

    # 서로 다른 형식을 Excel 순서로 비교할 수 있는 키로 바꾼다.
    def key(value, other):
        if value is None:
            value = "" if isinstance(other, str) else False if isinstance(other, bool) else 0.0
        return _equality_key(value)

    a, b = key(left, right), key(right, left)
    return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[operator]


# 이항 연산자 하나를 두 값에 적용한다.
def _apply(operator: str, left, right):
    if operator in _LEVELS[0]:
        return compare(operator, left, right)
    if operator == "&":
        left, right = _text(left), _text(right)
        return ERROR if ERROR in (left, right) else left + right
    a, b = _number(left), _number(right)
    if ERROR in (a, b):
        return ERROR
    try:
        return float({"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                      "/": lambda: a / b, "^": lambda: a ** b}[operator]())
    except (ZeroDivisionError, OverflowError, TypeError):
        return ERROR


def _match(pattern: str, text: str, start: int = 0, *, whole: bool = False) -> int | None:
    """*, ?, ~ 를 쓴 검색. 찾은 위치를 반환한다.

    * 로 나눈 조각을 앞에서부터 한 번씩만 찾는다. 하나의 정규식으로 만들면 되짚기가 폭증한다.
    """
    pieces = [[]]
    for token in re.findall(r"~[*?~]|.", pattern, re.DOTALL):
        if token == "*":
            pieces.append([])
        else:
            pieces[-1].append("." if token == "?" else re.escape(token[-1]))
    compiled = [(re.compile("".join(piece), re.IGNORECASE | re.DOTALL), len(piece)) for piece in pieces]
    first, size = compiled[0]
    found = first.match(text, 0) if whole else first.search(text, start)
    if found is None:
        return None
    position = found.end()
    if whole and len(compiled) == 1:
        return 0 if position == len(text) else None
    for index, (piece, size) in enumerate(compiled[1:], start=1):
        if whole and index == len(compiled) - 1:
            tail = len(text) - size
            return 0 if tail >= position and piece.match(text, tail) else None
        following = piece.search(text, position)
        if following is None:
            return None
        position = following.end()
    return found.start() if pieces[0] else start


# 비교할 때 같은 값으로 보는 키를 만든다.
def _equality_key(value):
    if value is None:
        return 1, ""
    if isinstance(value, bool):
        return 2, value
    return (1, value.casefold()) if isinstance(value, str) else (0, value)


# 참조 범위를 훑은 양을 더하고 상한을 넘으면 계산을 포기한다.
def _spend(cache: dict, amount: int) -> None:
    cache["work"] = cache.get("work", 0) + amount
    if cache["work"] > _WORK_LIMIT:
        raise Unsupported("조건부 서식의 계산량이 너무 많음")


# 조건(비교식·와일드카드)에 맞는 값의 개수를 센다.
def _countif(values, condition, cache: dict) -> float:
    condition = _one(condition)
    values = values if isinstance(values, list) else [values]
    operator, wanted = "=", condition
    if isinstance(condition, str):
        operator, wanted = re.match(r"(<>|<=|>=|=|<|>)?(.*)", condition, re.DOTALL).groups()
        operator = operator or "="
        try:
            wanted = float(wanted)
        except ValueError:
            if operator in ("=", "<>") and any(mark in wanted for mark in "*?~"):
                _spend(cache, len(values))
                return float(sum(
                    (isinstance(v, str) and _match(wanted, v, whole=True) is not None) == (operator == "=")
                    for v in values
                ))
    if operator == "=" and wanted is not ERROR:
        # 같은 범위는 한 번만 세어 두고 칸마다 다시 훑지 않는다.
        counts = cache.setdefault("counts", {})
        if id(values) not in counts:
            _spend(cache, len(values))
            counts[id(values)] = values, Counter(_equality_key(v) for v in values if v is not ERROR)
        return float(counts[id(values)][1][_equality_key(wanted)])
    _spend(cache, len(values))
    return float(sum(compare(operator, value, wanted) is True for value in values))


# 지원하는 Excel 함수를 계산한다. 목록에 없으면 Unsupported를 던진다.
def _call(name: str, args: list, position: tuple[int, int], cache: dict):
    name = name.upper().removeprefix("_XLFN.")
    if name != "COUNTIF":
        _spend(cache, sum(len(arg) for arg in args if isinstance(arg, list)))
    if name in ("AND", "OR"):
        values = [v for v in _flat(args) if v is not None]
        if ERROR in values:
            return ERROR
        return (all if name == "AND" else any)(truth(v) for v in values)
    if name == "NOT":
        return ERROR if _one(args[0]) is ERROR else not truth(args[0])
    if name == "IF":
        if _one(args[0]) is ERROR:
            return ERROR
        return args[1] if truth(args[0]) else (args[2] if len(args) > 2 else False)
    if name == "IFERROR":
        return args[1] if _one(args[0]) is ERROR else args[0]
    if name == "ISERROR":
        return _one(args[0]) is ERROR
    if name == "ISBLANK":
        return _one(args[0]) is None
    if name == "ISNUMBER":
        return isinstance(_one(args[0]), float)
    if name == "ISTEXT":
        return isinstance(_one(args[0]), str)
    if name in ("ROW", "COLUMN") and not args:
        return float(position[name == "COLUMN"])
    if name == "COUNTIF":
        return _countif(*args, cache)
    if name in ("SUM", "MIN", "MAX", "AVERAGE", "COUNT", "COUNTA"):
        values = list(_flat(args))
        if name == "COUNTA":
            return float(sum(v is not None for v in values))
        if ERROR in values:
            return ERROR
        numbers = [v for v in values if isinstance(v, float)]
        if name == "COUNT":
            return float(len(numbers))
        if name == "AVERAGE":
            return sum(numbers) / len(numbers) if numbers else ERROR
        return float({"SUM": sum, "MIN": min, "MAX": max}[name](numbers)) if numbers else 0.0
    if name in ("MOD", "ABS"):
        numbers = [_number(a) for a in args]
        if ERROR in numbers or (name == "MOD" and not numbers[1]):
            return ERROR
        return abs(numbers[0]) if name == "ABS" else numbers[0] % numbers[1]
    if name in ("LEN", "TRIM", "UPPER", "LOWER", "LEFT", "RIGHT", "MID", "EXACT", "SEARCH", "FIND"):
        first = _text(args[0])
        if first is ERROR:
            return ERROR
        if name == "LEN":
            return float(len(first))
        if name == "TRIM":
            return " ".join(first.split())
        if name in ("UPPER", "LOWER"):
            return first.upper() if name == "UPPER" else first.lower()
        if name in ("LEFT", "RIGHT"):
            size = _number(args[1]) if len(args) > 1 else 1.0
            if size is ERROR or size < 0:
                return ERROR
            size = int(size)
            return first[:size] if name == "LEFT" else first[-size:] if size else ""
        if name == "MID":
            start, size = _number(args[1]), _number(args[2])
            if ERROR in (start, size) or start < 1 or size < 0:
                return ERROR
            return first[int(start) - 1:int(start) - 1 + int(size)]
        second = _text(args[1])
        if second is ERROR:
            return ERROR
        if name == "EXACT":
            return first == second
        start = int(_number(args[2])) - 1 if len(args) > 2 else 0
        start = max(start, 0)
        if start > len(second):
            return ERROR
        found = second.find(first, start) if name == "FIND" else _match(first, second, start)
        return ERROR if found is None or found < 0 else float(found + 1)
    raise Unsupported(f"지원하지 않는 함수: {name}")


def evaluate(formula: str, origin: str, target: str, lookup, position: tuple[int, int], cache: dict | None = None):
    """origin 칸 기준으로 적힌 수식을 target 칸에서 계산한다.

    lookup(시트 이름 또는 None, 범위 문자열의 경계) → 값 목록.
    cache는 같은 시트의 계산끼리 참조 범위와 계산량을 공유한다.
    """
    cache = {} if cache is None else cache
    try:
        shifted = Translator("=" + formula.removeprefix("="), origin=origin).translate_formula(target)
        tokens = [t for t in Tokenizer(shifted).items if t.type != Token.WSPACE]
        index = 0

        # 다음 토큰을 소비하지 않고 확인한다.
        def peek():
            return tokens[index] if index < len(tokens) else None

        # 다음 토큰을 꺼내고 위치를 옮긴다.
        def take():
            nonlocal index
            index += 1
            return tokens[index - 1]

        # 우선순위 단계에 따라 이항 연산을 왼쪽부터 계산한다.
        def binary(level):
            if level == len(_LEVELS):
                return unary()
            value = binary(level + 1)
            while (token := peek()) and token.type == Token.OP_IN and token.value in _LEVELS[level]:
                take()
                value = _apply(token.value, value, binary(level + 1))
            return value

        # 앞의 부호와 뒤의 백분율 기호를 적용한다.
        def unary():
            token = take()
            if token.type == Token.OP_PRE:
                value = _number(unary())
                return value if value is ERROR or token.value == "+" else -value
            value = primary(token)
            while (following := peek()) and following.type == Token.OP_POST:
                take()
                number = _number(value)
                value = number if number is ERROR else number / 100
            return value

        # 상수·참조·괄호·함수 호출 하나를 값으로 바꾼다.
        def primary(token):
            if token.type == Token.OPERAND:
                if token.subtype == Token.TEXT:
                    return token.value[1:-1].replace('""', '"')
                if token.subtype == Token.NUMBER:
                    return float(token.value)
                if token.subtype == Token.LOGICAL:
                    return token.value.upper() == "TRUE"
                if token.subtype == Token.ERROR:
                    return ERROR
                sheet, _, area = token.value.rpartition("!")
                bounds = range_boundaries(area.replace("$", ""))
                key = sheet.strip("'").replace("''", "'") or None, bounds
                ranges = cache.setdefault("ranges", {})
                if key not in ranges:
                    ranges[key] = [scalar(v) for v in lookup(*key)]
                    _spend(cache, len(ranges[key]))
                values = ranges[key]
                return values if ":" in area else values[0]
            if token.type == Token.PAREN and token.subtype == Token.OPEN:
                value = binary(0)
                take()
                return value
            if token.type == Token.FUNC and token.subtype == Token.OPEN:
                args = []
                while (following := peek()) and not (following.type == Token.FUNC and following.subtype == Token.CLOSE):
                    if following.type == Token.SEP:
                        take()
                        continue
                    args.append(binary(0))
                take()
                return _call(token.value[:-1], args, position, cache)
            raise Unsupported(f"해석할 수 없는 수식: {formula}")

        result = binary(0)
        if index != len(tokens):
            raise Unsupported(f"해석할 수 없는 수식: {formula}")
        return result
    except Unsupported:
        raise
    except Exception as exc:    # 수식 해석 실패는 문서 전체의 실패가 아니라 경고 대상이다.
        raise Unsupported(f"수식 계산 실패: {formula} ({exc})") from exc
