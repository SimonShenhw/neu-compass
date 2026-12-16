"""Paging of the two private exports (N5): a cursor and a snapshot bound, no repeat and no gap.

Only synthetic temporary databases. Paging only adds parameters: limit (1-1000), has_more, the
selected counts and the row format stay as they are (tests/test_query_log_export.py and
tests/test_feedback_candidate_export.py keep checking those).
"""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from db.answer_feedback_repository import AnswerFeedbackRepository
from db.query_log_repository import QueryLogRepository
from schemas.answer_feedback import AnswerFeedbackRequest

ROOT = Path(__file__).resolve().parent.parent
QUERY = 'synthetic paging query'
ANSWER = 'synthetic paging answer'
CONTEXT = {
    'k': 5, 'term': None, 'credits': None, 'delivery_mode': None,
    'professor': 'synthetic-professor', 'program_id': None,
    'context_course_ids': [], 'history_turn_count': 0,
}
FIXED_QUERY_LOG_ERROR = 'Query log export failed (input/storage); no output published.\n'
FIXED_FEEDBACK_ERROR = 'Feedback export failed (input/storage); no output published.\n'


def save_db(conn, tmp_path, name='paging.sqlite3'):
    path = tmp_path / name
    target = sqlite3.connect(path)
    try:
        conn.backup(target)
    finally:
        target.close()
    return path


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def run_cli(script, *args, cwd):
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
    return subprocess.run([sys.executable, str(ROOT / script), *args], cwd=cwd, env=env,
                          capture_output=True, text=True)


def write_to(db, *statements):
    """Another connection commits between two pages of a walk."""
    conn = sqlite3.connect(db)
    try:
        for sql, parameters in statements:
            conn.execute(sql, parameters)
        conn.commit()
    finally:
        conn.close()


def seed_query(conn, *, marker=None, created='2026-10-01 10:00:00'):
    log_id = QueryLogRepository(conn).add(
        route='search', query=QUERY, matched_via='hybrid', k=5, latency_ms=1.0,
        result_course_ids=['c-cs-5800'], rejection_reason=None, user_id=marker)
    conn.execute('UPDATE query_log SET created_at=? WHERE log_id=?', (created, log_id))
    conn.commit()
    return log_id


def seed_vote(conn, updated, *, marker=None, rating='down'):
    log_id = QueryLogRepository(conn).add(
        route='chat', query=QUERY, matched_via='hybrid', k=5, latency_ms=1.0,
        result_course_ids=['c-cs-5800'], user_id=marker)
    repository = AnswerFeedbackRepository(conn)
    receipt = repository.store_completed(query_log_id=log_id, answer_text=ANSWER, prompt_version='4.0',
                                         request_context=CONTEXT)
    repository.vote(AnswerFeedbackRequest(**receipt.model_dump(), rating=rating))
    conn.execute("UPDATE query_log SET created_at='2026-10-01 10:00:00' WHERE log_id=?", (log_id,))
    conn.execute("UPDATE chat_answers SET created_at='2026-10-01 10:00:01' WHERE answer_id=?", (receipt.answer_id,))
    conn.execute("UPDATE answer_feedback SET created_at='2026-10-01 10:00:02', updated_at=? WHERE answer_id=?",
                 (updated, receipt.answer_id))
    conn.commit()
    return receipt.answer_id


def query_log_walk(db, tmp_path, *, limit, name='page', **options):
    """Pages as the documentation says: the first report's max_log_id is the bound of every later
    page, the previous report's next_after_log_id the cursor. Returns (pages, reports)."""
    from scripts.export_query_log import export_query_log
    pages, reports, bound, cursor = [], [], None, None
    for number in range(50):
        out = tmp_path / f'{name}-{number}.jsonl'
        report = export_query_log(db, out=out, limit=limit, after_log_id=cursor, max_log_id=bound, **options)
        pages.append(read_rows(out))
        reports.append(report)
        if not report['has_more']:
            return pages, reports
        bound, cursor = reports[0]['max_log_id'], report['next_after_log_id']
    raise AssertionError('the walk did not end')


