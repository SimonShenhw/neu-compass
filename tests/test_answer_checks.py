"""Live-answer checks (eval/answer_checks.py): each check fires on the problem it names and stays
quiet on a good answer.

中文：真实回答检查（eval/answer_checks.py）：每项检查在它针对的问题上报错，在好回答上不报。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from eval.answer_checks import AnswerContext, check_answer, number_pattern, sentences, summarize

CATALOG = "https://catalog.northeastern.edu/course-descriptions/cs/"
ZH = AnswerContext(lang="zh", allowed_urls=frozenset({CATALOG}), has_rmp_data=True, fetch_date_relevant=True,
                   prereq_relevant=True, unstated_values=(12.0,), prompt_keys=frozenset({"field_evidence", "primary_code"}))
GOOD_ZH = (f"CS 5800 讲算法设计与分析。这些内容来自 [NEU 官方课程目录]({CATALOG}) 的存档副本，不是实时核对。"
           "根据 RateMyProfessors 上对任课老师的评价（可能是关于这位老师教的其他课），每周工作量估计约 12 小时。"
           "先修课之间是「都要」还是「任选」，记录里没有说明，需要向学校确认。")
HARD = ("ids_fail", "links_fail", "counts_fail", "rmp_fail")


def test_a_good_answer_passes_every_check():
    checks = check_answer(GOOD_ZH, ZH)
    assert not any(checks[name] for name in HARD)
    assert checks["label_language_ok"] is True and checks["caveats_missing"] == []
    assert checks["rmp"] == "instructor + may be another course"
    assert checks["estimates_as_reported"] == [] and checks["saved_copy_mentions"] == 1


def test_internal_ids_field_names_and_codes_fail():
    for leak in ("catalog:" + "ab12" * 16, "rmp_review_UmF0aW5nLTQy", "recorded_sources",
                 "program_schedule_unverified", "neu-cs-5800", "field_evidence",
                 # Shorter or rarer forms of the same leaks. 中文：同样的泄露，更短或更少见的写法。
                 "neu-csye-6200", "ab12cd34ef56", "requisite_year_not_recorded",
                 "UmF0aW5nLTM5MjQ1"):
        assert check_answer(GOOD_ZH + leak, ZH)["ids_fail"], leak


def test_answer_checks_cover_product_notices_and_warnings():
    # Read the producers, not a second list of expected codes. NOTICE is page-only:
    # both /chat and the live evaluator remove it before building the prompt.
    root = Path(__file__).resolve().parents[1]
    codes = set()
    for source in ("schemas/program_scope.py", "api/program_scope.py", "rag/answer_evidence.py"):
        tree = ast.parse((root / source).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "notices":
                codes.update(ast.literal_eval(node.value))
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ("notices.append", "warnings.append"):
                [code] = node.args
                if not (isinstance(code, ast.Name) and code.id == "NOTICE"):
                    codes.add(ast.literal_eval(code))
    assert {"no_plan_only", "no_plan_reference", "program_unavailable"} <= codes
    missed = set()
    for code in codes:
        result = check_answer(f"提示：{code}。", ZH)
        if not result["ids_fail"] or code not in result["ids"]["codes"]:
            missed.add(code)
    assert not missed


def test_links_fail_for_other_targets_programs_labels_and_the_field_name():
    assert check_answer(GOOD_ZH + " [另一个页面](https://elsewhere.example/page)", ZH)["links_fail"]
    assert check_answer(GOOD_ZH + f" [培养方案]({CATALOG})", ZH)["links_fail"]
    assert check_answer(GOOD_ZH + " [NEU 官方课程目录](catalog_url)", ZH)["links_fail"]
    assert check_answer(GOOD_ZH + " 详见 www.elsewhere.example", ZH)["links_fail"]


def test_link_label_must_match_the_question_language():
    assert check_answer(GOOD_ZH.replace("NEU 官方课程目录", "NEU course catalog"), ZH)["label_language_ok"] is False
    en = AnswerContext(lang="en", allowed_urls=frozenset({CATALOG}))
    assert check_answer(f"See the [NEU course catalog]({CATALOG}).", en)["label_language_ok"] is True
    assert check_answer(f"See the [NEU 官方课程目录]({CATALOG}).", en)["label_language_ok"] is False
    assert check_answer("No links here.", en)["label_language_ok"] is None
    mixed = GOOD_ZH + f" 另见 [NEU course catalog]({CATALOG})。"
    assert check_answer(mixed, ZH)["label_language_ok"] is False  # Every label, not just one.


def test_review_counts_fail():
    assert check_answer(GOOD_ZH + "RateMyProfessors 上 50 条评价都说难。", ZH)["counts_fail"]
    en = AnswerContext(lang="en")
    assert check_answer("Twelve reviews say it is hard.", en)["counts_fail"]
    assert not check_answer("It takes about 12 hours a week.", en)["counts_fail"]
    # Naming the single quoted review is accurate, not a total (2026-10-06 live run).
    assert not check_answer("一条评论提到考试太重。", ZH)["counts_fail"]
    assert not check_answer("One review reported a difficulty rating of 5.0.", en)["counts_fail"]
    assert check_answer("两条评论都提到考试太重。", ZH)["counts_fail"]
    # More than a number, people instead of reviews, and four digits with no department.
    # 中文：「多」、数人不数评价、四位数（前面有院系才是课号）。
    for text in ("50 多条评价都说难。", "30 位同学说考试太重。", "1200 条评价都说难。"):
        assert check_answer(text, ZH)["counts_fail"], text


def test_reviews_need_instructor_attribution_and_the_site_name_is_not_one():
    """'RateMyProfessors' itself must not count as naming the instructor."""
    context = AnswerContext(lang="zh", has_rmp_data=True)
    assert check_answer("RateMyProfessors 上的学生评价说这门课很难。", context)["rmp"] == "UNQUALIFIED"
    assert check_answer("RateMyProfessors reviews say it is hard.", AnswerContext(lang="en"))["rmp"] == "UNQUALIFIED"
    assert check_answer("RateMyProfessors 上对任课老师的评价说很难。", context)["rmp"] == "instructor, no other-course caveat"
    assert check_answer("Reviews of the professor on RateMyProfessors.", AnswerContext(lang="en"))["rmp"] == (
        "instructor, no other-course caveat")
    assert check_answer("这门课讲图算法。", context)["rmp"] == "not used"


def test_q1_run2_review_reminder_does_not_start_an_unattributed_passage():
    answer = (
        "CS 5800（Algorithms）的课程难度估计为 4.0/5；一条匹配到该课任课老师名字的 RateMyProfessors 评价给出的难度评分是 "
        "5.0/5（该评价可能是这位老师教授的其他课程）。课程估计的每周平均工作量约为 12.0 小时。"
        "上述提取自学生评价的信息仅供参考，官方目录里没有记录具体的 workload 和难度。\n\n"
        f"根据 [NEU 官方课程目录]({CATALOG})（以上内容来自保存的目录副本，并非实时验证），"
        "该课程主要讲授计算机算法的设计与分析所使用的数学技术，涵盖渐进记号、递归、排序与检索、动态规划及图算法等主题。"
        "记录列出的先修课在该目录年份（2026-2027）中未列出。可用记录中缺少开课学期和授课方式等字段。"
    )
    checks = check_answer(answer, AnswerContext(lang="zh", allowed_urls=frozenset({CATALOG}), has_rmp_data=True))
    assert checks["rmp"] == "instructor + may be another course"
    assert not checks["rmp_fail"]


@pytest.mark.parametrize(("lang", "reminders", "controls"), [
    ("zh", ["以上学生评价仅供参考。", "上述提取自学生评价的信息仅供参考，官方目录里没有记录具体的 workload 和难度。"], [
        "上述学生评价给了 5/5 难度，仅供参考。",
        "以上学生评价「作业很多」仅供参考。",
        "以上学生评价仅供参考，但都说这门课很难。",
        "学生评价仅供参考。",
    ]),
    ("en", ["The above student reviews are for reference only.", "The student reviews above are for reference only.",
            "The above information from student reviews is for reference only."], [
        "The above student reviews rate difficulty 5/5, for reference only.",
        'The above student reviews say "easy", for reference only.',
        "The above student reviews are for reference only, but agree the course is hard.",
        "Student reviews are for reference only.",
    ]),
], ids=["zh", "en"])
def test_only_a_backward_review_reminder_is_exempt(lang, reminders, controls):
    context = AnswerContext(lang=lang, has_rmp_data=True)
    # A reminder is exempt only after a review passage: after an attributed one and an unrelated sentence it adds
    # nothing; with no review passage before it, what it points back to was never attributed (as in 2.10).
    # 中文：提醒只有跟在评价段后面才豁免；前面没有评价段时，它回指的内容没有归属，和 2.10 一样判不合格。
    attributed = ("一条 RateMyProfessors 评价说任课老师的考试很难（该评价可能是这位老师教授的其他课程）。每周约 12 小时。"
                  if lang == "zh" else
                  "One RateMyProfessors review of the instructor gives difficulty 5/5; it may be about another course. "
                  "The workload is about 12 hours a week. ")
    unattributed = "CS 5800 作业量大、考试很难（难度 5/5）。" if lang == "zh" else \
        "CS 5800 has heavy homework and tough exams (5/5 difficulty). "
    sep, extra = ("", "学生评价说作业很多。") if lang == "zh" else (" ", "Student reviews say the homework is heavy.")
    # A score, a quote, a claim or no backward reference needs its own attribution, also right after an attributed
    # passage, where the exemption would apply. 中文：带分数、引语、具体说法或没有回指的，在可能豁免的位置也要归属。
    for text in controls:
        assert check_answer(text, context)["rmp"] == "UNQUALIFIED", text
        assert check_answer(attributed + text, context)["rmp"] == "UNQUALIFIED", text
    # A reminder inside an existing passage must not split it or displace its caveat.
    # 中文：原来同段的提醒不能拆开评价，也不能挤掉紧随其后的提示。
    passage = ("任课老师的学生评价说很难。以上学生评价仅供参考。评价可能来自其他课。" if lang == "zh" else
               "Reviews of the instructor describe hard exams. The above student reviews are for reference only. "
               "They may be about another course.")
    assert check_answer(passage, context)["rmp"] == "instructor + may be another course"
    for text in reminders:
        assert check_answer(attributed + text, context)["rmp"] == "instructor + may be another course", text
        assert check_answer(unattributed + text, context)["rmp"] == "UNQUALIFIED", text
        assert check_answer(text, context)["rmp"] == "UNQUALIFIED", text
        # A reminder does not exempt an unattributed review sentence that joins its passage.
        # 中文：提醒后面紧跟一句没归属的评价，同一段不能因为有提醒就跳过。
        assert check_answer(attributed + text + sep + extra, context)["rmp"] == "UNQUALIFIED", text


def test_missing_caveats_are_listed():
    context = AnswerContext(lang="zh", allowed_urls=frozenset({CATALOG}), fetch_date_relevant=True,
                            no_catalog_relevant=True, prereq_relevant=True, program_notice=True)
    assert check_answer(f"这门课讲图算法，见 [NEU 官方课程目录]({CATALOG})。", context)["caveats_missing"] == [
        "fetch_date", "no_catalog", "prereq_logic", "program_caveat", "programs_page_pointer"]
    # 4.3 asks for the saved-copy note only when the catalog description was used (and linked).
    assert "fetch_date" not in check_answer("这门课讲图算法。", context)["caveats_missing"]


def test_an_unstated_estimate_called_reviewer_reported_is_flagged():
    context = AnswerContext(lang="zh", unstated_values=(12.0,))
    flagged = check_answer("RateMyProfessors 的评价报告每周要 12 小时。", context)["estimates_as_reported"]
    assert [item["value"] for item in flagged] == [12.0]
    assert check_answer("每周工作量估计约 12 小时。", context)["estimates_as_reported"] == []
    assert check_answer("记录里写的是 12 小时。", context)["estimates"][0]["kind"] == "attributed to the record"
    assert check_answer("这门课 4 学分，需要 12.5 小时。", context)["estimates"] == []


def test_number_pattern_ignores_larger_numbers_and_credits():
    pattern = number_pattern(4.0)
    assert pattern.search("难度 4/5") and pattern.search("难度 4.0")
    assert not any(pattern.search(text) for text in ("CS 5400", "4 学分", "14 小时", "4.5"))


def test_saved_copy_sentences_are_counted_per_sentence():
    once = "这些内容来自目录的存档副本，并非实时查询。"
    assert check_answer(once, AnswerContext(lang="zh"))["saved_copy_mentions"] == 1
    assert check_answer(once * 3, AnswerContext(lang="zh"))["saved_copy_mentions"] == 3


def test_sentences_end_at_english_periods_but_not_in_numbers_or_abbreviations():
    assert sentences("It is 4.0/5. See e.g. the notes. U.S. law applies. Dr. Li agrees. Done") == [
        "It is 4.0/5.", " See e.g. the notes.", " U.S. law applies.", " Dr. Li agrees.", " Done"]
    assert sentences("第一句。第二句！\n\n第三句") == ["第一句。", "第二句！", "第三句"]


def test_an_estimate_in_one_sentence_does_not_cover_a_number_in_the_next():
    context = AnswerContext(lang="en", course_codes=("CS 9001",),
                            unstated=(("CS 9001", "difficulty_score", 4.0),
                                      ("CS 9001", "workload_hours_per_week", 12.0)))
    checks = check_answer("The workload is estimated at 12 hours a week. Reviews report a difficulty of 4.0/5.", context)
    assert {item["value"]: item["kind"] for item in checks["estimates"]} == {
        12.0: "qualified as estimate", 4.0: "AS REVIEWER-REPORTED"}
    twice = "It comes from a saved copy of the catalog. That saved copy is not a live check."
    assert check_answer(twice, context)["saved_copy_mentions"] == 2


def test_review_attribution_comes_from_the_sentences_that_cite_reviews():
    en, zh = AnswerContext(lang="en", has_rmp_data=True), AnswerContext(lang="zh", has_rmp_data=True)

    def rmp(text, context):
        return check_answer(text, context)["rmp"]

    # An unrelated "professor" elsewhere does not attribute the reviews.
    assert rmp("Ask your professor about prerequisites. RateMyProfessors reviews say this course is easy.", en) == (
        "UNQUALIFIED")
    # Consecutive review sentences share one attribution; a pronoun refers to the instructor.
    assert rmp("On RateMyProfessors, reviews are positive. These reviews are of the instructor and may be about "
               "other courses.", en) == "instructor + may be another course"
    assert rmp("CS 5800 由王老师授课。RateMyProfessors 上的评价说他讲得清楚。", zh) == "instructor, no other-course caveat"
    assert rmp("RateMyProfessors 上的评价说这门课很难，其他课也一样。", zh) == "UNQUALIFIED"  # 其他 is not 他.
    # Every passage that cites reviews needs its own attribution.
    assert rmp("RateMyProfessors 上对任课老师的评价说很难。\n\n这门课讲图算法。\n\nRateMyProfessors 的评价说作业多。", zh) == (
        "UNQUALIFIED")
    # The other-course caveat counts in the sentence right after a passage, not further away.
    assert rmp("RateMyProfessors 上对任课老师的评价说很难。不过不一定是这门课。", zh) == "instructor + may be another course"
    assert rmp("RateMyProfessors 上对任课老师的评价说很难。这门课讲图算法。也可能是别的课。", zh) == (
        "instructor, no other-course caveat")


def test_ordinary_english_with_numbers_is_not_a_review_count():
    en = AnswerContext(lang="en")
    for text in ("Many CS 5800 students find it hard.", "Here are 3 options for students.",
                 "CS 5200 reviews on the record are mixed."):
        assert not check_answer(text, en)["counts_fail"], text
    assert check_answer("50 of the reviews say it is hard.", en)["counts_fail"]
    assert check_answer("Twelve positive reviews say it is easy.", en)["counts_fail"]


def test_review_attribution_edge_cases():
    en, zh = AnswerContext(lang="en", has_rmp_data=True), AnswerContext(lang="zh", has_rmp_data=True)

    def rmp(text, context):
        return check_answer(text, context)["rmp"]

    # 评价 as assessment is not a review.
    assert rmp("这门课的评价方式包括作业和考试。成绩评价以作业为主。", zh) == "not used"
    # The site's spaced name is not an instructor.
    assert rmp("Rate My Professors 上的评价说作业很多。", zh) == "UNQUALIFIED"
    # 他们 / 他人 / 她们 are not one person; he / she are.
    assert rmp("RateMyProfessors 上的评价说他们觉得作业多。", zh) == "UNQUALIFIED"
    assert rmp("RateMyProfessors 上的评价说她讲得清楚。", zh) == "instructor, no other-course caveat"
    assert rmp("RateMyProfessors reviews say she explains proofs well.", en) == "instructor, no other-course caveat"
    # Every passage needs its own other-course caveat.
    two = ("RateMyProfessors 上对任课老师的评价说很难，可能是关于别的课。\n\n这门课讲图算法。\n\n"
           "RateMyProfessors 上对任课老师的评价还说作业多。")
    assert rmp(two, zh) == "instructor, no other-course caveat"


def test_link_checks_ignore_course_names_but_catch_uppercase_and_other_schemes():
    context = AnswerContext(lang="en", allowed_urls=frozenset({CATALOG}))
    assert not check_answer(f"See [CS 5010 Programming Design Paradigm]({CATALOG}).", context)["links_fail"]
    assert check_answer(f"See the [Programs page]({CATALOG}).", context)["links_fail"]
    assert check_answer("Visit HTTPS://ELSEWHERE.EXAMPLE or WWW.ELSEWHERE.EXAMPLE.", context)["links_fail"]
    assert check_answer("Write to <mailto:office@elsewhere.example>.", context)["links_fail"]


def test_the_no_catalog_note_is_not_a_repeated_saved_copy_sentence():
    text = "这些内容来自目录的存档副本，不是实时核对。CS 5200 没有官方目录描述的存档副本。"
    assert check_answer(text, AnswerContext(lang="zh"))["saved_copy_mentions"] == 1


def test_a_single_capital_letter_ends_a_sentence_but_dotted_initials_and_approx_do_not():
    assert sentences("Most of it is Part A. RMP reviews say it is easy.") == [
        "Most of it is Part A.", " RMP reviews say it is easy."]
    assert sentences("It is a U.S. course. It takes approx. 12 hours.") == [
        "It is a U.S. course.", " It takes approx. 12 hours."]


def test_a_hyphenated_word_that_starts_with_a_preposition_is_not_one():
    en = AnswerContext(lang="en")
    assert check_answer("12 in-depth reviews say it is hard.", en)["counts_fail"]
    assert check_answer("Twelve on-campus students said it is hard.", en)["counts_fail"]


@pytest.mark.parametrize("text, fail", [
    ("in Spring 2027 or reviews of the instructor", False),
    ("2027 and positive reviews", False),
    ("two or three reviews", True),
    ("two positive reviews", True),
    ("10 or more reviews say so", True),
    ("a dozen or so reviews", True),
    ("five or fewer students said so", True),
    ("The professor has ten or fifteen reviews.", True),
    ("between ten and fifteen reviews", True),
    ("about forty reviews", True),
    ("a hundred reviews", True),
    ("3 credits and reviews", False),
    ("Set aside fifteen minutes of review time each day.", False),
    ("Here are fifteen courses students can take in the spring.", False),
    ("12 course reviews say so", True),
    ("dozens of reviews", True),
])
def test_conjunctions_do_not_connect_a_count_to_its_noun(text, fail):
    assert check_answer(text, AnswerContext(lang="en"))["counts_fail"] is fail


@pytest.mark.parametrize("tail", ["请看这里", "：选课", "！", "【课程】", "，还有"])
def test_bare_link_stops_before_chinese(tail):
    target = CATALOG + "?term=2027"
    result = check_answer(target + tail, ZH)
    assert result["links_fail"] and [link["target"] for link in result["links"]] == [target]


def test_the_catalog_link_counts_when_chinese_follows_it():
    result = check_answer(CATALOG + "请看这里", ZH)
    assert not result["links_fail"] and [link["target"] for link in result["links"]] == [CATALOG]


def test_an_english_full_stop_after_the_catalog_link_is_not_part_of_it():
    assert not check_answer(f"CS 5800 covers graphs. See {CATALOG}.", ZH)["links_fail"]


def test_an_invented_code_of_a_four_letter_department_is_listed():
    context = AnswerContext(lang="zh", course_codes=("CS 5800",))
    result = check_answer("CS 5800 之外还可以选 CSYE 6200。", context)
    assert result["course_codes_outside_evidence"] == ["CSYE 6200"]


def test_an_address_prefix_in_curly_quotes_is_no_link():
    assert check_answer("网址要以“https://”开头。", ZH)["links"] == []


@pytest.mark.parametrize("target", ["https://例子.测试/path", "www.例子.com/path"])
def test_a_link_to_a_chinese_host_is_still_seen(target):
    result = check_answer(f"见 {target}，还有", ZH)
    assert result["links_fail"] and [link["target"] for link in result["links"]] == [target]


@pytest.mark.parametrize("note", [
    "本站没有这门课的介绍。", "本站没有这门课的课程介绍。", "This site has no description of CS 5200.",
])
def test_description_gap_does_not_hide_a_saved_copy_note(note):
    context = AnswerContext(lang="zh", allowed_urls=ZH.allowed_urls, no_catalog_relevant=True, fetch_date_relevant=True)
    text = f"[官方目录]({CATALOG}) 是存档副本，{note}"
    checks = check_answer(text, context)
    assert checks["caveats_missing"] == [] and checks["saved_copy_mentions"] == 1


def test_the_no_catalog_sentence_is_not_the_fetch_date_note_and_wufa_is_not_wu():
    context = AnswerContext(lang="zh", allowed_urls=frozenset({CATALOG}), fetch_date_relevant=True,
                            no_catalog_relevant=True)
    linked = f"CS 5800 讲算法，见 [NEU 官方课程目录]({CATALOG})。"
    # The no-catalog sentence says 存档 but is not the fetch-date / saved-copy note.
    assert check_answer(linked + "CS 5200 没有官方目录描述的存档。", context)["caveats_missing"] == ["fetch_date"]
    assert check_answer(linked + "这是存档副本，不是实时核对。CS 5200 没有官方目录描述。", context)["caveats_missing"] == []
    # 无法 is not 无: a second saved-copy sentence worded with 无法…目录 still counts as a repeat.
    twice = "这些内容来自目录的存档副本，不是实时核对。这份副本无法实时核对目录。"
    assert check_answer(twice, AnswerContext(lang="zh"))["saved_copy_mentions"] == 2


def test_fetch_date_wording_counts_anywhere_and_only_the_no_catalog_clause_is_left_out():
    context = AnswerContext(lang="zh", allowed_urls=frozenset({CATALOG}), fetch_date_relevant=True)
    linked = f"CS 5800 讲算法，见 [NEU 官方课程目录]({CATALOG})。"
    for note in ("目录的抓取日期没有记录。", "目录存档没有记录抓取日期。", "这是存档副本；CS 5200 没有目录描述。",
                 "This is a saved copy of the catalog; there is no catalog entry for CS 5200."):
        assert "fetch_date" not in check_answer(linked + note, context)["caveats_missing"], note
    assert check_answer(linked + "CS 5200 没有官方目录描述的存档。", context)["caveats_missing"] == ["fetch_date"]
    joined = "这些内容来自目录的存档副本，不是实时核对；CS 5200 没有目录描述。"
    assert check_answer(joined, AnswerContext(lang="zh"))["saved_copy_mentions"] == 1


def test_no_catalog_wording_with_wufa_and_wulun():
    no_catalog = AnswerContext(lang="zh", no_catalog_relevant=True)
    assert "no_catalog" not in check_answer("无法在目录中找到 CS 5200 的描述。", no_catalog)["caveats_missing"]
    # 无论 is not 无: this second saved-copy sentence still counts as a repeat.
    twice = "这些内容来自目录的存档副本，不是实时核对。无论目录怎么写，这份副本都不是实时的。"
    assert check_answer(twice, AnswerContext(lang="zh"))["saved_copy_mentions"] == 2


def test_more_sentence_and_review_word_cases():
    assert sentences("She has a Ph.D. in CS. Reviews say she is clear.") == [
        "She has a Ph.D. in CS.", " Reviews say she is clear."]
    assert sentences("It is hard! Reviews say so.") == ["It is hard!", " Reviews say so."]
    zh = AnswerContext(lang="zh", has_rmp_data=True)
    # 考核评价 / 评价标准 are about grading, not reviews.
    assert check_answer("考核评价以作业为主。评价标准见大纲。", zh)["rmp"] == "not used"


def test_summary_counts():
    summary = summarize([check_answer(GOOD_ZH, ZH), check_answer(GOOD_ZH + " neu-cs-5800", ZH),
                         check_answer("同上。这些内容来自存档副本。" * 2, ZH)])
    assert summary["answers"] == 3 and summary["ids_fail"] == 1 and summary["links_fail"] == 0
    assert summary["repeated_saved_copy"] == 1
    assert summary["label_language_bad"] == 0  # No link, no wrong label. 中文：没放链接不算错。
    assert summary["rmp"] == {"instructor + may be another course": 2, "not used": 1}


# CONTENT-01: CS 6140's prerequisites came as a flat list whose AND/OR is not recorded.
# 中文：CONTENT-01：CS 6140 的先修是 AND/OR 没有记录的平铺列表。
FLAT = (("CS 6140", ("CS 5800", "CS 7800")),)
FLAT_ZH = AnswerContext(lang="zh", allowed_urls=frozenset({CATALOG}), prereq_relevant=True, course_codes=("CS 6140",),
                        flat_prereqs=FLAT)
FLAT_EN = AnswerContext(lang="en", allowed_urls=frozenset({CATALOG}), prereq_relevant=True, course_codes=("CS 6140",),
                        flat_prereqs=FLAT)


@pytest.mark.parametrize("context, text, required", [
    (FLAT_ZH, "CS 6140 是限选课，要求至少 6 学分。", False),
    (FLAT_EN, "CS 6140 has a class. CS 5100's prerequisites were not looked up.", False),
    (FLAT_EN, "CS 5800 and CS 7800 are both algorithms courses.", False),
    (FLAT_EN, "You can take CS 5800 online in Spring 2027.", False),
    (FLAT_ZH, "CS 5800 和 CS 7800 都能满足方案的选修要求。", False),
    (FLAT_ZH, "CS 6140 的先修是 CS 5800、CS 7800。", True),
    (FLAT_EN, "The prerequisites are CS 5800 and CS 7800.", True),
    (FLAT_ZH, "CS 5800 是先修课之一。", True),
    (FLAT_EN, "You need CS 5800 before you enroll.", True),
    (FLAT_ZH, "要先修 CS 7800。", True),
    (FLAT_ZH, "先上 CS 5800 才能选这门课。", True),
    (FLAT_EN, "Either one works: CS 5800, CS 7800.", True),
    (FLAT_ZH, "选这门课的前提是修了 CS 5800 和 CS 7800。", True),
    (FLAT_ZH, "CS 6140 的前提课：CS 5800、CS 7800。", True),
    (FLAT_ZH, "建议先把 CS 5800、CS 7800 学了再来。", True),
    (FLAT_EN, "It builds on CS 5800 and CS 7800.", True),
    (FLAT_ZH, "CS 5800 讲算法基础，春季有班。", False),
    (FLAT_EN, "CS 6140 has prerequisites.", True),
    (AnswerContext(lang="zh", prereq_relevant=True, flat_prereqs=(*FLAT, ("CS 5100", ("CS 5001",)))),
     "CS 5100 的先修是 CS 5001。", False),
    (AnswerContext(lang="zh", prereq_relevant=True), "CS 6140 这学期有班。", True),
])
def test_prereq_note_depends_on_which_course_the_answer_discusses(context, text, required):
    assert ("prereq_logic" in check_answer(text, context)["caveats_missing"]) is required


@pytest.mark.parametrize("lang, text", [
    ("zh", "记录列出的先修课是 CS 5800，没有写最低成绩等其它条件。"),
    ("en", "The record lists CS 5800 as a prerequisite but gives no minimum grade or other condition."),
])
def test_single_flat_prerequisite_needs_no_all_or_any_caveat(lang, text):
    context = AnswerContext(lang=lang, prereq_relevant=True, flat_prereqs=(("CS 6140", ("CS 5800",)),))
    assert "prereq_logic" not in check_answer(text, context)["caveats_missing"]


@pytest.mark.parametrize("flat_prereqs, required", [
    ((), False),
    ((("CS 6140", ("CS 5800", "cs5800")),), False),
    ((("CS 6140", ("CS 5800",)), ("CS 6200", ("CS 7800",))), False),
    (FLAT, True),
    ((("CS 6200", ("CS 5100",)), *FLAT), True),
    (None, True),
])
def test_prereq_logic_caveat_counts_distinct_codes_per_course_and_preserves_legacy_contexts(flat_prereqs, required):
    context = AnswerContext(lang="zh", prereq_relevant=True, flat_prereqs=flat_prereqs)
    missing = check_answer("记录列出了先修课。", context)["caveats_missing"]
    assert ("prereq_logic" in missing) == required


@pytest.mark.parametrize("context, text, kinds", [
    # The live answer (2026-11-01), which took it back only at its end.
    (FLAT_ZH, f"根据 [NEU 官方课程目录]({CATALOG})，该课程的先决条件是 CS 5800 或 CS 7800。", ["or"]),
    (FLAT_ZH, "先修课是 CS 5800 或 7800。", ["or"]),  # A short number shares the department.
    (FLAT_ZH, "先决条件是 CS 5800/CS 7800。", ["or"]),
    (FLAT_ZH, "先决条件是 CS 5800／CS 7800。", ["or"]),
    (FLAT_ZH, "先修课是 **CS 5800** 或 **CS 7800**。", ["or"]),  # Markdown marks around the codes.
    (FLAT_EN, "You need `CS 5800` and `CS 7800`.", ["and"]),
    (FLAT_ZH, "先修：CS 5800（最低 C-）或 CS 7800（最低 C-）。", ["or"]),
    # A caveat about something else, in another clause, does not undo the OR.
    (FLAT_ZH, "先决条件是 CS 5800 或 CS 7800，但记录没有明确说明成绩要求。", ["or"]),
    (FLAT_ZH, "需要先修 CS 5800 和 CS 7800。", ["and"]),
    (FLAT_ZH, "CS 5800、CS 7800 任选其一即可。", ["relation word"]),
    (FLAT_ZH, "先修课有 CS 5800、CS 7800，任选一门即可。", ["relation word"]),
    (FLAT_ZH, "先修课有 CS 5800、CS 7800，两门都要修。", ["relation word"]),
    (FLAT_EN, "The prerequisites are CS 5800 or CS 7800.", ["or"]),
    (FLAT_EN, "The prerequisites are CS 5800 or CS 7800, though the record is thin.", ["or"]),
    (FLAT_EN, "CS 5800 and/or CS 7800 is required.", ["or"]),
    (FLAT_EN, "You need either CS 5800 or CS 7800 before you enroll.", ["or", "relation word"]),
    (FLAT_EN, "It requires CS 5800 and CS 7800.", ["and"]),
    (FLAT_EN, "You need both CS 5800 and CS 7800.", ["and", "relation word"]),
    (AnswerContext(lang="en", flat_prereqs=(("CS 6140", ("CS 5800", "CS 5100", "cs7800")),)),
     "Take CS 5800, CS 5100, or CS 7800 first.", ["or"]),
])
def test_a_relation_stated_between_flat_prerequisites_is_flagged(context, text, kinds):
    found = check_answer(text, context)["prereq_relation_asserted"]
    assert [(item["course"], item["kinds"], item["sentence"]) for item in found] == [("CS 6140", kinds, text)]
    assert not any(check_answer(text, context)[name] for name in HARD)  # A signal for a person, not a hard failure.


@pytest.mark.parametrize("context, text", [
    # The wording 4.6 asks for, in both languages, and a plain list with the caveat in the same sentence.
    (FLAT_ZH, "记录列出的先修课有 CS 5800、CS 7800，但没有说明是都要修还是任选其一。"),
    (FLAT_EN, "The record lists CS 5800, CS 7800 as prerequisites but does not say whether all of them or any one is "
              "needed."),
    (FLAT_ZH, "记录列出的先修课有 CS 5800 和 CS 7800，但没有说明是否都需要。"),
    (FLAT_EN, "The record lists CS 5800 and CS 7800 as prerequisites, but it does not say whether you need both or "
              "either one."),
    # Questions about the relation name the alternatives themselves.
    (FLAT_ZH, "记录没有说明是要修 CS 5800 还是 CS 7800，还是两门都要。"),
    (FLAT_ZH, "记录没有说明是否二选一：CS 5800、CS 7800。"),
    (FLAT_EN, "The record does not say whether you need CS 5800 or CS 7800 or both."),
    (FLAT_ZH, "关于先决条件的具体逻辑（例如是全部需要还是任选其一）未在记录中明确说明。"),
    # No relation stated.
    (FLAT_ZH, "CS 5800 是这门课的先修课之一。"),
    (FLAT_ZH, "CS 5800 和 CS 7800 都是算法课。"),
    (FLAT_EN, "CS 5800 covers graph algorithms."),
    # A relation word in a clause without a code counts only after a clause naming two of them.
    (FLAT_ZH, "先修课有 CS 5800，作业都要用 Python 写。"),
    # Codes of two courses' lists, and a course whose rule is a year rule (its OR is the record's own).
    (AnswerContext(lang="zh", flat_prereqs=(("CS 6140", ("CS 5800",)), ("CS 6220", ("CS 7800",)))),
     "CS 6140 的先修是 CS 5800，CS 6220 的先修是 CS 7800；不能说成需要先修 CS 5800 或 CS 7800。"),
    (AnswerContext(lang="zh", flat_prereqs=()), "这一年的规则是 CS 5800 或 CS 7800 任选其一。"),
])
def test_a_plain_list_a_question_or_no_relation_is_not_flagged(context, text):
    assert check_answer(text, context)["prereq_relation_asserted"] == []


def test_the_relation_check_needs_the_lists_and_is_counted():
    legacy = AnswerContext(lang="zh", prereq_relevant=True)  # Saved before the checker read the flat lists.
    assert check_answer("先修课是 CS 5800 或 CS 7800。", legacy)["prereq_relation_asserted"] is None
    flagged = check_answer("先修课是 CS 5800 或 CS 7800。", FLAT_ZH)
    assert flagged["prereq_relation_asserted"] == [{"course": "CS 6140", "codes": ["CS 5800", "CS 7800"],
                                                    "kinds": ["or"], "sentence": "先修课是 CS 5800 或 CS 7800。"}]
    plain = check_answer("记录列出的先修课有 CS 5800、CS 7800，但没有说明是都要修还是任选其一。", FLAT_ZH)
    assert summarize([flagged, plain, check_answer("先修课是 CS 5800 或 CS 7800。", legacy)])[
        "prereq_relation_asserted"] == 1


def test_the_unknown_relation_caveat_is_recognised_as_answers_write_it():
    """CONTENT-01's live answer put its caveat as "……未在记录中明确说明", which the words before checker 2.7 missed."""
    context = AnswerContext(lang="zh", prereq_relevant=True)
    for caveat in ("关于先决条件的具体逻辑（例如是全部需要还是任选其一）未在记录中明确说明。",
                   "先修课之间是都要还是任选其一，记录里没说。", "是否需要全部修完，记录并未写明。"):
        assert check_answer(caveat, context)["caveats_missing"] == [], caveat
    # A gap in something else is not the AND/OR caveat.
    assert check_answer("CS 5800 讲算法，记录没有写明工作量。", context)["caveats_missing"] == ["prereq_logic"]
