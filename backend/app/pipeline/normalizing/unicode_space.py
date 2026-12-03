"""
* 공백 종류 통일: NBSP·전각 공백·폭 없는 공백·줄바꿈 → 일반 공백 하나
"""

import re

# 폭 없는 글자 (ZWSP, ZWNJ, ZWJ, WORD JOINER, BOM, SOFT HYPHEN) → 지운다
_ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
# \s는 NBSP( )·전각 공백(　)· ~ ·줄바꿈·탭을 모두 포함한다
_SPACES = re.compile(r"\s+")


def unify_spaces(text: str) -> str:
    """공백 종류·개수 차이를 없앤다. 앞뒤 공백도 뺀다."""
    return _SPACES.sub(" ", _ZERO_WIDTH.sub("", text)).strip()
