"""Bilingual lecture handout builder.

Data model (SQLite):

* ``document``      - one handout; columns ``source_lang``, ``target_lang``.
* ``source_sentence`` - ``id``, ``document_id``, ``position``, ``text``.
* ``target_sentence`` - ``id``, ``document_id``, ``position``, ``text``.
* ``pair``            - ``source_id``, ``target_id``; the two sentences are
  shown on the same layout row.
* ``page_break``      - ``document_id``, ``k``, ``t``: a fixed printed page
  boundary after ``k`` source and ``t`` target sentences.

Positions are 1-based in the database and rewritten to a contiguous
1..N sequence whenever a sentence is inserted or deleted, so that the
order of the NT/teacher's book is preserved exactly.
"""

from __future__ import annotations

import json
import os
import random
import secrets
import sqlite3
from contextlib import closing

from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

import layout as layout_engine
import quiz as quiz_engine

SCHEMA = """
CREATE TABLE IF NOT EXISTS document (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    source_lang TEXT NOT NULL DEFAULT '原文',
    target_lang TEXT NOT NULL DEFAULT '译文'
);

CREATE TABLE IF NOT EXISTS source_sentence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    UNIQUE (document_id, position)
);

CREATE TABLE IF NOT EXISTS target_sentence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    UNIQUE (document_id, position)
);

CREATE TABLE IF NOT EXISTS pair (
    source_id INTEGER NOT NULL REFERENCES source_sentence(id) ON DELETE CASCADE,
    target_id INTEGER NOT NULL REFERENCES target_sentence(id) ON DELETE CASCADE,
    PRIMARY KEY (source_id, target_id)
);

CREATE TABLE IF NOT EXISTS page_break (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    k INTEGER NOT NULL,
    t INTEGER NOT NULL,
    UNIQUE (document_id, k, t)
);

-- A saved, published quiz.  ``payload`` is an immutable snapshot of the
-- generated questions (stem text, shuffled options and the answer key);
-- later edits to the handout never rewrite it and grading reads only it.
CREATE TABLE IF NOT EXISTS quiz (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    token TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    report TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS quiz_submission (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quiz_id INTEGER NOT NULL REFERENCES quiz(id) ON DELETE CASCADE,
    student_name TEXT NOT NULL DEFAULT '',
    answers TEXT NOT NULL DEFAULT '{}',
    score INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        DATABASE=os.environ.get("BILINGUAL_DB", os.path.join(app.instance_path, "handout.db")),
        JSON_AS_ASCII=False,
    )
    if config:
        app.config.update(config)

    os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE"])), exist_ok=True)

    def get_db():
        db = getattr(g, "_database", None)
        if db is None:
            db = g._database = sqlite3.connect(app.config["DATABASE"])
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
        return db

    app.get_db = get_db  # type: ignore[attr-defined]

    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.executescript(SCHEMA)
        db.commit()

    register_routes(app, get_db)
    register_quiz_routes(app, get_db)
    return app


# --------------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------


def _document_id(db):
    row = db.execute("SELECT id FROM document ORDER BY id LIMIT 1").fetchone()
    if row is None:
        cur = db.execute(
            "INSERT INTO document (title, source_lang, target_lang) VALUES (?, ?, ?)",
            ("双语讲义", "原文", "译文"),
        )
        db.commit()
        return cur.lastrowid
    return row["id"]


def _renumber(db, table, document_id):
    """Rewrite positions in ``table`` to 1..N in their current order."""
    rows = db.execute(
        f"SELECT id FROM {table} WHERE document_id = ? ORDER BY position, id",
        (document_id,),
    ).fetchall()
    # Move all positions above any existing value to avoid UNIQUE clashes.
    db.execute(
        f"UPDATE {table} SET position = position + 1000000 WHERE document_id = ?",
        (document_id,),
    )
    for new_position, row in enumerate(rows, start=1):
        db.execute(
            f"UPDATE {table} SET position = ? WHERE id = ?",
            (new_position, row["id"]),
        )


def _load_handout(db, document_id):
    doc = db.execute(
        "SELECT * FROM document WHERE id = ?", (document_id,)
    ).fetchone()
    sources = db.execute(
        "SELECT * FROM source_sentence WHERE document_id = ? ORDER BY position",
        (document_id,),
    ).fetchall()
    targets = db.execute(
        "SELECT * FROM target_sentence WHERE document_id = ? ORDER BY position",
        (document_id,),
    ).fetchall()
    pairs = db.execute(
        """SELECT p.source_id, p.target_id
           FROM pair p
           JOIN source_sentence s ON s.id = p.source_id
           JOIN target_sentence t ON t.id = p.target_id
           WHERE s.document_id = ? AND t.document_id = ?""",
        (document_id, document_id),
    ).fetchall()
    breaks = db.execute(
        "SELECT * FROM page_break WHERE document_id = ? ORDER BY k, t",
        (document_id,),
    ).fetchall()
    return doc, sources, targets, pairs, breaks


def _edge_list(sources, targets, pairs, need_reverse=False):
    s_pos = {row["id"]: row["position"] - 1 for row in sources}
    t_pos = {row["id"]: row["position"] - 1 for row in targets}
    edges = []
    for pair in pairs:
        s = s_pos.get(pair["source_id"])
        t = t_pos.get(pair["target_id"])
        if s is not None and t is not None:
            edges.append((s, t))
    return edges


def _pair_rows(sources, targets, pairs):
    """Group pairs into ``source_index -> [target_index, ...]``."""
    s_pos = {row["id"]: row["position"] - 1 for row in sources}
    t_pos = {row["id"]: row["position"] - 1 for row in targets}
    grouping = {}
    for pair in pairs:
        s = s_pos.get(pair["source_id"])
        t = t_pos.get(pair["target_id"])
        if s is None or t is None:
            continue
        grouping.setdefault(s, []).append(t)
    for value in grouping.values():
        value.sort()
    return grouping


def _breaks_as_dicts(breaks):
    return [{"id": b["id"], "k": b["k"], "t": b["t"]} for b in breaks]


def _render_state(db, document_id, message=None, error=None, status=200):
    doc, sources, targets, pairs, breaks = _load_handout(db, document_id)
    edges = _edge_list(sources, targets, pairs)
    break_dicts = _breaks_as_dicts(breaks)
    try:
        result = layout_engine.compute_layout(
            len(sources), len(targets), edges, break_dicts
        )
    except layout_engine.LayoutError as exc:
        # A stored break became invalid (should not happen through the UI,
        # but never fail to show the page).
        result = layout_engine.compute_layout(
            len(sources), len(targets), edges, []
        )
        error = error or str(exc)

    source_text = [row["text"] for row in sources]
    target_text = [row["text"] for row in targets]
    pair_map = _pair_rows(sources, targets, pairs)
    pages = []
    for page_index, page in enumerate(result["pages"], start=1):
        rows = []
        running_k, running_t = 0, 0
        # Recompute boundaries from row lengths; the chain starts at the
        # previous page break.
        if page_index > 1:
            previous = result["pages"][page_index - 2]["break"]
            running_k, running_t = previous["k"], previous["t"]
        for source_indices, target_indices in page["rows"]:
            running_k += len(source_indices)
            running_t += len(target_indices)
            rows.append(
                {
                    "sources": [
                        {"index": i, "text": source_text[i]}
                        for i in source_indices
                    ],
                    "targets": [
                        {"index": j, "text": target_text[j]}
                        for j in target_indices
                    ],
                    "source_numbers": "、".join(
                        str(i + 1) for i in source_indices
                    ),
                    "target_numbers": "、".join(
                        str(j + 1) for j in target_indices
                    ),
                    "end_k": running_k,
                    "end_t": running_t,
                }
            )
        pages.append(
            {
                "number": page_index,
                "rows": rows,
                "break": page["break"],
            }
        )

    annotated_breaks = []
    for page in pages:
        if page["break"] is not None:
            brk = page["break"]
            annotated_breaks.append(
                {
                    "id": brk["id"],
                    "k": brk["k"],
                    "t": brk["t"],
                    "page_before": page["number"],
                    "page_after": page["number"] + 1,
                    "source_text": _short(source_text[brk["k"] - 1], 40)
                    if brk["k"]
                    else "",
                    "target_text": _short(target_text[brk["t"] - 1], 40)
                    if brk["t"]
                    else "",
                }
            )

    quizzes = _load_quiz_summaries(db, document_id)

    return render_template(
        "handout.html",
        doc=doc,
        sources=sources,
        targets=targets,
        pair_map=pair_map,
        pages=pages,
        row_count=result["row_count"],
        page_breaks=annotated_breaks,
        message=message,
        error=error,
        n_sources=len(sources),
        n_targets=len(targets),
        quizzes=quizzes,
        max_quiz_stems=quiz_engine.MAX_STEMS,
    ), status


# --------------------------------------------------------------------------
# routes
# ------------------------------------------------------------------


def register_routes(app, get_db):
    @app.route("/")
    def index():
        db = get_db()
        document_id = _document_id(db)
        return redirect(url_for("handout", document_id=document_id))

    @app.route("/doc/<int:document_id>")
    def handout(document_id):
        db = get_db()
        doc = db.execute(
            "SELECT * FROM document WHERE id = ?", (document_id,)
        ).fetchone()
        if doc is None:
            abort(404)
        message = request.args.get("message")
        error = request.args.get("error")
        body, status = _render_state(db, document_id, message=message, error=error)
        return body, status

    @app.route("/doc/<int:document_id>/sentence", methods=["POST"])
    def add_sentence(document_id):
        db = get_db()
        _require_document(db, document_id)
        kind = request.form.get("kind")
        if kind not in ("source", "target"):
            abort(400)
        text = request.form.get("text", "").strip()
        if not text:
            return _fail(db, document_id, "句子内容不能为空。")
        table = "source_sentence" if kind == "source" else "target_sentence"
        max_position = db.execute(
            f"SELECT COALESCE(MAX(position), 0) AS m FROM {table} WHERE document_id = ?",
            (document_id,),
        ).fetchone()["m"]
        insert_at = request.form.get("position")
        if insert_at:
            try:
                position = int(insert_at)
            except ValueError:
                return _fail(db, document_id, "插入位置必须是整数。")
            if position < 1 or position > max_position + 1:
                return _fail(db, document_id, "插入位置超出范围。")
            _renumber(db, table, document_id)
            before = db.execute(
                f"SELECT id, position FROM {table} WHERE document_id = ? AND position >= ? ORDER BY position DESC",
                (document_id, position),
            ).fetchall()
            for row in before:
                db.execute(
                    f"UPDATE {table} SET position = position + 1 WHERE id = ?",
                    (row["id"],),
                )
            position_value = position
        else:
            position_value = max_position + 1
        db.execute(
            f"INSERT INTO {table} (document_id, position, text) VALUES (?, ?, ?)",
            (document_id, position_value, text),
        )
        db.commit()
        return redirect(url_for("handout", document_id=document_id, message="已添加句子。"))

    @app.route("/doc/<int:document_id>/sentence/delete", methods=["POST"])
    def delete_sentence(document_id):
        db = get_db()
        _require_document(db, document_id)
        kind = request.form.get("kind")
        if kind not in ("source", "target"):
            abort(400)
        try:
            sentence_id = int(request.form.get("sentence_id", ""))
        except ValueError:
            abort(400)
        table = "source_sentence" if kind == "source" else "target_sentence"
        row = db.execute(
            f"SELECT id FROM {table} WHERE id = ? AND document_id = ?",
            (sentence_id, document_id),
        ).fetchone()
        if row is None:
            return _fail(db, document_id, "找不到要删除的句子。")
        db.execute(f"DELETE FROM {table} WHERE id = ?", (sentence_id,))
        _renumber(db, table, document_id)
        db.commit()
        # Deleting a sentence can leave page breaks beyond the new end or
        # inside a pair's new span; such breaks are no longer printable.
        _drop_invalid_breaks(db, document_id)
        return redirect(url_for("handout", document_id=document_id, message="已删除句子。"))

    @app.route("/doc/<int:document_id>/pair", methods=["POST"])
    def add_pair(document_id):
        db = get_db()
        _require_document(db, document_id)
        try:
            source_id = int(request.form.get("source_id", ""))
            target_id = int(request.form.get("target_id", ""))
        except ValueError:
            return _fail(db, document_id, "对照关系参数无效。")
        ok_source = db.execute(
            "SELECT 1 FROM source_sentence WHERE id = ? AND document_id = ?",
            (source_id, document_id),
        ).fetchone()
        ok_target = db.execute(
            "SELECT 1 FROM target_sentence WHERE id = ? AND document_id = ?",
            (target_id, document_id),
        ).fetchone()
        if not ok_source or not ok_target:
            return _fail(db, document_id, "对照关系引用了不存在的句子。")
        exists = db.execute(
            "SELECT 1 FROM pair WHERE source_id = ? AND target_id = ?",
            (source_id, target_id),
        ).fetchone()
        if exists:
            return _fail(db, document_id, "这条对照关系已经存在。")

        # Validate against fixed page breaks before writing anything: if the
        # new pair crosses a fixed break, reject and keep both tables intact.
        sources = db.execute(
            "SELECT * FROM source_sentence WHERE document_id = ? ORDER BY position",
            (document_id,),
        ).fetchall()
        targets = db.execute(
            "SELECT * FROM target_sentence WHERE document_id = ? ORDER BY position",
            (document_id,),
        ).fetchall()
        pairs = db.execute(
            """SELECT p.source_id, p.target_id FROM pair p
               JOIN source_sentence s ON s.id = p.source_id
               JOIN target_sentence t ON t.id = p.target_id
               WHERE s.document_id = ? AND t.document_id = ?""",
            (document_id, document_id),
        ).fetchall()
        breaks = db.execute(
            "SELECT * FROM page_break WHERE document_id = ? ORDER BY k, t",
            (document_id,),
        ).fetchall()
        candidate_edges = _edge_list(sources, targets, pairs + [{"source_id": source_id, "target_id": target_id}])
        crossed = layout_engine.crossing_breaks(
            candidate_edges, _breaks_as_dicts(breaks)
        )
        if crossed:
            s_text = {row["id"]: row["text"] for row in sources}
            t_text = {row["id"]: row["text"] for row in targets}
            pages_text = "; ".join(
                "原文第 {sn} 句后 / 译文第 {tn} 句后".format(
                    sn=brk["k"], tn=brk["t"]
                )
                for brk in crossed
            )
            error = (
                "新对照关系跨过固定分页点（{pages}）：原文「{st}」与译文「{tt}」"
                "会分处两页。已退回本次改动，对照表与分页保持不变。"
            ).format(
                pages=pages_text,
                st=_short(s_text[source_id]),
                tt=_short(t_text[target_id]),
            )
            return _fail(db, document_id, error)

        db.execute(
            "INSERT INTO pair (source_id, target_id) VALUES (?, ?)",
            (source_id, target_id),
        )
        db.commit()
        return redirect(url_for("handout", document_id=document_id, message="已添加对照关系。"))

    @app.route("/doc/<int:document_id>/pair/delete", methods=["POST"])
    def delete_pair(document_id):
        db = get_db()
        _require_document(db, document_id)
        try:
            source_id = int(request.form.get("source_id", ""))
            target_id = int(request.form.get("target_id", ""))
        except ValueError:
            abort(400)
        db.execute(
            "DELETE FROM pair WHERE source_id = ? AND target_id = ?",
            (source_id, target_id),
        )
        db.commit()
        return redirect(url_for("handout", document_id=document_id, message="已删除对照关系。"))

    @app.route("/doc/<int:document_id>/break", methods=["POST"])
    def add_break(document_id):
        db = get_db()
        _require_document(db, document_id)
        # A break may be given as the boundary after row N, or by explicit
        # sentence counts k/t.
        try:
            k = int(request.form.get("k", ""))
            t = int(request.form.get("t", ""))
        except ValueError:
            return _fail(db, document_id, "分页点的句子序号必须是整数。")
        sources = db.execute(
            "SELECT COUNT(*) AS c FROM source_sentence WHERE document_id = ?",
            (document_id,),
        ).fetchone()["c"]
        targets = db.execute(
            "SELECT COUNT(*) AS c FROM target_sentence WHERE document_id = ?",
            (document_id,),
        ).fetchone()["c"]
        if not (0 <= k <= sources and 0 <= t <= targets):
            return _fail(db, document_id, "分页点超出句子范围。")
        if (k, t) in ((0, 0), (sources, targets)):
            return _fail(db, document_id, "分页点必须位于讲义内部，不能是开头或结尾。")
        pairs = db.execute(
            """SELECT p.source_id, p.target_id FROM pair p
               JOIN source_sentence s ON s.id = p.source_id
               JOIN target_sentence t ON t.id = p.target_id
               WHERE s.document_id = ? AND t.document_id = ?""",
            (document_id, document_id),
        ).fetchall()
        all_sources = db.execute(
            "SELECT * FROM source_sentence WHERE document_id = ? ORDER BY position",
            (document_id,),
        ).fetchall()
        all_targets = db.execute(
            "SELECT * FROM target_sentence WHERE document_id = ? ORDER BY position",
            (document_id,),
        ).fetchall()
        edges = _edge_list(all_sources, all_targets, pairs)
        if any(
            (i < k and j >= t) or (i >= k and j < t)
            for i, j in edges
        ):
            return _fail(
                db,
                document_id,
                "该分页点会切开已有的对照关系；请先调整对照表或换一个位置。",
            )
        exists = db.execute(
            "SELECT 1 FROM page_break WHERE document_id = ? AND k = ? AND t = ?",
            (document_id, k, t),
        ).fetchone()
        if exists:
            return _fail(db, document_id, "该分页点已经存在。")
        db.execute(
            "INSERT INTO page_break (document_id, k, t) VALUES (?, ?, ?)",
            (document_id, k, t),
        )
        db.commit()
        return redirect(url_for("handout", document_id=document_id, message="已固定分页点。"))

    @app.route("/doc/<int:document_id>/break/delete", methods=["POST"])
    def delete_break(document_id):
        db = get_db()
        _require_document(db, document_id)
        try:
            break_id = int(request.form.get("break_id", ""))
        except ValueError:
            abort(400)
        db.execute(
            "DELETE FROM page_break WHERE id = ? AND document_id = ?",
            (break_id, document_id),
        )
        db.commit()
        return redirect(url_for("handout", document_id=document_id, message="已删除分页点。"))

    @app.route("/doc/<int:document_id>/layout.json")
    def layout_json(document_id):
        db = get_db()
        doc, sources, targets, pairs, breaks = _load_handout(db, document_id)
        if doc is None:
            abort(404)
        edges = _edge_list(sources, targets, pairs)
        result = layout_engine.compute_layout(
            len(sources), len(targets), edges, _breaks_as_dicts(breaks)
        )
        return jsonify(
            {
                "n_sources": len(sources),
                "n_targets": len(targets),
                "row_count": result["row_count"],
                "boundaries": result["boundaries"],
                "pages": [
                    {
                        "rows": [
                            {"sources": s, "targets": t}
                            for s, t in page["rows"]
                        ],
                        "break": page["break"],
                    }
                    for page in result["pages"]
                ],
            }
        )


def _require_document(db, document_id):
    row = db.execute(
        "SELECT 1 FROM document WHERE id = ?", (document_id,)
    ).fetchone()
    if row is None:
        abort(404)


def _fail(db, document_id, error):
    body, status = _render_state(db, document_id, error=error, status=400)
    return body, status


def _drop_invalid_breaks(db, document_id):
    """Remove page breaks that the current sentences/pairs can no longer host.

    Deleting a sentence can push a break past the end of a column, or make a
    break fall inside a pair (the two sentences moved closer together).
    Dropping such breaks is safe: they no longer describe the fixed print.
    """
    sources = db.execute(
        "SELECT * FROM source_sentence WHERE document_id = ? ORDER BY position",
        (document_id,),
    ).fetchall()
    targets = db.execute(
        "SELECT * FROM target_sentence WHERE document_id = ? ORDER BY position",
        (document_id,),
    ).fetchall()
    pairs = db.execute(
        """SELECT p.source_id, p.target_id FROM pair p
           JOIN source_sentence s ON s.id = p.source_id
           JOIN target_sentence t ON t.id = p.target_id
           WHERE s.document_id = ? AND t.document_id = ?""",
        (document_id, document_id),
    ).fetchall()
    breaks = db.execute(
        "SELECT * FROM page_break WHERE document_id = ? ORDER BY k, t",
        (document_id,),
    ).fetchall()
    n_sources, n_targets = len(sources), len(targets)
    edges = _edge_list(sources, targets, pairs)
    seen = set()
    for brk in breaks:
        k, t = brk["k"], brk["t"]
        keep = (
            0 <= k <= n_sources
            and 0 <= t <= n_targets
            and (k, t) not in ((0, 0), (n_sources, n_targets))
            and (k, t) not in seen
            and all(
                not ((i < k and j >= t) or (i >= k and j < t))
                for i, j in edges
            )
        )
        if keep:
            seen.add((k, t))
        else:
            db.execute("DELETE FROM page_break WHERE id = ?", (brk["id"],))
    db.commit()


def _short(text, limit=24):
    if not text:
        return ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------
# in-class translation quiz (snapshot, shareable, graded at submission)
# --------------------------------------------------------------------------


def _load_quiz_summaries(db, document_id):
    rows = db.execute(
        """SELECT q.id, q.token, q.title, q.created_at, q.payload,
                  (SELECT COUNT(*) FROM quiz_submission s
                     WHERE s.quiz_id = q.id) AS submission_count
           FROM quiz q
           WHERE q.document_id = ?
           ORDER BY q.id DESC""",
        (document_id,),
    ).fetchall()
    summaries = []
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
            n_questions = len(payload.get("questions", []))
        except (ValueError, TypeError):
            n_questions = 0
        summaries.append(
            {
                "id": row["id"],
                "token": row["token"],
                "title": row["title"],
                "created_at": row["created_at"],
                "n_questions": n_questions,
                "submission_count": row["submission_count"],
            }
        )
    return summaries


def _get_quiz_by_token(db, token):
    return db.execute("SELECT * FROM quiz WHERE token = ?", (token,)).fetchone()


def _quiz_payload(quiz_row):
    return json.loads(quiz_row["payload"] or "{}")


def _quiz_report(quiz_row):
    try:
        return json.loads(quiz_row["report"] or "{}")
    except (ValueError, TypeError):
        return {}


def _build_stems_for_selection(db, document_id, selected_ids):
    """Turn ticked source ids into engine ``Stem`` objects.

    Correct texts are derived from current pairs and collapsed by text: a
    target text is correct for a stem when any same-text target sentence is
    paired with it.  Returns ``(stems, source_rows_by_id, target_rows)``.
    """
    _doc, sources, targets, pairs, _breaks = _load_handout(db, document_id)
    source_by_id = {row["id"]: row for row in sources}

    paired_sources_by_target: dict[int, list[int]] = {}
    for pair in pairs:
        paired_sources_by_target.setdefault(pair["target_id"], []).append(
            pair["source_id"]
        )

    correct_by_source: dict[int, list[str]] = {row["id"]: [] for row in sources}
    seen_text: dict[int, set[str]] = {row["id"]: set() for row in sources}
    # Walk targets in displayed order so correct_texts has a stable order.
    for target in targets:
        text = target["text"]
        for source_id in paired_sources_by_target.get(target["id"], []):
            if source_id in correct_by_source and text not in seen_text[source_id]:
                seen_text[source_id].add(text)
                correct_by_source[source_id].append(text)

    stems = []
    for source_id in selected_ids:
        source = source_by_id[source_id]
        stems.append(
            quiz_engine.Stem(
                source_id=source["id"],
                position=source["position"],
                text=source["text"],
                correct_texts=tuple(correct_by_source.get(source_id, [])),
            )
        )
    pool_texts = [row["text"] for row in targets]
    return stems, source_by_id, pool_texts


def register_quiz_routes(app, get_db):
    @app.route("/doc/<int:document_id>/quiz/generate", methods=["POST"])
    def generate_quiz(document_id):
        db = get_db()
        _require_document(db, document_id)

        raw_ids = request.form.getlist("source_ids")
        selected_ids: list[int] = []
        for raw in raw_ids:
            try:
                sid = int(raw)
            except (TypeError, ValueError):
                return _fail(db, document_id, "勾选的原文句子编号无效。")
            if sid not in selected_ids:
                selected_ids.append(sid)

        if not selected_ids:
            return _fail(db, document_id, "请先勾选至少 1 句原文，再生成随堂练习。")
        if len(selected_ids) > quiz_engine.MAX_STEMS:
            return _fail(
                db,
                document_id,
                f"每套练习最多勾选 {quiz_engine.MAX_STEMS} 句原文，"
                f"本次勾选了 {len(selected_ids)} 句，请减少勾选后重试。",
            )

        stems, source_by_id, pool_texts = _build_stems_for_selection(
            db, document_id, selected_ids
        )
        missing = [sid for sid in selected_ids if sid not in source_by_id]
        if missing:
            return _fail(db, document_id, "勾选的原文中包含已不存在的句子，请刷新讲义后重试。")

        result = quiz_engine.generate_quiz(stems, pool_texts, rng=random.Random())

        if not result.questions:
            # Nothing buildable: surface only the reason, do not save a quiz.
            return _fail(db, document_id, result.reason or "无法生成练习。")

        doc = db.execute(
            "SELECT title FROM document WHERE id = ?", (document_id,)
        ).fetchone()
        title = f"{doc['title']} · 选译文随堂练习（{len(result.questions)} 题）"
        token = secrets.token_urlsafe(16)
        payload = {
            "version": 1,
            "document_id": document_id,
            "title": title,
            "questions": result.payload_questions,
        }
        report = {
            "selected": result.selected,
            "used_source_ids": result.used_source_ids,
            "unused": result.unused,
            "pool_distinct": result.pool_distinct,
            "max_stems": quiz_engine.MAX_STEMS,
        }
        cur = db.execute(
            "INSERT INTO quiz (document_id, token, title, payload, report) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                document_id,
                token,
                title,
                json.dumps(payload, ensure_ascii=False),
                json.dumps(report, ensure_ascii=False),
            ),
        )
        db.commit()
        return redirect(url_for("quiz_manage", token=token, created=1))

    @app.route("/quiz/<token>")
    def quiz_take(token):
        db = get_db()
        quiz_row = _get_quiz_by_token(db, token)
        if quiz_row is None:
            abort(404)
        payload = _quiz_payload(quiz_row)
        return render_template(
            "quiz_take.html",
            quiz=quiz_row,
            payload=payload,
            error=request.args.get("error"),
            form_name="",
            form_answers={},
        )

    @app.route("/quiz/<token>/submit", methods=["POST"])
    def quiz_submit(token):
        db = get_db()
        quiz_row = _get_quiz_by_token(db, token)
        if quiz_row is None:
            abort(404)
        payload = _quiz_payload(quiz_row)
        questions = payload.get("questions", [])
        student_name = request.form.get("name", "").strip()[:50]

        answers: dict[str, str] = {}
        form_answers: dict[str, str] = {}
        missing = []
        for question in questions:
            qid = question["uid"]
            chosen = request.form.get(f"answer_{qid}", "")
            option_uids = {option["uid"] for option in question.get("options", [])}
            if chosen not in option_uids:
                missing.append(qid)
                continue
            answers[qid] = chosen
            form_answers[qid] = chosen

        if missing:
            return (
                render_template(
                    "quiz_take.html",
                    quiz=quiz_row,
                    payload=payload,
                    error="请回答全部题目后再交卷（每一题都要选择一个译文）。",
                    form_name=student_name,
                    form_answers=form_answers,
                ),
                400,
            )

        score = sum(
            1
            for question in questions
            if quiz_engine.grade_answer(question, answers[question["uid"]])
        )
        total = len(questions)
        cur = db.execute(
            "INSERT INTO quiz_submission (quiz_id, student_name, answers, score, total) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                quiz_row["id"],
                student_name,
                json.dumps(answers, ensure_ascii=False),
                score,
                total,
            ),
        )
        db.commit()
        return redirect(url_for("quiz_result", token=token, submission_id=cur.lastrowid))

    @app.route("/quiz/<token>/submission/<int:submission_id>")
    def quiz_result(token, submission_id):
        db = get_db()
        quiz_row = _get_quiz_by_token(db, token)
        if quiz_row is None:
            abort(404)
        submission = db.execute(
            "SELECT * FROM quiz_submission WHERE id = ? AND quiz_id = ?",
            (submission_id, quiz_row["id"]),
        ).fetchone()
        if submission is None:
            abort(404)
        payload = _quiz_payload(quiz_row)
        answers = json.loads(submission["answers"] or "{}")

        review = []
        for index, question in enumerate(payload.get("questions", []), start=1):
            chosen_uid = answers.get(question["uid"])
            options_review = []
            for option in question.get("options", []):
                options_review.append(
                    {
                        "uid": option["uid"],
                        "text": option["text"],
                        "correct": bool(option.get("correct")),
                        "chosen": option["uid"] == chosen_uid,
                    }
                )
            chosen_option = next(
                (o for o in options_review if o["uid"] == chosen_uid), None
            )
            review.append(
                {
                    "index": index,
                    "uid": question["uid"],
                    "stem": question["stem"],
                    "source_position": question.get("source_position"),
                    "options": options_review,
                    "chosen_text": chosen_option["text"] if chosen_option else "（未作答）",
                    "is_correct": bool(chosen_option and chosen_option["correct"]),
                }
            )
        return render_template(
            "quiz_result.html",
            quiz=quiz_row,
            payload=payload,
            submission=submission,
            review=review,
        )

    @app.route("/quiz/<token>/manage")
    def quiz_manage(token):
        db = get_db()
        quiz_row = _get_quiz_by_token(db, token)
        if quiz_row is None:
            abort(404)
        payload = _quiz_payload(quiz_row)
        report = _quiz_report(quiz_row)
        submissions = db.execute(
            "SELECT * FROM quiz_submission WHERE quiz_id = ? ORDER BY id DESC",
            (quiz_row["id"],),
        ).fetchall()
        share_url = request.host_url.rstrip("/") + url_for("quiz_take", token=token)
        return render_template(
            "quiz_manage.html",
            quiz=quiz_row,
            payload=payload,
            report=report,
            submissions=submissions,
            share_url=share_url,
            message=request.args.get("created") and "练习已保存：复制学生链接即可分享；题目与答案已锁定。",
        )


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
