"""Tests for the shareable, snapshot-backed translation quiz feature."""

import json
import random
import sqlite3

import pytest

import app as app_module
import quiz


# --------------------------------------------------------------------------
# engine tests
# --------------------------------------------------------------------------


def _validate_plan(result, stems, pool):
    """Check every hard constraint of a generated plan."""
    pool_set = set(pool)
    used_texts = []
    correct_map = {s.source_id: set(s.correct_texts) for s in stems}
    for q in result.questions:
        assert len(q.options) == 3
        texts = [o["text"] for o in q.options]
        assert len(set(texts)) == 3  # options within a question are distinct
        assert sum(1 for o in q.options if o["correct"]) == 1
        correct = next(o["text"] for o in q.options if o["correct"])
        assert correct == q.correct_text
        assert correct in correct_map[q.source_id]
        # Distractors must not be correct for this stem under the pairing rule.
        for o in q.options:
            if not o["correct"]:
                assert o["text"] not in correct_map[q.source_id]
                assert o["text"] in pool_set
        used_texts.extend(texts)
    # The whole set uses every option text at most once.
    assert len(used_texts) == len(set(used_texts))
    assert len(result.used_source_ids) == len(result.questions)
    assert len(set(result.used_source_ids)) == len(result.used_source_ids)


def _brute_max(stems, pool):
    """Exhaustive oracle: max questions under the same global uniqueness."""
    pool = list(dict.fromkeys(pool))
    triples_per_stem = []
    for stem in stems:
        correct = list(stem.correct_texts)
        wrong = [t for t in pool if t not in set(stem.correct_texts)]
        triples = []
        for c in correct:
            for i in range(len(wrong)):
                for j in range(i + 1, len(wrong)):
                    triples.append((c, wrong[i], wrong[j]))
        triples_per_stem.append(triples)

    best = 0

    def dfs(i, used, count):
        nonlocal best
        if count + len(stems) - i <= best:
            return
        if i == len(stems):
            best = max(best, count)
            return
        dfs(i + 1, used, count)  # leave this stem unused
        for triple in triples_per_stem[i]:
            texts = set(triple)
            if texts & used:
                continue
            dfs(i + 1, used | texts, count + 1)

    dfs(0, set(), 0)
    return best


@pytest.mark.parametrize("seed", range(60))
def test_solver_is_optimal_against_brute_force(seed):
    rng = random.Random(seed)
    n_stems = rng.randint(0, 4)
    n_texts = rng.randint(0, 6)
    pool = [f"T{t}" for t in range(n_texts)]
    stems = []
    for sid in range(1, n_stems + 1):
        n_correct = rng.randint(0, min(2, n_texts))
        correct = tuple(rng.sample(pool, n_correct)) if n_correct else ()
        stems.append(quiz.Stem(sid, sid, f"S{sid}", correct))
    result = quiz.generate_quiz(stems, pool, rng=random.Random(seed + 1))
    _validate_plan(result, stems, pool)
    assert result.question_count == _brute_max(stems, pool)


def test_conflict_fixture_picks_five_and_reports_unused():
    pool = list(dict.fromkeys(["A", "A", "B", "B", "C", "D", "E", "F", "G"] + [f"X{i}" for i in range(17)]))
    stems = [
        quiz.Stem(1, 1, "S1", ("A",)),
        quiz.Stem(2, 2, "S2", ("A",)),       # same correct text as S1
        quiz.Stem(3, 3, "S3", ("B",)),
        quiz.Stem(4, 4, "S4", ("B",)),       # same correct text as S3
        quiz.Stem(5, 5, "S5", ("C",)),
        quiz.Stem(6, 6, "S6", ("D",)),
        quiz.Stem(7, 7, "S7", ("E",)),
        quiz.Stem(8, 8, "S8", ()),           # no pair
    ]
    result = quiz.generate_quiz(stems, pool, rng=random.Random(7))
    assert result.question_count == 5
    assert [q.source_position for q in result.questions] == [1, 3, 5, 6, 7]
    assert [u["position"] for u in result.unused] == [2, 4, 8]
    assert {u["code"] for u in result.unused} == {"conflict", "no_pair"}
    _validate_plan(result, stems, pool)


