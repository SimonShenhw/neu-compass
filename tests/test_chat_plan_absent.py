"""Preserve the historical response and prompt bytes, including the two old retrieval pools.
Check N4 scope separately, compare the two wider pools with their prompts, then replay
their original search inputs for the frozen hashes. Never regenerate the baseline.
中文：单独核对本问范围和两轮扩大后的命中，再重放原检索条件核对历史字节，基线不重录。
"""

import hashlib
import json
import os
from pathlib import Path

# The program 409s name the web front end's 「项目」 where d7c5530 named the Streamlit page's selector (CONTENT-01,
# after R8 deleted the page): only that opening is put back; the rest of each detail is compared as it was frozen.
# 中文：项目 409 把 Streamlit 选择框的名字换成了新前端的「项目」；只还原开头这一段，其余照旧逐字比较。
SELECTOR_RENAMES = {
    "这个专业前缀对应多个项目，请先在「项目」里选择：": "这个专业前缀对应多个项目，请先在上方「你的项目（可选）」里选择：",
    "「项目」里选的项目与问题里的专业前缀不一致；": "上方「你的项目（可选）」选的项目与问题里的专业前缀不一致；",
}


def before_selector_rename(detail: str) -> str:
    """The detail with the selector's d7c5530 name back at its opening. 中文：开头换回 d7c5530 时选择框的名字。"""
    for new, old in SELECTOR_RENAMES.items():
        if detail.startswith(new):
            return old + detail[len(new):]
    return detail


def before_4_6(block: str) -> str:
    """The course block with 4.6's rename undone: each flat list back under its old name, in its place.
    中文：还原 4.6 的改名：每个平铺列表回到原来的名字和位置。"""
    from llm.prompts.chat_v4 import FLAT_PREREQS_KEY

    if block == "(no matches found in catalog)":
        return block

    def renamed(fields, name):
        return {(name if key == FLAT_PREREQS_KEY else key): value for key, value in fields.items()}

    records = json.loads(block)
    for record in records:
        record["recorded_metadata"] = renamed(record["recorded_metadata"], "prereqs")
        if record["answer_evidence"]["catalog"]:
            record["answer_evidence"]["catalog"] = renamed(record["answer_evidence"]["catalog"], "prereq_codes")
    return json.dumps(records, ensure_ascii=False, indent=2)


N4_FROZEN = Path(__file__).parent / "fixtures/chat_no_plan_n4.json"


def _n4_turn(meta: dict, block: str) -> dict:
    """Hash the complete current payload including scope, scores and evidence.
    中文：只略过耗时和提示词版本，范围、分数、证据及当前版课程块原样参与摘要。
    """
    return {
        "http_status": 200,
        "meta_sha256": hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        "course_block_sha256": hashlib.sha256(block.encode()).hexdigest(),
    }


def _check_n4_freeze(turns: dict) -> None:
    snapshot = {"normalization": ["retrieval_ms", "prompt_version"], "turns": turns}
    # Opt-in recording, never update a baseline in place. 中文：显式录制且只许新建，绝不覆盖基线。
    if os.environ.get("N4_RECORD_CHAT_FREEZE") == "1":
        with N4_FROZEN.open("x", encoding="utf-8") as target:
            json.dump(snapshot, target, ensure_ascii=False, indent=2)
            target.write("\n")
    if N4_FROZEN.exists():
        assert snapshot == json.loads(N4_FROZEN.read_text(encoding="utf-8"))


