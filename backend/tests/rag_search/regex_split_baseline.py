"""회귀 비교에 사용하는 기존 정규식 기반 질문 분리 로직."""
import re

FINAL_LIMIT = 5

_CONNECTED = re.compile(r"(?<=[고며]),?\s+(?=(?:또한\s+|그리고\s+)?[^?？,]{1,40}(?:은|는|이|가)\s)")
_SUBJECT = re.compile(r"\b([\w-]{2,}?)(?:에서는|에서|은|는|이|가|을|를)(?=\s)")
_QUESTION_WORD = re.compile(r"\b(?:언제|어디|왜|어떻게|얼마나|몇|무엇|어느|어떤)")
_REFERENCE = re.compile(r"\b(?:그때|그것|그 경우|이 경우|해당|같은 방식|그럼|그러면)")


def split_question(question: str) -> list[str]:
    sentences = [s for s in re.split(r"(?<=[?？])\s*", question) if s.strip()]
    parts = [part.strip() for part in (
        sentences if len(sentences) > 1 else _CONNECTED.split(question)
    )]
    if not 2 <= len(parts) <= FINAL_LIMIT:
        return [question]
    # 연결된 절도 그 자체로 정보를 요청해야 한다.
    if any(not (part.endswith(("?", "？")) or _QUESTION_WORD.search(part)) for part in parts):
        return [question]
    seen = set()
    for index, part in enumerate(parts):
        subject = _SUBJECT.search(part)
        if not subject or (index and _REFERENCE.search(part)):
            return [question]
        # 첫 조사 앞의 주제어를 명사 수식어까지 포함해 비교한다.
        words = set(re.findall(r"[\w-]{2,}", part[:subject.end(1)].casefold()))
        if seen & words:
            return [question]
        seen.update(words)
    return parts