def test_zero_questions_reason_only():
    stems = [quiz.Stem(1, 1, "S1", ())]
    result = quiz.generate_quiz(stems, ["A", "B", "C"], rng=random.Random(1))
    assert result.questions == []
    assert result.reason and "一道题也出不了" in result.reason
    assert result.unused[0]["code"] == quiz.REASON_NO_PAIR

    # Correct text exists but fewer than two distinct wrong texts.
    stems = [quiz.Stem(1, 1, "S1", ("A",))]
    result = quiz.generate_quiz(stems, ["A", "B"], rng=random.Random(1))
    assert result.questions == []
    assert result.unused[0]["code"] == quiz.REASON_TOO_FEW_DISTRACTORS


def test_pool_scarcity_caps_questions():
    pool = ["A", "B", "C"]
    stems = [quiz.Stem(1, 1, "S1", ("A",)), quiz.Stem(2, 2, "S2", ("A",))]
    result = quiz.generate_quiz(stems, pool, rng=random.Random(1))
    assert result.question_count == 1
    _validate_plan(result, stems, pool)


def test_eight_stems_large_pool_is_fast_and_valid():
    rng = random.Random(11)
    pool = [f"译文{ i:03d}" for i in range(80)]
    stems = [
        quiz.Stem(i + 1, i + 1, f"原文{i + 1}", (pool[i],))
        for i in range(8)
    ]
    result = quiz.generate_quiz(stems, pool, rng=rng)
    assert result.question_count == 8
    _validate_plan(result, stems, pool)


def test_payload_has_shuffled_options_and_key():
    stems = [quiz.Stem(1, 1, "题干", ("正确",))]
    result = quiz.generate_quiz(stems, ["正确", "干扰一", "干扰二"], rng=random.Random(3))
    payload = result.payload_questions[0]
    assert payload["stem"] == "题干"
    assert len(payload["options"]) == 3
    key = payload["correct_option_uid"]
    key_option = next(o for o in payload["options"] if o["uid"] == key)
    assert key_option["text"] == "正确" and key_option["correct"] is True
    assert quiz.grade_answer(payload, key) is True
    wrong_uid = next(o["uid"] for o in payload["options"] if not o["correct"])
    assert quiz.grade_answer(payload, wrong_uid) is False
    assert quiz.grade_answer(payload, "bogus") is False


# --------------------------------------------------------------------------
# HTTP / persistence / snapshot tests
# --------------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path):
    application = app_module.create_app(
        {"TESTING": True, "DATABASE": str(tmp_path / "quiz.db")}
    )
    with application.test_client() as test_client:
        test_client.get("/")
        yield test_client, application


def db_of(application):
    return sqlite3.connect(application.config["DATABASE"])


def add_sentence(client, kind, text):
    return client.post("/doc/1/sentence", data={"kind": kind, "text": text})


def sentence_ids(application, table):
    with db_of(application) as db:
        return [r[0] for r in db.execute(f"SELECT id FROM {table} ORDER BY position")]


def make_handout(client, application):
    for text in ("原文一", "原文二", "原文三", "原文四（无对照）"):
        add_sentence(client, "source", text)
    for text in ("译文甲", "译文乙", "译文丙", "译文丁", "译文戊", "译文己"):
        add_sentence(client, "target", text)
    src = sentence_ids(application, "source_sentence")
    tgt = sentence_ids(application, "target_sentence")
    client.post("/doc/1/pair", data={"source_id": src[0], "target_id": tgt[0]})
    client.post("/doc/1/pair", data={"source_id": src[1], "target_id": tgt[1]})
    client.post("/doc/1/pair", data={"source_id": src[2], "target_id": tgt[2]})
    return src, tgt


def generate(client, source_ids):
    resp = client.post(
        "/doc/1/quiz/generate",
        data={"source_ids": [str(i) for i in source_ids]},
    )
    return resp


def quiz_token_from_redirect(resp):
    assert resp.status_code == 302
    location = resp.headers["Location"]
    return location.rstrip("/").split("/quiz/")[1].split("/")[0]


