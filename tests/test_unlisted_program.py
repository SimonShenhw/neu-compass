"""Degree recognition and offline release checks. 中文：认名、回显、档位和离线过线条件。"""

import json
from collections import Counter

import pytest

from schemas.program_scope import resolve_scope
from schemas.unlisted_program import clean_name, echo_names, find_unlisted
from scripts.eval_unlisted_program import DATA, load_table, main, regression, score

CASES = load_table(DATA / "unlisted_program_cases_v1.json")


@pytest.mark.parametrize("query", [
    "DS 5220 属于本专业的必修课吗？", "可以跨专业选修核心课吗？", "顺利完成硕士需要修哪些核心课？",
    "在线网络安全硕士的核心课有哪些？", "波士顿校区硕士的必修课", "西雅图硕士的核心课",
    "理工科硕士的必修课", "专业学位硕士的核心课", "帮我翻译专业培养方案",
])
def test_review_chinese_false_positives(query):
    decision = resolve_scope(query, selected_program="DS")
    assert decision.notice_line is None and not decision.unlisted_names


@pytest.mark.parametrize("phrase", [
    "master's in order to graduate", "master's in total", "MS in person", "master's in addition",
    "master's in the future", "master's in California", "Master's of Science",
    "the On-Campus program", "the Hybrid program", "the Roux Institute program", "the CPS program",
    "MS in Comp. Sci.", "MS in Data Sci.", "MS in Info. Sys.", "MS in Information Sys.",
    "MS in Materials Sci.", "MS in Library Info.", "MS in Complex Sys.",
    "MS in US", "MS in Canada", "MS in California", "MS in Online", "MS in On-Campus",
    "MS in Hybrid", "MS in Co-op", "MS in Fall", "MS in Toronto", "MS in MBA",
])
def test_review_english_false_positives(phrase):
    decision = resolve_scope(f"Core courses for {phrase}?")
    assert decision.notice_line is None and not decision.unlisted_names


@pytest.mark.parametrize("phrase", [
    "Master of Arts in Teaching English",
    "Graduate Certificate in Teaching English to Speakers of Other Languages",
    "Graduate Certificate in Medical Spanish",
    "Master of Arts in Modern British History",
    "Master of Arts in Latin America",
    "Master of Arts in Modern Europe",
    "Master of Arts in Global South Studies",
    "MS in Pacific Northwest Ecology",
    "MS in Integrated STEM Education",
    "Master of Science in Teaching STEM",
    "MS in Applied STEM Education",
    "MS in Applied I/O Psychology",
    "MS in Applied I-O Psychology",
    "MS in Applied A/B Testing",
    "MS in Science Curriculum",
    "the MS in Mechanical engineering",
    "the MS in Computer engineering",
    "the MS in Artificial intelligence",
    "the MS in Women's studies",
    "the MS in Robotics In Boston",
    "Master of Arts in Modern United States History",
])
def test_ambiguous_title_drops_notice(phrase):
    decision = resolve_scope(f"What are the required courses for {phrase}?")
    assert decision.unlisted_names == ()
    assert decision.notice_line is None


@pytest.mark.parametrize("phrase,name", [
    ("the MS in Robotics program", "MS in Robotics"),
    ("the MS in Robotics in Boston", "MS in Robotics"),
    ("the MS in Cybersecurity at Northeastern", "MS in Cybersecurity"),
    ("the MS in Robotics I am admitted to", "MS in Robotics"),
])
def test_unambiguous_title_keeps_notice(phrase, name):
    decision = resolve_scope(f"What are the required courses for {phrase}?")
    assert decision.notice_line == "S"
    assert decision.unlisted_names == (name,)


@pytest.mark.parametrize("tail", ["I", "A", "I am considering", "Boston-based", "GRE", "Ontario"])
def test_complete_boundary_word(tail):
    assert find_unlisted(f"MS in Robotics {tail}", ()) == ("MS in Robotics",)


@pytest.mark.parametrize("tail", [
    "A.", "I?", "I-O", "A/B", "A-level", "I/O", "a/b", "i-o", "STEM-based", "Canada",
    "UK", "US", "Chinese", "West", "In", "systems", "machine learning", "data science",
])
def test_incomplete_boundary_word(tail):
    assert find_unlisted(f"MS in Robotics {tail}", ()) == ()


@pytest.mark.parametrize("query", [
    "MS in Teaching English? MSAI core courses?",
    "MSBA、MS in Applied I/O Psychology 的核心课有哪些？",
    "Core courses for MS in Mechanical engineering or MSAI?",
    "MS in Robotics In Boston? MS in Finance core courses?",
    "MS in Robotics-MSAI engineering core courses?",
])
def test_rejected_name_cannot_change_another_echo(query):
    # Never shorten a list of names or expose an acronym inside a rejected title.
    # 中文：不能缩短原提醒的名单，也不能单独回显被拒绝名称里的缩写。
    decision = resolve_scope(query, selected_program="DS")
    assert decision.unlisted_names == ()
    assert decision.notice_line is None