def feedback_walk(db, tmp_path, *, limit, bound, name='page', **options):
    """Pages with one updated_before, each cursor taken from the previous file's last line; a
    cursor in options starts the walk there."""
    from scripts.export_answer_feedback import export_feedback
    pages, reports = [], []
    cursor = {key: options.pop(key) for key in ('after_updated_at', 'after_answer_id') if key in options}
    for number in range(50):
        out = tmp_path / f'{name}-{number}.jsonl'
        report = export_feedback(db, out=out, limit=limit, updated_before=bound, **cursor, **options)
        pages.append(read_rows(out))
        reports.append(report)
        if not report['has_more']:
            return pages, reports
        last = pages[-1][-1]
        cursor = {'after_updated_at': last['feedback_updated_at'], 'after_answer_id': last['answer_id']}
    raise AssertionError('the walk did not end')


# --- query log ---------------------------------------------------------------------------------


@pytest.mark.parametrize('count,limit,sizes', [(6, 3, [3, 3]), (7, 3, [3, 3, 1]), (2, 5, [2]), (5, 1, [1] * 5)])
def test_query_log_walk_is_the_full_export_cut_into_pages(empty_db, tmp_path, count, limit, sizes):
    from scripts.export_query_log import export_query_log
    selected = []
    for number in range(count):
        if number % 2 == 0:
            seed_query(empty_db, marker='eval:paging-run')  # between selected rows, outside the selection
        selected.append(seed_query(empty_db))
    db = save_db(empty_db, tmp_path)
    export_query_log(db, out=tmp_path / 'full.jsonl', limit=1000)
    full = read_rows(tmp_path / 'full.jsonl')
    pages, reports = query_log_walk(db, tmp_path, limit=limit)
    assert [len(page) for page in pages] == sizes
    assert [row for page in pages for row in page] == full and [row['log_id'] for row in full] == selected
    assert [report['has_more'] for report in reports] == [True] * (len(sizes) - 1) + [False]
    assert sum(report['exported_row_count'] for report in reports) == count
    for report, page in zip(reports, pages):
        assert report['selected_row_count'] == count and report['traffic_counts'] == {'unmarked': count}
        assert report['max_log_id'] == selected[-1] and report['exported_row_count'] == len(page)
        assert report['next_after_log_id'] == (page[-1]['log_id'] if report['has_more'] else None)
    assert [report['after_log_id'] for report in reports] == [None] + [page[-1]['log_id'] for page in pages[:-1]]