def quiz_payload(application, token):
    with db_of(application) as db:
        row = db.execute("SELECT payload, report FROM quiz WHERE token=?", (token,)).fetchone()
    return json.loads(row[0]), json.loads(row[1])


def test_generate_persists_snapshot_and_student_submits_score(client):
    test_client, application = client
    src, _tgt = make_handout(test_client, application)

    resp = generate(test_client, src)
    token = quiz_token_from_redirect(resp)
    assert "/manage" in resp.headers["Location"]

    payload, report = quiz_payload(application, token)
    assert len(payload["questions"]) == 2  # 6 distinct texts -> at most 2 questions
    assert report["unused"] and {u["position"] for u in report["unused"]} == {3, 4}
    assert {u["code"] for u in report["unused"]} == {"conflict", "no_pair"}

    # Teacher manage page lists the locked key and the unused sentences.
    manage = test_client.get(f"/quiz/{token}/manage")
    assert manage.status_code == 200
    body = manage.get_data(as_text=True)
    assert "未用上的原文（2 句）" in body
    assert "原文三" in body and "原文四（无对照）" in body
    assert "复制链接" in body

    # Student page renders stems/options but never exposes the answer flag.
    take = test_client.get(f"/quiz/{token}")
    assert take.status_code == 200
    take_body = take.get_data(as_text=True)
    assert "原文一" in take_body and "译文甲" in take_body
    assert "正确答案" not in take_body

    # Anonymous/new client can open the shared link.
    anon = application.test_client()
    assert anon.get(f"/quiz/{token}").status_code == 200

    # Submit all correct answers using the snapshot key.
    answers = {}
    for q in payload["questions"]:
        answers[f"answer_{q['uid']}"] = q["correct_option_uid"]
    submit = anon.post(f"/quiz/{token}/submit", data={"name": "小明", **answers})
    assert submit.status_code == 302
    result_url = submit.headers["Location"]
    result_page = anon.get(result_url)
    assert result_page.status_code == 200
    result_body = result_page.get_data(as_text=True)
    assert '<div class="score-big">2' in result_body
    assert "满分！全部答对。" in result_body

    # A second submission with the first answer wrong scores 1/2.
    q0 = payload["questions"][0]
    wrong_uid = next(o["uid"] for o in q0["options"] if not o["correct"])
    bad = {f"answer_{q['uid']}": q["correct_option_uid"] for q in payload["questions"]}
    bad[f"answer_{q0['uid']}"] = wrong_uid
    submit2 = anon.post(f"/quiz/{token}/submit", data=bad)
    page2 = anon.get(submit2.headers["Location"])
    body2 = page2.get_data(as_text=True)
    assert '<div class="score-big">1' in body2
    assert "回答错误" in body2

    # Submissions are recorded and shown on the manage page.
    manage_after = test_client.get(f"/quiz/{token}/manage").get_data(as_text=True)
    assert "小明" in manage_after and "交卷记录（2 份）" in manage_after
    with db_of(application) as db:
        assert db.execute("SELECT COUNT(*) FROM quiz_submission").fetchone()[0] == 2


def test_missing_answer_is_rejected(client):
    test_client, application = client
    src, _tgt = make_handout(test_client, application)
    token = quiz_token_from_redirect(generate(test_client, src[:2]))
    payload, _ = quiz_payload(application, token)
    q0 = payload["questions"][0]
    data = {f"answer_{q0['uid']}": q0["correct_option_uid"]}  # omit q1
    resp = test_client.post(f"/quiz/{token}/submit", data=data)
    assert resp.status_code == 400
    assert "请回答全部题目" in resp.get_data(as_text=True)
    with db_of(application) as db:
        assert db.execute("SELECT COUNT(*) FROM quiz_submission").fetchone()[0] == 0


def test_unknown_token_404(client):
    assert client[0].get("/quiz/does-not-exist").status_code == 404


