"""
* 인젝션 검사용 정규화: 꾸미거나 숨긴 글자를 펴서 검사용 사본을 만든다.

공격인지 판단하지 않는다 (탐지는 safety/prompt_injection).
결과는 검사에만 쓴다. 화면 표시·문서 비교에는 원문과 normalize.py를 쓴다.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.pipeline.normalizing.normalize import content_key, normalize_text

# 글 방향을 뒤집는 문자(U+202A~202E, U+2066~2069)와 눈에 안 보이는 태그 문자(U+E0000~E007F)
_SUSPICIOUS = re.compile("[\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")
# 눈에 안 보이는 한글 채움 문자 (NFKD를 거치면 U+3164·U+FFA0도 U+1160이 된다)
_FILLERS = "\u115f\u1160"
# 태그 문자로 만들어지는 정상 깃발 이모지(잉글랜드·스코틀랜드·웨일스). 이 셋만 예외로 둔다.
_FLAG_EMOJI = re.compile(
    "\U0001f3f4(?:"
    + "|".join("".join(chr(0xE0000 + ord(c)) for c in code) for code in ("gbeng", "gbsct", "gbwls"))
    + ")\U000e007f"
)


@dataclass(frozen=True)
class DetectionText:
    spaced: str        # 띄어쓰기를 살린 사본 (일반 패턴 검사용)
    compact: str       # 공백·문장 부호까지 뺀 사본 (띄어쓰기 꼼수 검사용)
    has_hidden: bool   # 원문에 수상한 숨은 문자가 있었는지


def normalize_for_detection(text: str) -> DetectionText:
    # 서식 문자(Cf)·결합 문자(Mn)·채움 문자는 글자 사이에 끼워 패턴을 피하는 데 쓰이므로 모두 지운다.
    # NFKD로 먼저 풀어야 "í"처럼 합쳐진 악센트도 떨어진다. 풀린 한글은 normalize_text가 다시 합친다.
    visible = "".join(
        char for char in unicodedata.normalize("NFKD", text)
        if unicodedata.category(char) not in ("Cf", "Mn") and char not in _FILLERS
    )
    spaced = normalize_text(visible).casefold()
    # 숨은 문자는 지우면 흔적이 없어지므로 원문에서 확인한다.
    return DetectionText(spaced, content_key(spaced), bool(_SUSPICIOUS.search(_FLAG_EMOJI.sub("", text))))