def test_query_log_walk_over_eval_rows_with_private_text(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    for number in range(5):
        seed_query(empty_db, marker='eval:paging-run' if number != 2 else None)
    db = save_db(empty_db, tmp_path)
    flags = dict(origin='eval', include_private_text=True, ack_private_data=True)
    export_query_log(db, out=tmp_path / 'full.jsonl', limit=1000, **flags)
    pages, reports = query_log_walk(db, tmp_path, limit=2, **flags)
    assert [row for page in pages for row in page] == read_rows(tmp_path / 'full.jsonl')
    assert all(row['private_text']['query'] == QUERY for page in pages for row in page)
    assert {report['privacy_mode'] for report in reports} == {'private_text'}
    assert [report['selected_row_count'] for report in reports] == [4, 4]


def test_query_log_bound_keeps_rows_logged_during_the_walk_out(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    first = [seed_query(empty_db) for _ in range(4)]
    db = save_db(empty_db, tmp_path)
    page1 = export_query_log(db, out=tmp_path / 'p1.jsonl', limit=3)
    insert = ('INSERT INTO query_log(created_at, route, query, matched_via, k, latency_ms, result_course_ids) '
              "VALUES ('2026-10-01 10:00:00', 'search', ?, 'hybrid', 5, 1.0, ?)", (QUERY, '["c-cs-5800"]'))
    write_to(db, insert, insert, insert)
    page2 = export_query_log(db, out=tmp_path / 'p2.jsonl', limit=3,
                             after_log_id=page1['next_after_log_id'], max_log_id=page1['max_log_id'])
    assert [row['log_id'] for row in read_rows(tmp_path / 'p2.jsonl')] == first[3:]
    assert page2['has_more'] is False and page2['next_after_log_id'] is None
    assert page2['selected_row_count'] == page1['selected_row_count'] == 4
    # Continuing later from the last row of the walk, with no bound, takes exactly the new rows.
    later = export_query_log(db, out=tmp_path / 'later.jsonl', limit=10, after_log_id=first[-1])
    assert [row['log_id'] for row in read_rows(tmp_path / 'later.jsonl')] == [first[-1] + n for n in (1, 2, 3)]
    assert later['has_more'] is False and later['selected_row_count'] == 7 and later['max_log_id'] == first[-1] + 3


def test_query_log_report_without_paging_options(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    ids = [seed_query(empty_db) for _ in range(3)]
    seed_query(empty_db, marker='eval:paging-run')  # the largest log_id, outside the selection
    db = save_db(empty_db, tmp_path)
    counts = export_query_log(db)
    assert counts['after_log_id'] is None and counts['max_log_id'] == ids[-1]
    assert counts['next_after_log_id'] is None and counts['has_more'] is False
    page = export_query_log(db, out=tmp_path / 'page.jsonl', limit=2)
    assert page['has_more'] is True and page['next_after_log_id'] == ids[1] and page['max_log_id'] == ids[-1]
    whole = export_query_log(db, out=tmp_path / 'whole.jsonl', limit=3)
    assert whole['has_more'] is False and whole['next_after_log_id'] is None
    empty = export_query_log(db, since='2026-11-01')
    assert empty['selected_row_count'] == 0 and empty['max_log_id'] is None


def test_query_log_cursor_at_or_past_the_end_writes_an_empty_page(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    ids = [seed_query(empty_db) for _ in range(3)]
    db = save_db(empty_db, tmp_path)
    for name, cursor in [('at-end', ids[-1]), ('past-end', ids[-1] + 100)]:
        out = tmp_path / f'{name}.jsonl'
        report = export_query_log(db, out=out, after_log_id=cursor)
        assert report['written'] is True and out.read_bytes() == b''
        assert report['exported_row_count'] == 0 and report['has_more'] is False
        assert report['next_after_log_id'] is None and report['selected_row_count'] == 3
    zero = export_query_log(db, out=tmp_path / 'zero.jsonl', after_log_id=0)
    assert [row['log_id'] for row in read_rows(tmp_path / 'zero.jsonl')] == ids and zero['after_log_id'] == 0


def test_query_log_bound_also_bounds_counts_only(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    ids = [seed_query(empty_db) for _ in range(4)]
    db = save_db(empty_db, tmp_path)
    report = export_query_log(db, max_log_id=ids[1], after_log_id=ids[0])
    assert report['selected_row_count'] == 2 and report['traffic_counts'] == {'unmarked': 2}
    assert report['written'] is False and report['has_more'] is False and report['next_after_log_id'] is None
    assert report['max_log_id'] == ids[1] and report['after_log_id'] == ids[0]
    assert set(tmp_path.iterdir()) == {db}


def test_query_log_bad_row_before_the_cursor_still_fails_the_page(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    ids = [seed_query(empty_db) for _ in range(3)]
    empty_db.execute('PRAGMA ignore_check_constraints=ON')
    empty_db.execute("UPDATE query_log SET route='other' WHERE log_id=?", (ids[0],))
    empty_db.commit()
    db = save_db(empty_db, tmp_path)
    out = tmp_path / 'page.jsonl'
    with pytest.raises(ValueError):
        export_query_log(db, out=out, after_log_id=ids[0])
    assert not out.exists()


@pytest.mark.parametrize('options', [
    {'after_log_id': -1}, {'after_log_id': True}, {'after_log_id': '1'}, {'after_log_id': 1.0},
    {'after_log_id': 2**63}, {'max_log_id': 0}, {'max_log_id': -3}, {'max_log_id': False},
    {'max_log_id': '1'}, {'max_log_id': 2**63},
])
def test_query_log_paging_options_are_checked_before_any_output(empty_db, tmp_path, options):
    from scripts.export_query_log import export_query_log
    seed_query(empty_db)
    db = save_db(empty_db, tmp_path)
    with pytest.raises(ValueError):
        export_query_log(db, out=tmp_path / 'review.jsonl', **options)
    assert set(tmp_path.iterdir()) == {db}


def test_query_log_largest_sqlite_integer_is_accepted(empty_db, tmp_path):
    from scripts.export_query_log import export_query_log
    seed_query(empty_db)
    db = save_db(empty_db, tmp_path)
    report = export_query_log(db, out=tmp_path / 'page.jsonl', after_log_id=2**63 - 1, max_log_id=2**63 - 1)
    assert report['exported_row_count'] == 0 and report['selected_row_count'] == 1


def test_query_log_statements_change_only_with_the_options(empty_db, tmp_path, monkeypatch):
    seed_query(empty_db)
    db = save_db(empty_db, tmp_path)
    import scripts.export_query_log as module
    real_connect = sqlite3.connect
    statements = []
    def traced_connect(database_uri, **kwargs):
        conn = real_connect(database_uri, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(sqlite3, 'connect', traced_connect)
    module.export_query_log(db, out=tmp_path / 'review.jsonl', origin='all', after_log_id=0, max_log_id=9)
    reads = [s for s in statements if 'FROM query_log' in s]
    assert reads == [
        'SELECT log_id, created_at, route, matched_via, user_id FROM query_log WHERE log_id<=9 ORDER BY log_id',
        'SELECT log_id, created_at, route, query, matched_via, k, latency_ms, result_course_ids, rejection_reason, '
        'user_id FROM query_log WHERE log_id<=9 AND log_id>0 ORDER BY log_id LIMIT 200',
    ]
    assert all(s.lstrip().removeprefix('-- ').split()[0].upper() in {'SELECT', 'PRAGMA', 'BEGIN'} for s in statements)


def test_query_log_cli_pages_and_fails_with_the_fixed_line(empty_db, tmp_path):
    ids = [seed_query(empty_db) for _ in range(3)]
    db = save_db(empty_db, tmp_path)
    out = tmp_path / 'page.jsonl'
    result = run_cli('scripts/export_query_log.py', '--db-path', str(db), '--out', str(out), '--limit', '1',
                     '--after-log-id', str(ids[0]), '--max-log-id', str(ids[2]), cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert [row['log_id'] for row in read_rows(out)] == [ids[1]]
    assert report['has_more'] is True and report['next_after_log_id'] == ids[1] and report['max_log_id'] == ids[2]
    assert QUERY not in result.stdout and str(out) not in result.stdout
    for value in ['-5', str(2**63), str(10**30)]:
        failed = run_cli('scripts/export_query_log.py', '--db-path', str(db), '--out', str(tmp_path / 'bad.jsonl'),
                         '--after-log-id', value, cwd=tmp_path)
        assert failed.returncode == 1 and failed.stdout == '' and failed.stderr == FIXED_QUERY_LOG_ERROR
        assert not (tmp_path / 'bad.jsonl').exists()
    argument = run_cli('scripts/export_query_log.py', '--db-path', str(db), '--max-log-id', 'private-number-canary',
                       cwd=tmp_path)
    assert argument.returncode == 2 and 'private-number-canary' not in argument.stdout + argument.stderr


# --- answer feedback ---------------------------------------------------------------------------


TIES = ['2026-10-02 09:00:00', '2026-10-02 10:00:00', '2026-10-02 10:00:00', '2026-10-02 11:00:00',
        '2026-10-02 10:00:00', '2026-10-02 09:00:00', '2026-10-02 10:00:00']


@pytest.mark.parametrize('limit,sizes', [(2, [2, 2, 2, 1]), (3, [3, 3, 1]), (7, [7]), (1, [1] * 7)])
def test_feedback_walk_is_the_full_export_cut_into_pages(empty_db, tmp_path, limit, sizes):
    from scripts.export_answer_feedback import export_feedback
    expected = sorted((updated, seed_vote(empty_db, updated)) for updated in TIES)
    seed_vote(empty_db, '2026-10-02 10:00:00', marker='eval:paging-run')  # outside the default origin
    db = save_db(empty_db, tmp_path)
    export_feedback(db, out=tmp_path / 'full.jsonl', limit=1000)
    full = read_rows(tmp_path / 'full.jsonl')
    assert [row['answer_id'] for row in full] == [answer for _, answer in expected]
    pages, reports = feedback_walk(db, tmp_path, limit=limit, bound='2026-10-03T00:00:00Z')
    assert [len(page) for page in pages] == sizes
    assert [row for page in pages for row in page] == full
    assert [report['has_more'] for report in reports] == [True] * (len(sizes) - 1) + [False]
    for report, page in zip(reports, pages):
        assert report['candidate_count'] == len(page) and report['traffic_counts'] == {'unmarked': len(page)}
        assert report['updated_before'] == '2026-10-03T00:00:00Z'
        assert not any(row['answer_id'] in json.dumps(report) for row in full)


def test_feedback_bound_leaves_changed_votes_to_the_next_walk(empty_db, tmp_path):
    from scripts.export_answer_feedback import export_feedback
    answers = [seed_vote(empty_db, f'2026-10-02 1{n}:00:00') for n in range(5)]
    late = seed_vote(empty_db, '2026-10-05 00:00:00')  # at the bound: not in this walk
    db = save_db(empty_db, tmp_path)
    bound = '2026-10-05T00:00:00Z'
    first = tmp_path / 'p1.jsonl'
    assert export_feedback(db, out=first, limit=2, updated_before=bound)['has_more'] is True
    last = read_rows(first)[-1]
    assert [row['answer_id'] for row in read_rows(first)] == answers[:2]
    write_to(db,
             ("UPDATE answer_feedback SET rating='up', updated_at='2026-10-05 09:00:00' WHERE answer_id=?",
              (answers[1],)),
             ("UPDATE answer_feedback SET rating='up', updated_at='2026-10-05 08:00:00' WHERE answer_id=?",
              (answers[3],)))
    pages, _ = feedback_walk(db, tmp_path, limit=2, bound=bound, name='rest',
                             after_updated_at=last['feedback_updated_at'], after_answer_id=last['answer_id'])
    assert [row['answer_id'] for page in pages for row in page] == [answers[2], answers[4]]
    final = pages[-1][-1]
    nxt, _ = feedback_walk(db, tmp_path, limit=10, bound='2026-10-06T00:00:00Z', name='next',
                           after_updated_at=final['feedback_updated_at'], after_answer_id=final['answer_id'])
    assert [(row['answer_id'], row['rating']) for page in nxt for row in page] == [
        (late, 'down'), (answers[3], 'up'), (answers[1], 'up')]


def test_feedback_cursor_without_bound_repeats_a_vote_changed_mid_walk(empty_db, tmp_path):
    # The documented reason to hold a bound: the changed vote comes back with its new time.
    from scripts.export_answer_feedback import export_feedback
    answers = [seed_vote(empty_db, f'2026-10-02 1{n}:00:00') for n in range(3)]
    db = save_db(empty_db, tmp_path)
    export_feedback(db, out=tmp_path / 'p1.jsonl', limit=2)
    last = read_rows(tmp_path / 'p1.jsonl')[-1]
    write_to(db, ("UPDATE answer_feedback SET rating='up', updated_at='2026-10-03 00:00:00' WHERE answer_id=?",
                  (answers[0],)))
    export_feedback(db, out=tmp_path / 'p2.jsonl', limit=2,
                    after_updated_at=last['feedback_updated_at'], after_answer_id=last['answer_id'])
    assert [row['answer_id'] for row in read_rows(tmp_path / 'p2.jsonl')] == [answers[2], answers[0]]


def test_feedback_rows_deleted_between_pages_leave_no_gap(empty_db, tmp_path):
    from scripts.export_answer_feedback import export_feedback
    answers = [seed_vote(empty_db, f'2026-10-02 1{n}:00:00') for n in range(5)]
    db = save_db(empty_db, tmp_path)
    bound = '2026-10-03T00:00:00Z'
    export_feedback(db, out=tmp_path / 'p1.jsonl', limit=2, updated_before=bound)
    last = read_rows(tmp_path / 'p1.jsonl')[-1]
    gone = [answers[1], answers[2]]  # the cursor row itself and the next one, as the retention job deletes
    write_to(db, *[('DELETE FROM answer_feedback WHERE answer_id=?', (a,)) for a in gone],
             *[('DELETE FROM chat_answers WHERE answer_id=?', (a,)) for a in gone])
    report = export_feedback(db, out=tmp_path / 'p2.jsonl', limit=2, updated_before=bound,
                             after_updated_at=last['feedback_updated_at'], after_answer_id=last['answer_id'])
    assert [row['answer_id'] for row in read_rows(tmp_path / 'p2.jsonl')] == answers[3:]
    assert report['has_more'] is False


def test_feedback_cursor_and_bound_combine_with_the_window_and_counts_only(empty_db, tmp_path):
    from scripts.export_answer_feedback import export_feedback
    answers = [seed_vote(empty_db, updated) for updated in
               ['2026-10-01 23:00:00', '2026-10-02 08:00:00', '2026-10-02 09:00:00', '2026-10-02 10:00:00',
                '2026-10-02 23:30:00', '2026-10-03 01:00:00']]
    db = save_db(empty_db, tmp_path)
    report = export_feedback(db, since='2026-10-02', until='2026-10-03', updated_before='2026-10-02T23:00:00Z',
                             after_updated_at='2026-10-02T08:00:00Z', after_answer_id=answers[1], limit=1)
    assert report['candidate_count'] == 1 and report['has_more'] is True and report['written'] is False
    out = tmp_path / 'page.jsonl'
    export_feedback(db, out=out, since='2026-10-02', until='2026-10-03', updated_before='2026-10-02T23:00:00Z',
                    after_updated_at='2026-10-02T08:00:00Z', after_answer_id=answers[1])
    assert [row['answer_id'] for row in read_rows(out)] == answers[2:4]


@pytest.mark.parametrize('options', [
    {'after_updated_at': '2026-10-02T10:00:00Z'}, {'after_answer_id': 'a' * 32},
    {'after_updated_at': '2026-10-02 10:00:00', 'after_answer_id': 'a' * 32},
    {'after_updated_at': '2026-10-02T10:00Z', 'after_answer_id': 'a' * 32},
    {'after_updated_at': '2026-10-2T10:00:00Z', 'after_answer_id': 'a' * 32},
    {'after_updated_at': '2026-02-30T10:00:00Z', 'after_answer_id': 'a' * 32},
    {'after_updated_at': 20261002, 'after_answer_id': 'a' * 32},
    {'after_updated_at': '2026-10-02T10:00:00Z', 'after_answer_id': ''},
    {'after_updated_at': '2026-10-02T10:00:00Z', 'after_answer_id': 'A' * 32},
    {'after_updated_at': '2026-10-02T10:00:00Z', 'after_answer_id': 'a' * 31},
    {'after_updated_at': '2026-10-02T10:00:00Z', 'after_answer_id': 'a' * 32 + '\n'},
    {'after_updated_at': '2026-10-02T10:00:00Z', 'after_answer_id': 7},
    {'updated_before': '2026-10-03'}, {'updated_before': '2026-10-03 00:00:00'},
    {'updated_before': '2026-10-03T00:00:00+00:00'}, {'updated_before': 20261003},
])
def test_feedback_paging_options_are_checked_before_any_output(empty_db, tmp_path, options):
    from scripts.export_answer_feedback import export_feedback
    seed_vote(empty_db, '2026-10-02 10:00:00')
    db = save_db(empty_db, tmp_path)
    with pytest.raises(ValueError):
        export_feedback(db, out=tmp_path / 'review.jsonl', **options)
    assert set(tmp_path.iterdir()) == {db}


def test_feedback_statements_stay_read_only_and_credential_free(empty_db, tmp_path, monkeypatch):
    answer = seed_vote(empty_db, '2026-10-02 10:00:00')
    db = save_db(empty_db, tmp_path)
    import scripts.export_answer_feedback as module
    real_connect = sqlite3.connect
    statements = []
    def traced_connect(database_uri, **kwargs):
        conn = real_connect(database_uri, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(module.sqlite3, 'connect', traced_connect)
    module.export_feedback(db, out=tmp_path / 'review.jsonl', updated_before='2026-10-03T00:00:00Z',
                           after_updated_at='2026-10-02T09:00:00Z', after_answer_id=answer)
    assert all(s.lstrip().removeprefix('-- ').split()[0].upper() in {'SELECT', 'PRAGMA', 'BEGIN'} for s in statements)
    content = '\n'.join(s for s in statements if 'FROM answer_feedback f' in s)
    assert "f.updated_at<'2026-10-03 00:00:00'" in content
    assert "f.updated_at>'2026-10-02 09:00:00'" in content and 'ORDER BY f.updated_at, f.answer_id' in content
    assert 'feedback_token' not in content and 'expires_at' not in content and 'SELECT *' not in content


def test_feedback_cli_pages_without_printing_row_ids_and_fails_with_the_fixed_line(empty_db, tmp_path):
    answers = [seed_vote(empty_db, f'2026-10-02 1{n}:00:00') for n in range(3)]
    db = save_db(empty_db, tmp_path)
    out = tmp_path / 'page.jsonl'
    result = run_cli('scripts/export_answer_feedback.py', '--db-path', str(db), '--out', str(out), '--limit', '1',
                     '--after-updated-at', '2026-10-02T10:00:00Z', '--after-answer-id', answers[0],
                     '--updated-before', '2026-10-02T13:00:00Z', cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert [row['answer_id'] for row in read_rows(out)] == [answers[1]]
    report = json.loads(result.stdout)
    assert report['candidate_count'] == 1 and report['has_more'] is True
    assert report['updated_before'] == '2026-10-02T13:00:00Z'
    assert '2026-10-02T10:00:00Z' not in result.stdout  # the cursor is not echoed
    for answer in answers:
        assert answer not in result.stdout + result.stderr
    half = run_cli('scripts/export_answer_feedback.py', '--db-path', str(db), '--out', str(tmp_path / 'bad.jsonl'),
                   '--after-answer-id', answers[0], cwd=tmp_path)
    assert half.returncode == 1 and half.stdout == '' and half.stderr == FIXED_FEEDBACK_ERROR
    assert answers[0] not in half.stderr and not (tmp_path / 'bad.jsonl').exists()


# --- shared ------------------------------------------------------------------------------------


def test_sqlite_timestamp_is_the_inverse_of_the_export_spelling():
    from scripts.private_export import sqlite_timestamp, utc_timestamp
    assert sqlite_timestamp('2026-10-02T09:05:07Z') == '2026-10-02 09:05:07'
    assert utc_timestamp(sqlite_timestamp('2026-12-31T23:59:59Z')) == '2026-12-31T23:59:59Z'
    for value in ['2026-10-02 09:05:07', '2026-10-02T09:05:07', '2026-10-02T9:05:07Z', '2026-13-01T00:00:00Z',
                  '2026-10-02T09:05:07z', ' 2026-10-02T09:05:07Z', None, b'2026-10-02T09:05:07Z']:
        with pytest.raises(ValueError):
            sqlite_timestamp(value)
