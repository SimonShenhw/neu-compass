"""The page makes a link only of an address that web/src/models/answerText.ts names, and shows any other as raw Markdown.
So each page a prompt has the model link needs a web test that shows its address as a link, and the address there must be
the one the data gives the model. The web's tests see to the first (searchCore.test.tsx writes each address out), this
one to the second. A new link in a prompt, or an address changed on one side only, fails here.

中文：网页只把 web/src/models/answerText.ts 里写明的地址变成能点的，别的连方括号带网址原样显示。所以提示词让模型给的每个
链接，网页的测试里都要有一条证明它能点，而且那个地址就是数据给模型的那个。前一半归网页的测试管（searchCore.test.tsx 里
把地址写全了），这里管后一半。提示词里多加一个链接，或者只在一边改了地址，这里就会失败。
"""

from __future__ import annotations

import re
from pathlib import Path

from scrapers.class_schedule import SOURCE_URL

ROOT = Path(__file__).resolve().parent.parent
WEB_TESTS = ROOT / "web" / "src" / "models" / "searchCore.test.tsx"
# Each field the prompts have the model link, and an address the data puts in it.
ADDRESSES = {"catalog_url": "https://catalog.northeastern.edu/course-descriptions/cs/", "schedule_url": SOURCE_URL}


def test_the_page_links_every_page_a_prompt_has_the_model_link():
    prompts = "\n".join(path.read_text(encoding="utf-8") for path in sorted((ROOT / "llm" / "prompts").glob("*.py")))
    # A Markdown link's target, a field named for a URL, a URL written out. Not `[…](?:…)`, a pattern of the module's own.
    asked = set(re.findall(r"(?<=\]\()[^()?\n][^()\n]*(?=\))|(?<![.\w])\w+_url\b|\w+://\S+", prompts))
    assert asked == set(ADDRESSES), "a new link: name its address in answerText.ts, show it in the web's test, then here"
    web = dict(re.findall(r"const (\w+) =\s+'(https://[^']+)'", WEB_TESTS.read_text(encoding="utf-8")))
    for field, address in ADDRESSES.items():
        assert web.get(field.removesuffix("_url")) == address, field
