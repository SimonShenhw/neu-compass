"""The web names a plan's direction as the confirmation buttons do in Chinese: DIRECTION_NAMES in
web/src/models/programFormat.ts has the codes and Chinese names of the one in schemas/program_names.py. The web's
table is read from its source, so a name changed or a code added on one side only fails here.

中文：页面上写的方向名，跟确认按钮上的中文名是同一套。前端那张表从源码里读，只在一边改名字、加代号，这里就会失败。
"""

from __future__ import annotations

import re
from pathlib import Path

from schemas.program_names import DIRECTION_NAMES

SOURCE = Path(__file__).resolve().parent.parent / "web" / "src" / "models" / "programFormat.ts"
ROW = r"\[\s*'([^'\\\n]*)',\s*'([^'\\\n]*)',?\s*\]"


def test_the_web_names_the_same_directions_as_the_buttons():
    tables = re.findall(
        r"const DIRECTION_NAMES = new Map<[^(]*\(\[\n(.*?)\n\]\);", SOURCE.read_text(encoding="utf-8"), re.DOTALL
    )
    assert len(tables) == 1, f"{SOURCE.name} has {len(tables)} DIRECTION_NAMES written as Map literals, not one"
    assert re.sub(ROW, "", tables[0]).strip(", \n") == "", "DIRECTION_NAMES holds more than pairs of string literals"
    assert sorted(re.findall(ROW, tables[0])) == sorted((code, name.zh) for code, name in DIRECTION_NAMES.items())