def test_skipped_subject_keeps_other_name():
    # Research makes the first title ambiguous. MSAI still stands on its own.
    # 中文：Research 让前一个名字存疑，独立的 MSAI 仍要回显。
    assert find_unlisted("Core courses for MS in Operations Research and MSAI?", ()) == ("MSAI",)


def test_mixed_case_word_keeps_other_name():
    # The i in iOS is not a standalone lowercase word.
    # 中文：iOS 开头的 i 不能单独当作小写词，后面的 MSAI 仍要回显。
    assert find_unlisted("Core courses for MS in Robotics iOS track and MSAI?", ()) == ("MSAI",)


def test_dotted_initial_keeps_other_name():
    # Skip the title ending in A.I. without dropping the separate acronym.
    # 中文：跳过带 A.I. 的学位名，保留另一个缩写 MSAI。
    assert find_unlisted("Core courses for MPS in Applied A.I. and MSAI?", ()) == ("MSAI",)


def test_sentence_final_abbreviation_is_not_a_subject():
    # The final period alone would otherwise count as a clean boundary.
    # 中文：句末的点本身是干净结尾，仍要排除带点的学科缩写。
    assert find_unlisted("Core courses for MS in Comp.", ()) == ()


def test_clarify_checks_name_against_selected_program():
    # The unresolved pathway has no decision program, but the page still identifies CS.
    # 中文：方向尚待确认，范围决定里没有项目，仍按页面的 CS 排除 Computer。
    query = "MS in Computer? CS Align core courses"
    assert find_unlisted(query, ()) == ("MS in Computer",)
    decision = resolve_scope(query, selected_program="CS")
    assert decision.action == "clarify" and decision.program is None
    assert decision.unlisted_names == ()