def test_selection_limits_and_empty_selection(client):
    test_client, application = client
    for i in range(9):
        add_sentence(test_client, "source", f"S{i}")
    ids = sentence_ids(application, "source_sentence")

    resp = generate(test_client, ids)  # 9 > 8
    assert resp.status_code == 400
    assert "最多勾选 8 句" in resp.get_data(as_text=True)
    with db_of(application) as db:
        assert db.execute("SELECT COUNT(*) FROM quiz").fetchone()[0] == 0

    resp = test_client.post("/doc/1/quiz/generate", data={})
    assert resp.status_code == 400
    assert "请先勾选至少 1 句原文" in resp.get_data(as_text=True)


def test_zero_generation_shows_only_reason_and_saves_nothing(client):
    test_client, application = client
    add_sentence(test_client, "source", "孤独的原文")
    src = sentence_ids(application, "source_sentence")
    resp = generate(test_client, src)
    assert resp.status_code == 400
    body = resp.get_data(as_text=True)
    assert "一道题也出不了" in body
    assert "没有对照译文" in body
    with db_of(application) as db:
        assert db.execute("SELECT COUNT(*) FROM quiz").fetchone()[0] == 0


def test_published_quiz_keeps_original_questions_and_grades_by_snapshot_after_handout_edits(client):
    test_client, application = client
    src, tgt = make_handout(test_client, application)
    token = quiz_token_from_redirect(generate(test_client, src))
    payload_before, _ = quiz_payload(application, token)
    original_stems = [q["stem"] for q in payload_before["questions"]]
    original_option_texts = {o["text"] for q in payload_before["questions"] for o in q["options"]}

    # Mutate the handout after publication: delete a translation that is the
    # correct answer of question 1 (cascades its pair) and delete another pair.
    q0 = payload_before["questions"][0]
    correct_text_q0 = next(o["text"] for o in q0["options"] if o["correct"])
    with db_of(application) as db:
        target_to_delete = db.execute(
            "SELECT id FROM target_sentence WHERE text=? ORDER BY id LIMIT 1",
            (correct_text_q0,),
        ).fetchone()[0]
    del_resp = test_client.post(
        "/doc/1/sentence/delete",
        data={"kind": "target", "sentence_id": str(target_to_delete)},
    )
    assert del_resp.status_code == 302

    q1 = payload_before["questions"][1]
    correct_text_q1 = next(o["text"] for o in q1["options"] if o["correct"])
    with db_of(application) as db:
        t_id = db.execute(
            "SELECT id FROM target_sentence WHERE text=?", (correct_text_q1,)
        ).fetchone()[0]
        # find the source paired to that target at generation time via snapshot source_id
        s_id_q1 = q1["source_id"]
    pair_del = test_client.post(
        "/doc/1/pair/delete", data={"source_id": str(s_id_q1), "target_id": str(t_id)}
    )
    assert pair_del.status_code == 302

    # The published student page still shows the original snapshot.
    take = test_client.get(f"/quiz/{token}")
    assert take.status_code == 200
    body = take.get_data(as_text=True)
    for stem in original_stems:
        assert stem in body
    for text in original_option_texts:
        assert text in body

    # Grading still follows the frozen key: all snapshot-correct answers score full.
    payload_after, _ = quiz_payload(application, token)
    answers = {
        f"answer_{q['uid']}": q["correct_option_uid"]
        for q in payload_after["questions"]
    }
    submit = test_client.post(f"/quiz/{token}/submit", data={"name": "改动后交卷", **answers})
    assert submit.status_code == 302
    result = test_client.get(submit.headers["Location"]).get_data(as_text=True)
    assert '<div class="score-big">2' in result
    assert "满分！全部答对。" in result

    # The handout itself really changed (the deleted translation is gone from
    # the editor page), proving the snapshot is independent of current data.
    handout = test_client.get("/doc/1").get_data(as_text=True)
    assert correct_text_q0 not in handout


def test_handout_page_lists_saved_quiz_with_share_link(client):
    test_client, application = client
    src, _tgt = make_handout(test_client, application)
    token = quiz_token_from_redirect(generate(test_client, src[:3]))
    body = test_client.get("/doc/1").get_data(as_text=True)
    assert f"/quiz/{token}" in body
    assert "学生作答链接" in body
    assert "随堂练习" in body
