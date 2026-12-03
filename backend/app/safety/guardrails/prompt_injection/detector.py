"""프롬프트 인젝션 탐지.

의심 규칙을 알려주기만 한다. 표시할지 차단할지는 부르는 쪽이 정한다
(문서는 지우면 변경이 누락되므로 표시, 챗봇 질문은 차단 가능).

사용:
    text = normalize_for_detection(원문)   # app.pipeline.normalizing.detection_normalize
    hits = detect_injection(text.compact, text.has_hidden)
"""

from app.safety.guardrails.prompt_injection.patterns import PATTERNS


def detect_injection(compact: str, has_hidden: bool = False) -> list[str]:
    """걸린 규칙 이름 목록. 비어 있으면 의심 없음.

    compact:    공백·문장 부호를 뺀 소문자 검사용 사본
    has_hidden: 원문에 수상한 숨은 문자가 있었는지
    """
    # 모든 패턴을 대조해 걸린 규칙 이름을 모은다.
    found = [name for name, pattern in PATTERNS.items() if pattern.search(compact)]
    # 숨은 문자는 정규화 때 지워지므로 따로 받은 표시를 규칙으로 더한다.
    if has_hidden:
        found.append("hidden_char")
    return found