def test_all_unselected_turns_keep_the_base_meta_and_course_block_bytes(monkeypatch):
    from fastapi.testclient import TestClient

    import api.routes.chat as chat
    from eval.route_eval import load_cases, run_eval
    from rag.hybrid import HybridRetriever

    frozen = json.loads((Path(__file__).parent / "fixtures/chat_no_plan_d7c5530.json").read_text())
    assert frozen["base_commit"] == "d7c5530a3707151ab53bad3ad3879f15d683c3f1"
    assert frozen["normalization"] == ["retrieval_ms", "prompt_version"]
    responses, prompts = [], []
    original_post, original_prompt = TestClient.post, chat.build_prompt

    def post(self, *args, **kwargs):
        response = original_post(self, *args, **kwargs)
        responses.append(response)
        return response

    def prompt(*args, **kwargs):
        text = original_prompt(*args, **kwargs)
        prompts.append(text)
        return text

    monkeypatch.setattr(TestClient, "post", post)
    monkeypatch.setattr(chat, "build_prompt", prompt)
    report = run_eval()
    assert report["status"] == "complete"
    keys = [f"{case['case_id']}:{index}" for case in report["cases"] for index in range(len(case["turns"]))]
    assert len(keys) == len(responses) == len(frozen["turns"]) == 53
    prompt_iter = iter(prompts)
    # Only these two pools widened. Compare their current evidence directly and
    # replay the original retrieval inputs below to keep both old byte checks.
    # 中文：只有这两轮扩大了候选池。另用旧检索输入复查原始字节，不重录基线。
    widened = {"filter_anchor:0", "program_versioned:0"}
    n4_turns = {}
    seeds = {"program_selected:0", "program_bad:0", "followup_after_409:1"}
    renamed = details_renamed = 0
    for key, response in zip(keys, responses, strict=True):
        expected = frozen["turns"][key]
        assert response.status_code == expected["http_status"]
        if response.status_code != 200:
            detail = response.json()["detail"]
            assert before_selector_rename(detail) == expected["detail"], key
            details_renamed += before_selector_rename(detail) != detail
            continue
        meta = json.loads(response.text.splitlines()[0])
        meta.pop("retrieval_ms")
        assert meta.pop("prompt_version") == "4.13"
        if key == "stream_rescue_failure:0":  # It now says that the second look failed. The gate's words stood here.
            assert meta["rejection_reason"] == "rescue_failed"
            meta["rejection_reason"] = "max_reranker_sigmoid 0.000 < threshold 0.05"
        block = next(prompt_iter).split("# Courses found (JSON DATA)\n", 1)[1].rsplit("\n\nAnswer:", 1)[0].strip()
        if key in widened:
            n4_turns[key] = _n4_turn(meta, block)
        assert "plan_context" not in meta
        if key in seeds:
            assert meta.pop("scope") == {"action": "plan", "program_id": "synthetic-cs-standard", "legacy_seed": True}
        if key == "program_versioned:0":
            assert meta.pop("scope") == {"action": "plan", "program_id": "synthetic-cs-align"}
        if key in widened:
            records = json.loads(block)
            assert meta["matched_via"] == "hybrid" and len(records) == len(meta["results"]) == 10
            for item, hit in zip(records, meta["results"], strict=True):
                assert all(item[name] == hit[name] for name in ("course_id", "primary_code", "primary_name"))
                assert item["answer_evidence"]["warnings"] == hit["answer_evidence"]["warnings"]
            continue
        assert hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode()).hexdigest() == expected["meta_sha256"], key
        assert hashlib.sha256(before_4_6(block).encode()).hexdigest() == expected["course_block_sha256"], key
        renamed += before_4_6(block) != block
    assert next(prompt_iter, None) is None
    assert renamed  # The undoing is exercised: some of these blocks carry flat lists (26 of 49 at 4.6).
    assert details_renamed == 3  # Every 409 here is a program one: two ambiguous prefixes, one conflict.

    original_search = HybridRetriever.search

    def old_inputs(self, query, *, hard_filters=None, k=10):
        assert "CS " in query
        return original_search(self, query.replace("CS ", "", 1),
                               hard_filters={**(hard_filters or {}), "primary_code_prefix": "CS"}, k=k)

    monkeypatch.setattr(HybridRetriever, "search", old_inputs)
    responses.clear()
    prompts.clear()
    cases = [case for case in load_cases()["cases"] if case["case_id"] + ":0" in widened]
    assert len(cases) == 2
    replay = run_eval(cases)
    # Old retrieval inputs intentionally disagree with the current route cases.
    # 中文：旧检索输入会与当前预期不符，仍须确认两次请求均已真正执行。
    assert replay["execution_status"] == "complete"
    for case, response, prompt_text in zip(cases, responses, prompts, strict=True):
        expected = frozen["turns"][case["case_id"] + ":0"]
        meta = json.loads(response.text.splitlines()[0])
        for field in ("retrieval_ms", "prompt_version", "scope"):
            meta.pop(field, None)
        block = prompt_text.split("# Courses found (JSON DATA)\n", 1)[1].rsplit("\n\nAnswer:", 1)[0].strip()
        assert hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True).encode()).hexdigest() == expected["meta_sha256"]
        assert hashlib.sha256(before_4_6(block).encode()).hexdigest() == expected["course_block_sha256"]
    assert n4_turns.keys() == widened
    _check_n4_freeze(n4_turns)
