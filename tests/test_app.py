import sqlite3

import pytest

import app as app_module


@pytest.fixture()
def client(tmp_path):
    application = app_module.create_app(
        {"TESTING": True, "DATABASE": str(tmp_path / "test.db")}
    )
    with application.test_client() as test_client:
        test_client.get("/")
        yield test_client, application


def db_of(client):
    return sqlite3.connect(client[1].config["DATABASE"])


def add(client, kind, text, position=None):
    data = {"kind": kind, "text": text}
    if position is not None:
        data["position"] = str(position)
    return client[0].post("/doc/1/sentence", data=data)


def ids(client, table):
    with db_of(client) as db:
        return [
            row[0]
            for row in db.execute(
                f"SELECT id FROM {table} ORDER BY position"
            )
        ]


def test_render_and_add_sentences(client):
    add(client, "source", "Hello")
    add(client, "target", "你好")
    response = client[0].get("/doc/1")
    assert response.status_code == 200
    assert "Hello" in response.get_data(as_text=True)


def test_insert_at_position_keeps_order(client):
    add(client, "source", "First")
    add(client, "source", "Third")
    add(client, "source", "Second", position=2)
    with db_of(client) as db:
        positions = db.execute(
            "SELECT position, text FROM source_sentence ORDER BY position"
        ).fetchall()
    assert positions == [(1, "First"), (2, "Second"), (3, "Third")]


def test_one_to_many_pair_shares_row(client):
    for text in ("S1", "S2"):
        add(client, "source", text)
    for text in ("T1", "T2", "T3"):
        add(client, "target", text)
    src = ids(client, "source_sentence")
    tgt = ids(client, "target_sentence")
    client[0].post("/doc/1/pair", data={"source_id": src[0], "target_id": tgt[0]})
    client[0].post("/doc/1/pair", data={"source_id": src[0], "target_id": tgt[1]})
    client[0].post("/doc/1/pair", data={"source_id": src[1], "target_id": tgt[2]})
    response = client[0].get("/doc/1/layout.json")
    pages = response.get_json()["pages"]
    assert pages[0]["rows"] == [
        {"sources": [0], "targets": [0, 1]},
        {"sources": [1], "targets": [2]},
    ]


def test_new_pair_crossing_fixed_break_is_rejected(client):
    for i in range(1, 5):
        add(client, "source", f"S{i}")
        add(client, "target", f"T{i}")
    src = ids(client, "source_sentence")
    tgt = ids(client, "target_sentence")
    for s_id, t_id in zip(src, tgt):
        client[0].post("/doc/1/pair", data={"source_id": s_id, "target_id": t_id})
    response = client[0].post("/doc/1/break", data={"k": 2, "t": 2})
    assert response.status_code == 302

    response = client[0].post(
        "/doc/1/pair", data={"source_id": src[0], "target_id": tgt[2]}
    )
    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "跨过固定分页点" in body
    assert "S1" in body and "T3" in body
    with db_of(client) as db:
        assert db.execute("SELECT COUNT(*) FROM pair").fetchone()[0] == 4
        breaks = db.execute("SELECT k, t FROM page_break").fetchall()
    assert breaks == [(2, 2)]
    # the layout is unchanged
    layout = client[0].get("/doc/1/layout.json").get_json()
    assert len(layout["pages"]) == 2


def test_break_inside_existing_pair_is_refused(client):
    add(client, "source", "S1")
    add(client, "source", "S2")
    add(client, "target", "T1")
    add(client, "target", "T2")
    src = ids(client, "source_sentence")
    tgt = ids(client, "target_sentence")
    client[0].post("/doc/1/pair", data={"source_id": src[0], "target_id": tgt[1]})
    response = client[0].post("/doc/1/break", data={"k": 1, "t": 1})
    assert response.status_code == 400
    with db_of(client) as db:
        assert db.execute("SELECT COUNT(*) FROM page_break").fetchone()[0] == 0


def test_delete_sentence_removes_pairs_and_fixes_positions(client):
    for i in range(1, 4):
        add(client, "source", f"S{i}")
        add(client, "target", f"T{i}")
    src = ids(client, "source_sentence")
    tgt = ids(client, "target_sentence")
    client[0].post("/doc/1/pair", data={"source_id": src[1], "target_id": tgt[1]})
    client[0].post(
        "/doc/1/sentence/delete",
        data={"kind": "target", "sentence_id": tgt[1]},
    )
    with db_of(client) as db:
        assert db.execute("SELECT COUNT(*) FROM pair").fetchone()[0] == 0
        positions = db.execute(
            "SELECT position FROM target_sentence ORDER BY position"
        ).fetchall()
    assert positions == [(1,), (2,)]


def test_duplicate_pair_rejected(client):
    add(client, "source", "S1")
    add(client, "target", "T1")
    src = ids(client, "source_sentence")
    tgt = ids(client, "target_sentence")
    client[0].post("/doc/1/pair", data={"source_id": src[0], "target_id": tgt[0]})
    response = client[0].post(
        "/doc/1/pair", data={"source_id": src[0], "target_id": tgt[0]}
    )
    assert response.status_code == 400
    with db_of(client) as db:
        assert db.execute("SELECT COUNT(*) FROM pair").fetchone()[0] == 1