# Reject the entire candidate when only a prefix of the subject can be read.
# 中文：只读出学科名前半截时整段放弃，不用残缺的名字出说明。
@pytest.mark.parametrize("query,page", [
    ("Which required courses cover MSSQL?", None),
    ("必修课里有教 MSSQL 的吗？", "DS"),
    ("想去 MSRA 实习，第一学期需要修哪些课？", "DS"),
    ("Which required courses use MSVC?", None),
    ("What required courses cover analyzing MSFT stock data?", "DS"),
    ("I'm doing my MS in Massachusetts, what are the core courses?", "DS"),
    ("What are the required courses for an MS in Washington?", None),
    ("我在读 MS in Ontario，第一学期需要修哪些课？", "DS"),
    ("Is this MS in English, and what are the core courses?", "DS"),
    ("Which required courses cover reducing latency under 50 ms in Java?", None),
    ("What are the core courses for MPS in Applied A.I.?", "DS"),
    ("What are the core courses for MS in Generative AI?", None),
    ("MS in Applied ML 的核心课有哪些？", "DS"),
    ("What are the core courses for Graduate Certificate in Generative AI?", None),
    ("What are the core courses for MS in Enterprise IT?", None),
    ("What are the core courses for MS in Operations Research?", None),
    ("MS in Operations Research 的核心课有哪些？", "DS"),
    ("What are the required courses for MS in Clinical Research?", None),
    ("What are the core courses for MS in Project and Program Management?", None),
    ("What are the core courses for MS in Urban and City Planning?", "DS"),
    ("What are the core courses for MS in Mech. Eng.?", None),
    ("MS in Elec. Eng. 的必修课有哪些？", "DS"),
    ("What are the required courses for MS in Bus. Admin.?", None),
    ("What are the core courses for MS in Pub. Health?", None),
    ("What are the core courses for MS in Bio. Sci.?", "DS"),
    ("What are the core courses for MS in Women's Studies?", None),
    ("What are the required courses for MS in Women's Health?", "DS"),
    ("MS in Children's Literature 需要修哪些核心课？", None),
    ("What are MS in Info Systems' core courses?", None),
    ("What are MS in Info Systems' core courses?", "INFO"),
    ("MS in Cybersecurity--what are the core courses?", None),
    ("What are the core courses for MS in Media, Culture, and Communication?", None),
    ("What are the core courses for MS in Human/Computer Interaction?", None),
    ("MS in Mobile and iOS Development 的核心课有哪些？", "DS"),
    ("What are the core courses for MS in Big Data Systems and Cloud Computing?", None),
    ("What are the core courses for MS in Engineering for Sustainability?", None),
])
def test_no_spurious_or_partial_name(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.unlisted_names == ()
    assert decision.notice_line is None


@pytest.mark.parametrize("query,page,name", [
    ("What are the core courses for 'MS in Cybersecurity'?", None, "MS in Cybersecurity"),
    ("请问 ‘MS in Robotics’ 需要修哪些核心课？", "DS", "MS in Robotics"),
    ("What are MS in Robotics' core courses?", None, "MS in Robotics"),
])
def test_quote_outside_name(query, page, name):
    decision = resolve_scope(query, selected_program=page)
    assert decision.unlisted_names == (name,)
    assert decision.notice_line == ("P" if page else "S")


@pytest.mark.parametrize("query,page,expected", [
    ("MSAI、MSBA 和 MSFE 的核心课有哪些？", "DS",
     "本站没有收录 MSAI、MSBA 等的培养方案。本问按你在页面上选的数据科学（DS）项目回答，不代表 MSAI、MSBA 等的要求。"),
    ("What are the core courses for MSAI, MSBA, and MSFE?", None,
     "No plan for MSAI, MSBA, and others is available here, so the answer below does not describe their requirements."),
    ("What are the core courses for ms in Cybersecurity? Is MS in Cybersecurity hard?", None,
     "No MS in Cybersecurity plan is available here, so the answer below does not describe its requirements."),
    ("What are the core courses for MSAI and Master of Business Administration in Finance?", None,
     "No plan for the programs in your question is available here, so the answer below does not describe their requirements."),
    ("Core courses for MSAI and MSBA?", None,
     "No plan for MSAI and MSBA is available here, so the answer below does not describe their requirements."),
    ("Core courses for MSAI and MSBA?", "DS",
     "No plan for MSAI and MSBA is available here. This answer follows the program selected on this page, Data Science (DS), not MSAI and MSBA."),
    ("MSAI、MSBA 和 Master of Business Administration in Finance 的核心课有哪些？", None,
     "本站没有收录问题里提到的项目的培养方案，下面的回答不代表问题里提到的项目的要求。"),
])
def test_notice_for_multiple_mentions(query, page, expected):
    from api.program_scope import RequestScope, notice_paragraph

    decision = resolve_scope(query, selected_program=page)
    assert notice_paragraph(RequestScope(decision)) == expected + "\n\n"


def test_first_spelling_and_plural_fallback():
    names = find_unlisted("MS IN Robotics? MS in Robotics? MSAI?", ())
    assert names == ("MS IN Robotics", "MSAI")
    assert echo_names((*names, "[]"), False) == "the programs in your question"
    assert echo_names((*names, "[]"), True) == "问题里提到的项目"


def test_explicit_acronyms_only():
    names = ("MSAI", "MSBA", "MSCE", "MSECE", "MSEE", "MSEM", "MSFE", "MSPM")
    assert find_unlisted("、".join(names), ()) == names
    assert find_unlisted("MSDN MSCR MSXYZ msai XMSAI MSAIX MSBA_1", ()) == ()


@pytest.mark.parametrize("head", ["ms", "m.s.", "MSC", "M.sc.", "Meng", "M.eng.", "mps", "mba", "PHD", "ph.d."])
def test_degree_abbreviations_are_case_sensitive(head):
    assert find_unlisted(f"{head} in Robotics?", ()) == ()
    assert find_unlisted(f"MS in Finance or {head}?", ()) == ()


@pytest.mark.parametrize("head", ["graduate certificate", "MASTER OF SCIENCE", "Master of arts"])
def test_written_degree_heads_ignore_case(head):
    phrase = f"{head} IN Human-Computer Interaction"
    assert find_unlisted(phrase, ()) == (phrase,)


@pytest.mark.parametrize("field", [
    "Virginia", "Maine", "North Carolina", "Florida", "British Columbia", "Nova Scotia", "DC",
    "Bay Area", "America", "China", "Europe", "English", "Mandarin", "Bouvé", "Bouve",
    "Massachusetts", "Ontario", "Prince Edward Island", "Rhode Island", "South Dakota", "West Virginia",
])
def test_place_language_or_college_is_not_a_subject(field):
    assert find_unlisted(f"MS in {field}?", ()) == ()


@pytest.mark.parametrize("tail", [
    "?", "!", ";", ":", ")", "）", "。", "，", "的", " の", "학", ".  ", "  ", " 2026", " CS 5800",
    " required", " Boston-based", " Boston.", " GRE", " GRE.", " OPT", " COE", " MS", " or PhD",
    " & MBA", " with MEng", " And MS",
])
def test_clean_subject_boundary(tail):
    assert find_unlisted("MS in Robotics" + tail, ()) == ("MS in Robotics",)


@pytest.mark.parametrize("tail", [
    ",", "/", "&Finance", "-", "--why", '"', "”", ". What next?", "é", " and", " or finance",
    " of study", " with Finance", " & IT", " for me", " Research", " New", " City", " Field",
    " College", " School", " Student", " Students", " Institute", " Research-based", "’s Studies",
    " And", " Of", " iOS", " Program", " University", " Department", " Study", " Exchange",
    " General", " Traditional", " Remote", " Credit",
])
def test_uncertain_subject_boundary(tail):
    assert find_unlisted("MS in Robotics" + tail, ()) == ()


@pytest.mark.parametrize("original,folded", [("，", ","), ("（", "("), ("…", "...")])
def test_chinese_punctuation_survives_scope_normalization(original, folded):
    # Only the notice needs the original punctuation. A later known name must keep its offsets.
    # 中文：仅认名需要保留中文标点，后面已知名称的位置不能错开。
    query = "MS in Robotics{}核心课有哪些？MS in Data Science and Robotics?"
    assert resolve_scope(query.format(original)).unlisted_names == ("MS in Robotics",)
    assert resolve_scope(query.format(folded)).unlisted_names == ()


@pytest.mark.parametrize("head", [
    "MS", "M.S.", "MSc", "M.Sc.", "MEng", "M.Eng.", "MPS", "MBA", "PhD", "Ph.D.",
    "Graduate Certificate", "Master of Science", "Master of Engineering",
    "Master of Professional Studies", "Master of Arts", "Master of Business Administration",
])
def test_formal_degree_heads(head):
    phrase = f"{head} in Robotics"
    decision = resolve_scope(f"{phrase} 的核心课")
    assert decision.notice_line == "S" and decision.unlisted_names == (phrase,)


@pytest.mark.parametrize("tail", [
    "Fall 2026", "and MBA", "and PhD", "and MPS", "and M.Eng.", "and M.Sc.", "and Ph.D.",
    "CPS", "January", "Toronto", "On-Campus", "Hybrid", "Co-op", "and Graduate Certificate",
])
def test_subject_end(tail):
    decision = resolve_scope(f"Core courses for MS in Robotics {tail}?")
    assert decision.notice_line == "S" and decision.unlisted_names == ("MS in Robotics",)


def test_country_can_be_part_of_title():
    decision = resolve_scope("Core courses for MS in Robotics Canada?")
    assert decision.unlisted_names == ()
    assert decision.notice_line is None


@pytest.mark.parametrize("ending", ["'s", "’s"])
def test_possessive_before_lookup_and_echo(ending):
    known = resolve_scope(f"MPS in AI{ending} core courses", selected_program="AAI")
    assert known.notice_line is None and not known.unlisted_names
    other = resolve_scope(f"MS in Robotics{ending} core courses")
    assert other.unlisted_names == ("MS in Robotics",)


@pytest.mark.parametrize("intro", [
    "I already have an", "I've already completed my", "I’ve already earned a",
    "I already have", "I've already completed",
    "我已经拿到", "已经获得", "已经读完",
])
def test_already_completed_degree(intro):
    decision = resolve_scope(f"{intro} MS in Physics, what are the core courses for DS?")
    assert decision.notice_line is None and not decision.unlisted_names
    assert resolve_scope(f"{intro} MSAI，MSBA 核心课").unlisted_names == ("MSBA",)


@pytest.mark.parametrize("query,page,line,name", [
    ("What does the first semester of an MS in Robotics look like?", None, "S", "MS in Robotics"),
    ("What core courses does the MS in Cybersecurity include?", "DS", "P", "MS in Cybersecurity"),
])
def test_degree_end(query, page, line, name):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line == line
    assert echo_names(decision.unlisted_names, False) == name


# A longer program name around one of ours is quoted whole, without its marker, in the student's case.
# 中文：包着本站名称的别的项目名整段回显，不带标记，保留学生原来的大小写。
@pytest.mark.parametrize("query,page,line,names", [
    ("地理信息系统专业第一学期选什么课", None, "S", ("地理信息系统",)),
    ("地理信息系统专业第一学期选什么课", "INFO", "P", ("地理信息系统",)),
    ("地理信息系统硕士的核心课有哪些", None, "S", ("地理信息系统",)),
    ("信息系统专业和地理信息系统专业的核心课有什么不同", None, "P", ("地理信息系统",)),
    ("地理信息系统专业的课能算进 DS 的学分吗", None, "P", ("地理信息系统",)),
    ("What are the core courses of the Geographic Information Systems program?", None,
     "S", ("Geographic Information Systems",)),
    ("What are the core courses of the Business Analytics program?", None, "S", ("Business Analytics",)),
    ("What are the core courses of the MS in Business Analytics program?", None, "S", ("MS in Business Analytics",)),
    ("Business Analytics 专业的核心课有哪些", "DS", "P", ("Business Analytics",)),
    ("我是Business Analytics专业的，第一学期选什么课", None, "S", ("Business Analytics",)),
    ("Business Analytics program的核心课有哪些", None, "S", ("Business Analytics",)),
    ("I'm a business analytics student. What should I take in my first semester?", None,
     "S", ("business analytics",)),
    ("What are the core courses of the Data Analytics program?", None, "S", ("Data Analytics",)),
    ("What are the core courses of the Marketing Analytics program?", None, "S", ("Marketing Analytics",)),
    ("What are the core courses of the Urban Analytics program?", None, "S", ("Urban Analytics",)),
    ("What are the core courses of the Cybersecurity Align program?", None, "S", ("Cybersecurity Align",)),
    ("What are the core courses of the MS in Cybersecurity Align program?", None,
     "S", ("MS in Cybersecurity Align",)),
    ("有个项目叫做 MS in Robotics，核心课有哪些", None, "S", ("MS in Robotics",)),
    # The name in front must not shift where Mathematics is seen, or the known degree is quoted too.
    # 中文：前面的名字打码要等长，否则后面 Mathematics 的位置错开，会把已知的学位也说成没收录。
    ("Compare the Geographic Information Systems program and the MS in Applied Mathematics program core courses.",
     None, None, ("Geographic Information Systems",)),
    ("我在读MS in Data analytics项目，第一学期应该选哪些课？", "DS", "P", ("MS in Data analytics",)),
])
def test_longer_program_name(query, page, line, names):
    decision = resolve_scope(query, selected_program=page)
    assert (decision.notice_line, decision.unlisted_names) == (line, names)


# Without a program marker it is a subject or a department. Past study and denial still drop the name.
# 中文：没有项目标记只是学科或院系；读过的、否认的照旧不出提醒。
@pytest.mark.parametrize("query,page,action,program", [
    ("地理信息系统的课有哪些", None, "search", None),
    ("Geographic Information Systems courses", None, "search", None),
    ("What does the Business Analytics department offer?", None, "search", None),
    ("Which required courses teach data analytics?", None, "search", None),
    ("哪些必修课有地理信息系统项目实践", None, "search", None),
    ("data analytics courses", None, "search", None),
    ("我本科是地理信息系统专业，DS 的核心课有哪些", None, "plan", "DS"),
    ("我不是地理信息系统专业的，DS 的核心课有哪些", None, "plan", "DS"),
    ("想做个地理信息系统项目，哪些必修课用得上", None, "search", None),
    ("想做 data analytics 项目，哪些必修课用得上", None, "search", None),
    ("我读MSIS，上学期做过一个地理信息系统项目，哪些必修课可以免？", None, "plan", "INFO"),
])
def test_longer_program_name_without_notice(query, page, action, program):
    decision = resolve_scope(query, selected_program=page)
    assert (decision.action, decision.program) == (action, program)
    assert decision.notice_line is None and not decision.unlisted_names


@pytest.mark.parametrize("query,page", [
    ("I started my MS in January, which courses should I take first semester?", None),
    ("I'm doing my master's in two years, what are the core courses for DS?", None),
    ("I'm doing my master's in Vancouver, what are the core courses?", "DS"),
    ("What are the core courses for my master's in my field of study?", "DS"),
])
def test_degree_context(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line is None
    assert not decision.unlisted_names


@pytest.mark.parametrize("query,page", [
    ("第一学期选哪些比较专业的课", "DS"),
    ("DS 有哪些比较专业的必修课", None),
    ("获得硕士学位需要修哪些课？", "DS"),
    ("完成硕士学业要修多少门核心课", "DS"),
    ("毕业拿学位一共要修几门课？", "DS"),
    ("怎么拿学位？需要修哪些课", None),
    ("取得学位要修哪些课", "DS"),
    ("第二学位需要修哪些课", "DS"),
    ("联合学位需要修哪些课", "DS"),
    ("我有学士学位，DS 第一学期选什么", "DS"),
    ("我已经有网络安全硕士学位了，DS 第一学期选什么", "DS"),
    ("学网络安全专业的话第一学期要上什么课", None),
    ("所有专业都要修的核心课有哪些", "DS"),
    ("计算机相关专业的学生第一学期选什么课", "DS"),
    ("理学硕士的学位要求是什么", "DS"),
    ("工学硕士的核心课有哪些", "DS"),
    ("学术硕士第一学期选什么课", "DS"),
    ("DS 理学硕士需要修哪些课", None),
])
def test_chinese_generic(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line is None
    assert not decision.unlisted_names


# Round three retires Chinese recognition, including the previous study-verb cases.
# 中文：第 3 轮取消中文认名，第 2 轮「读」「念」的四句也不再出说明。
@pytest.mark.parametrize("query,page", [
    ("我想读网络安全硕士，第一学期选什么", None),
    ("读金融硕士要修哪些课", "DS"),
    ("念网络安全专业需要修哪些课", None),
    ("我打算读机器人专业，核心课有哪些", None),
])
def test_chinese_study_verb_boundary(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line is None and not decision.unlisted_names


@pytest.mark.parametrize("phrase", ["读完硕士", "读两年硕士", "解读专业"])
def test_chinese_study_verb_without_subject(phrase):
    decision = resolve_scope(f"{phrase}，核心课有哪些？", selected_program="DS")
    assert not decision.unlisted_names
    assert decision.notice_line is None


@pytest.mark.parametrize("query,page", [
    ("MPS in AI 的核心课有哪些", "AAI"),
    ("What are the core courses for the Master of Professional Studies in Artificial Intelligence?", None),
    ("MS in Information System 的必修课", "INFO"),
    ("MS in Data Sciences core courses", "DS"),
    ("Master's in Comp Sci required courses", "CS"),
    ("What are the core courses in the Data Sci program?", "DS"),
])
def test_known_alias(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line is None
    assert not decision.unlisted_names


@pytest.mark.parametrize("query,page", [
    ("Is the MS Thesis required for DS?", None),
    ("Is the MS Capstone Project required for MSCS?", None),
    ("Is MS Visual Studio required for CS 5500?", None),
])
def test_bare_ms(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line is None
    assert not decision.unlisted_names


@pytest.mark.parametrize("query,page", [
    ("Minimum degree requirements for MSDS?", None),
    ("Overall degree requirements for MSCS?", None),
    ("Is CS 5800 required in the Standard program?", "CS"),
    ("Their program requires which core courses?", "DS"),
    ("Is CS 5800 required for the Vancouver program?", "CS"),
    ("Which courses are required for the Toronto program?", "DS"),
    ("Is CS 5010 part of the Silicon Valley program?", "CS"),
])
def test_suffix_context(query, page):
    decision = resolve_scope(query, selected_program=page)
    assert decision.notice_line is None
    assert not decision.unlisted_names


@pytest.mark.parametrize("intro", ["I have an", "I hold an", "I earned my", "I've completed a",
                                    "I’ve finished my", "I got an"])
def test_completed_degree(intro):
    query = f"{intro} MS in Physics, what are the core courses for DS?"
    assert resolve_scope(query).notice_line is None
    assert resolve_scope("Do I have to take core courses for an MS in Physics?").unlisted_names == (
        "MS in Physics",
    )


def test_whole_name_or_fallback():
    assert clean_name("Master of Science in Computational Linguistics") == ""
    assert clean_name("MS in Robotics and Automation and Engineering") == ""
    assert clean_name("A" * 40) == "A" * 40
    assert clean_name("A" * 40 + " B") == ""
    assert clean_name("A" * 41) == ""
    assert echo_names(("A" * 41,), False) == "the program in your question"
    assert echo_names(("MS in " + "A" * 45,), False) == "the program in your question"


@pytest.mark.parametrize("page", [None, "DS"])
def test_chinese_spacing(page):
    from api.program_scope import RequestScope, notice_paragraph

    def paragraph(name):
        d = resolve_scope(name + "的核心课", selected_program=page)
        return notice_paragraph(RequestScope(d))

    assert not paragraph("网络安全硕士")
    assert "本站没有收录 MSAI 的培养方案" in paragraph("MSAI")
    assert "收录 MSAI 的培养方案" in paragraph("网络安全硕士和MSAI")
    assert "收录 MSAI 的培养方案" in paragraph("MSAI和网络安全硕士")
    assert "收录 MSAI、MSBA 等的培养方案" in paragraph("MSAI、MSBA、MSECE")
    long_name = paragraph("Master of Science in Computer Engineering")
    assert "收录问题里提到的项目的培养方案" in long_name
    assert "不代表问题里提到的项目的要求" in long_name


def test_plural_search_notice():
    from api.program_scope import RequestScope, notice_paragraph

    decision = resolve_scope("Core courses for MSAI and MSBA?")
    assert "does not describe their requirements." in notice_paragraph(RequestScope(decision))


def test_long_name_fallback_sentence():
    from api.program_scope import RequestScope, notice_paragraph

    for page in (None, "CS"):
        d = resolve_scope("Core courses for MS in " + "A" + "a" * 44, selected_program=page)
        assert notice_paragraph(RequestScope(d)).startswith(
            "No plan for the program in your question is available here"
        )
        d = resolve_scope("Core courses for Master of Science in Computer Engineering?", selected_program=page)
        paragraph = notice_paragraph(RequestScope(d))
        assert paragraph.startswith("No plan for the program in your question is available here")
        assert "Master of Science in Computer" not in paragraph


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["case_id"])
def test_notice_table(case):
    decision = resolve_scope(case["query"], selected_program=case["selected_program"])
    expected = case["expected"]
    # Misses stay in the report. Check every emitted notice against the original label.
    # 中文：漏报留在评测报告中。凡是出说明的题，都要按原标注核对档位和回显。
    if decision.notice_line:
        assert decision.notice_line == expected["line"]
        assert decision.lang == case["lang"]
        assert list(decision.unlisted_names) == expected["names"]


# Round three keeps only explicit English degrees. Preserve the old probes as exclusions.
# 中文：第 3 轮只认英文明确写法，下列旧正例改为断言不出说明。
@pytest.mark.parametrize("query", [
    "m.s. IN the Robotics and core courses", "MS in cybersecurity 的核心课", "MS in cybersecurity courses",
    "a Robotics degree", "an Aerospace Engineering program", "the Applied Urban Planning program",
    "the Robotics and Automation program", "The Robotics Major", "the Cybersecurity program",
    "金融硕士", "会计专业", "心理学硕士", "我想了解东北大学网络安全硕士", "请问关于金融科技专业的课",
    "是不是网络安全硕士", "读网络安全硕士", "Master of Finance is what I meant",
    "Master in Robotics", "Master's in Robotics", "Masters in Computing", "master’s in cybersecurity",
    "MS of Robotics", "MS degree in Robotics", "Master of Science of Robotics", "MS in robotics",
])
def test_retired_forms(query):
    decision = resolve_scope(f"{query} 核心课", selected_program="DS")
    assert decision.notice_line is None and not decision.unlisted_names


@pytest.mark.parametrize("query", [
    "m.s. IN Robotics and core courses",
    "MS in Law and Policy of Urban Design Studies",
    "MS in Robotics of",
    "MS in AI and MSDS core courses",
])
def test_rejected_degree_boundaries(query):
    decision = resolve_scope(query)
    assert decision.unlisted_names == ()
    assert decision.notice_line is None


@pytest.mark.parametrize("query,name", [
    ("MS in Energy and Environment", "MS in Energy and Environment"),
    ("MS in Law & Policy", "MS in Law & Policy"),
    ("MS in History of Art", "MS in History of Art"),
    ("Master of Engineering in Energy Systems at NEU", "Master of Engineering in Energy Systems"),
    ("MS in AI program", "MS in AI"),
    ("MS in AI required courses for MSDS", "MS in AI"),
    ("MS in Business Administration", "MS in Business Administration"),
    ("MS in Cybersecurity 的核心课", "MS in Cybersecurity"),
    ("我不确定 MSAI 还是 MSDS", "MSAI"),
    ("能不能读 MSAI", "MSAI"),
    ("不知道 MSAI 是否合适", "MSAI"),
    ("以前读的是经济学，MSAI 核心课", "MSAI"),
    ("ＭＳ　　ｉｎ　ＡＩ", "MS in AI"),
])
def test_boundaries(query, name):
    assert resolve_scope(query).unlisted_names == (name,)


@pytest.mark.parametrize("query", [
    "master’s in my field of study for credit", "MS in our field", "MS Cybersecurity First Semester",
    "MS in two years", "MS in Winter", "MS in 2027", "MS in San Jose", "MS in robotics looks hard",
    "MS in cyber security", "the San Jose program", "the Summer program", "the Standard major",
    "the Applied Urban Planning Design program", "the Applied AI program", "MS in Info Sys",
    "MS in Information Sys", "MS in Comp Sciences", "MPS in Artificial Intelligence",
    "各个专业", "研究生专业", "计算机类专业", "数据方向硕士", "普通专业",
    "数据科学硕士", "只找信息专业", "这门课计入信息专业", "电气与计算机工程硕士", "MSCS",
    "某些信息专业的必修课", "对于信息专业的必修课", "问下计科硕士", "你们数科硕士", "读了信管硕士",
    "Core courses for Master of Science", "Master of Business Administration",
    "MPS Applied AI", "MS in Computer Science and Data Science", "MS in Applied AI",
    "Master of Professional Studies in Applied Artificial Intelligence", "MS in Data Science",
    "AI 专业", "机器学习硕士", "人工智能硕士", "计算机专业", "Artificial Intelligence program",
    "数科硕士", "计科专业", "信管学位", "信息管理硕士", "信息管理与信息系统专业",
    "网络安全专业课", "网络安全项目", "网络安全", "Cybersecurity", "msai", "MS cybersecurity",
    "MSAI 5000", "MSBA-6000", "CS 5800", "DS5220", "Fall 2026", "CS5800 program",
    "The program", "This program", "My program", "Which program", "Co-op program",
    "Exchange program", "Accelerated program", "Online program", "Graduate program",
    "Master's program", "PlusOne program", "Bridge program", "Align program",
    "MS Word", "MS Excel program", "MS SQL", "本专业", "这个专业", "该学位", "跨专业",
    "相关专业", "其他专业", "热门专业", "双学位", "辅修专业", "两年制硕士", "全日制硕士",
    "授课型硕士", "东北大学硕士", "工程学院学位", "我本科是软件工程专业", "以前读 MSAI",
    "之前是机器人专业", "My background is in the Robotics program", "bachelor in the Robotics major",
    "undergrad in the Robotics program", "我不读 MSAI 了", "没选网络安全硕士", "非 MSAI",
    "别看 MSAI", "除了 MSAI", "排除 MSAI", "not applying to the MS in AI", "no MSBA",
    "without MSAI", "except the Robotics major", "other than MSAI",
])
def test_exclusions(query):
    assert resolve_scope(query).unlisted_names == ()


def test_current_program_words_and_ai_exception():
    assert resolve_scope("MS in Data 核心课", selected_program="DS").notice_line is None
    assert resolve_scope("MS in Data 核心课", selected_program="CS").notice_line == "P"
    assert resolve_scope("MS in Data 核心课").notice_line == "S"
    for name in ("MSAI", "MS in AI", "MS in Artificial Intelligence"):
        assert resolve_scope(f"{name} 核心课", selected_program="AAI").notice_line == "P"


def test_echo_is_limited_and_in_source_order():
    assert resolve_scope("MSAI and Cybersecurity program").unlisted_names == ("MSAI",)
    assert resolve_scope("MS in AI and MS Robotics").unlisted_names == ("MS in AI",)
    names = resolve_scope("机器人专业、MSBA、MSBA、MS in AI、MSECE 的核心课").unlisted_names
    assert names == ("MSBA", "MS in AI", "MSECE")
    assert echo_names(names, True) == "MSBA、MS in AI 等"
    assert echo_names(names, False) == "MSBA, MS in AI, and others"
    assert echo_names(names[:2], False) == "MSBA and MS in AI"
    assert clean_name("[M.S.](<AI>) & 'C++' 2-3 ’\n*#_") == "M.S.AI & 'C++' 2-3 ’"
    assert echo_names(("123+?",), True) == "问题里提到的项目"
    assert echo_names(("[]",), False) == "the program in your question"


def test_known_names_without_occupied_spans():
    for text in ("MS in Electrical and Computer Engineering", "MS in Data Science and Computer Science",
                 "MPS in Applied AI’s core courses", "MPS in AI's core courses", "MS in Comp Sci"):
        assert find_unlisted(text, ()) == ()


def test_ampersand_joins_known_subjects():
    # Both subjects remain known when joined by an ampersand.
    # 中文：用 & 连接的两个已收录学科仍按已知名称处理。
    assert find_unlisted("Is the MS in Data Science & Computer Science good?", ()) == ()


def test_hyphenated_location_ends_subject():
    # The city before the hyphen ends the degree name.
    # 中文：连字符前的城市名就能截住学位名称。
    assert find_unlisted("Is the MS in Robotics Boston-based?", ()) == ("MS in Robotics",)


def test_vancouver_ends_subject():
    # Vancouver names the campus and stays out of the quoted degree.
    # 中文：Vancouver 指校区，回显的学位名称不含它。
    assert find_unlisted("Is the MS in Robotics Vancouver campus open?", ()) == ("MS in Robotics",)


def test_part_of_triggers_search_notice():
    # "Part of" signals a plan question even when N4 returns a plain search.
    # 中文：N4 走普通搜索时，part of 仍表明学生在问方案。
    decision = resolve_scope("Is CS 5800 part of the MS in Robotics?")
    assert decision.action == "search"
    assert decision.unlisted_names == ("MS in Robotics",)
    assert decision.notice_line == "S"


def test_known_span_blocks_overlapping_degree():
    # N4 claims Data Science before the longer degree phrase can trigger a notice.
    # 中文：N4 先占用 Data Science，包含它的更长学位短语不触发说明。
    general = resolve_scope("Is the MS in Data Science and Robotics good?")
    assert general.unlisted_names == ()
    core = resolve_scope("Core courses for the MS in Data Science and Robotics?")
    assert core.action == "plan"
    assert core.program == "DS"
    assert core.unlisted_names == ()
    assert core.notice_line is None


@pytest.mark.parametrize("page", [None, "DS", "CS"])
@pytest.mark.parametrize("query", ["MSAI 的核心课", "MSAI core courses"])
def test_page_and_search(page, query):
    from api.program_scope import RequestScope, notice_paragraph

    decision = resolve_scope(query, selected_program=page)
    scope = RequestScope(decision)
    assert decision.program == page and decision.program_from_page == bool(page)
    assert decision.notice_line == ("P" if page else "S")
    assert scope.notices == ["program_not_recorded"]
    paragraph = notice_paragraph(scope)
    assert paragraph.endswith("\n\n") and "MSAI" in paragraph
    assert paragraph.startswith("本站没有" if decision.lang == "zh" else "No MSAI")
    assert ("页面上选的" in paragraph or "selected on this page" in paragraph) == bool(page)
    plain = resolve_scope("MSAI vs MSCS", selected_program=page)
    assert plain.notice_line is None and not notice_paragraph(RequestScope(plain))


def test_question_and_choice_have_no_page_claim():
    from api.program_scope import RequestScope, notice_paragraph

    query = "Core courses for MSDS and MSAI"
    direct = resolve_scope(query)
    conflict = resolve_scope(query, selected_program="CS")
    replay = resolve_scope(query, selected_program="CS", choices=["program:DS"])
    assert conflict.notice_line is None and not RequestScope(conflict).notices
    assert conflict.candidates == ("program:CS", "program:DS")
    for decision in (direct, replay):
        assert decision.notice_line == "P" and not decision.program_from_page
        assert notice_paragraph(RequestScope(decision)) == (
            "No MSAI plan is available here. This answer follows Data Science (DS), not MSAI.\n\n"
        )
    filtered = resolve_scope("只看 CS 开的课，MSAI 的必修课有哪些？")
    assert filtered.action == "filter" and filtered.include == ("CS",) and filtered.notice_line == "S"
    reference = resolve_scope("MSAI 和 EECE 必修课，给点参考")
    assert reference.action == "filter" and reference.missing_plan_for == "EECE"
    assert reference.notice_line is None and RequestScope(reference).notices == ["no_plan_reference"]
    assert resolve_scope("MSAI 필수 과목 core courses").lang == "en"


def test_existing_tables_and_release_gate():
    assert not regression()["false_positives"]
    assert Counter(c["lang"] for c in CASES) == {"zh": 30, "en": 30}
    assert sum(bool(c["expected"]["line"]) for c in CASES) == 36
    assert score(CASES)["passed"] and main([]) == 0
    miss = {**CASES[0], "query": "Other"}
    extra = {**CASES[0], "expected": {"line": None}}
    result = score([miss])
    assert result["passed"] and result["missed"] == [miss["case_id"]] and result["miss_count"] == 1
    assert not score([extra])["passed"]
    assert not score([{**CASES[0], "query": "MSBA 核心课"}])["passed"]
    assert not score([{**CASES[0], "selected_program": None}])["passed"]
    assert score([miss], blind=True)["passed"]
    assert not score([extra], blind=True)["passed"]
    assert score([extra], blind=True, redundant=extra["case_id"])["passed"]
    assert not score([extra, extra], blind=True, redundant=extra["case_id"])["passed"]
    assert not score([{**CASES[0], "query": "MSBA 核心课"}], blind=True)["passed"]


def test_external_table(tmp_path):
    # Reuse development rows for the parser only. 中文：借开发题检查读表入口，不算盲测成绩。
    path = tmp_path / "table.json"
    path.write_text(json.dumps({"cases": CASES[:40]}), encoding="utf-8")
    assert main(["--blind", str(path)]) == 0
    path.write_text(json.dumps({"cases": [CASES[0]] * 40}), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_table(path, blind=True)
