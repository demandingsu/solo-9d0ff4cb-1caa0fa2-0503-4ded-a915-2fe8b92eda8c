"""Seed a demo handout that exercises the quiz conflict rules.

Run locally (from the project root, with Flask installed)::

    python seed_demo.py            # seed the database in BILINGUAL_DB
    python seed_demo.py --force    # wipe existing rows and reseed

Inside the Docker Compose stack::

    docker compose exec web python seed_demo.py --force

The fixture deliberately contains:

* 10 source sentences S1..S10; the teacher ticks S1..S8.
* 24 distinct translation texts A..X across 26 target sentences, because
  texts A and B each appear twice (duplicate same-text translations).
* Text A is paired to both S1 and S2 (via the two duplicate target rows);
  text B is paired to both S3 and S4.  Under "same text = one option, each
  option used at most once in the whole quiz", only one stem of each pair
  can be used, so the maximum quiz from S1..S8 has 5 questions and the
  unused list is S2 / S4 (option conflict) and S8 (no correspondence).
"""

from __future__ import annotations

import os
import sys

import app as app_module

DOC_TITLE = "经济学基础 · 双语讲义（演示）"

# (source text, [paired translation text keys])
SOURCES: list[tuple[str, list[str]]] = [
    ("稀缺性是经济学的出发点：资源总是有限的，而人的欲望无穷。", ["A"]),
    ("价格不是人为规定的，而是市场交易的结果。", ["A"]),  # shares text A (duplicate translation)
    ("当需求增加而供给不变时，均衡价格会上升。", ["B"]),
    ("供给曲线反映生产者在不同价格下愿意出售的数量。", ["B"]),  # shares text B (duplicate)
    ("通货膨胀是一般物价水平持续、普遍的上涨。", ["C"]),
    ("做选择时真正的成本，是你放弃的最好选项。", ["D"]),
    ("厂商根据边际成本与边际收益决定产量。", ["E"]),
    ("外部性会使市场均衡偏离社会最优。", []),  # no correspondence -> cannot be a stem
    ("比较优势理论说明，各国专业化生产再贸易可以双赢。", ["F"]),
    ("货币供给过快增长往往引发物价上涨。", ["G"]),
]

# Translation bank.  Keys A..X name distinct texts; A and B are inserted
# twice as separate target sentences with identical text.
TRANSLATIONS: dict[str, str] = {
    "A": "稀缺性是经济学研究的起点：资源有限，而欲望无限。",
    "B": "需求增加而供给不变时，均衡价格上升。",
    "C": "通货膨胀指一般物价水平持续普遍上涨。",
    "D": "机会成本是做出选择时所放弃的最高价值替代。",
    "E": "厂商按照边际成本等于边际收益来决定产量。",
    "F": "比较优势理论表明，各国按比较优势分工并贸易可以互利。",
    "G": "货币供应量增长过快，往往会导致物价上涨。",
    "H": "国内生产总值衡量一个经济体在一定时期内生产的最终产品与服务总价值。",
    "I": "失业率与通货膨胀之间在短期可能存在此消彼长的关系。",
    "J": "财政政策通过政府支出和税收影响总需求。",
    "K": "货币政策由中央银行执行，主要工具是利率和存款准备金率。",
    "L": "弹性衡量需求量或供给量对价格变动的敏感程度。",
    "M": "完全竞争市场中，厂商是价格的接受者。",
    "N": "垄断厂商通过限制产量来提高价格。",
    "O": "公共物品具有非竞争性和非排他性。",
    "P": "囚徒困境说明个体理性可能导致集体非理性。",
    "Q": "效用是消费者从商品或服务中获得的满足程度。",
    "R": "无差异曲线表示能带来相同效用的两种商品组合。",
    "S": "规模经济指产量扩大时平均成本下降。",
    "T": "汇率是两种货币之间兑换的比率。",
    "U": "进口关税会提高国内价格并保护本国生产者。",
    "V": "经济增长通常用实际国内生产总值的增长率衡量。",
    "W": "储蓄是收入中未用于消费的部分。",
    "X": "经济周期包括繁荣、衰退、萧条和复苏四个阶段。",
}

# Target insertion order: duplicate A and B rows sit right after their first
# copy so positions are stable and easy to reason about.
TARGET_ORDER: list[str] = [
    "A", "A", "B", "B", "C", "D", "E", "F", "G",
    "H", "I", "J", "K", "L", "M", "N", "O", "P",
    "Q", "R", "S", "T", "U", "V", "W", "X",
]


def main(force: bool) -> int:
    db_path = os.environ.get(
        "BILINGUAL_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance", "handout.db")
    )
    application = app_module.create_app({"DATABASE": db_path})
    with application.app_context():
        db = application.get_db()
        document_id = None
        row = db.execute("SELECT id FROM document ORDER BY id LIMIT 1").fetchone()
        if row is not None:
            document_id = row["id"]
            existing = db.execute(
                "SELECT COUNT(*) AS c FROM source_sentence WHERE document_id = ?",
                (document_id,),
            ).fetchone()["c"]
            if existing and not force:
                print(f"handout document {document_id} already has {existing} sentences; "
                      "run with --force to reset the demo data.")
                return 0
            if force:
                for table in ("quiz_submission", "quiz", "pair", "page_break",
                              "source_sentence", "target_sentence", "document"):
                    db.execute(f"DELETE FROM {table}")
                db.execute("DELETE FROM sqlite_sequence")
                db.commit()
                document_id = None

        if document_id is None:
            cur = db.execute(
                "INSERT INTO document (title, source_lang, target_lang) VALUES (?, ?, ?)",
                (DOC_TITLE, "原文", "译文"),
            )
            document_id = cur.lastrowid

        source_ids: list[int] = []
        for position, (text, _keys) in enumerate(SOURCES, start=1):
            cur = db.execute(
                "INSERT INTO source_sentence (document_id, position, text) VALUES (?, ?, ?)",
                (document_id, position, text),
            )
            source_ids.append(cur.lastrowid)

        target_ids_by_key_and_copy: dict[tuple[str, int], int] = {}
        key_copy_counter: dict[str, int] = {}
        target_id_by_order: list[int] = []
        for position, key in enumerate(TARGET_ORDER, start=1):
            copy_index = key_copy_counter.get(key, 0)
            key_copy_counter[key] = copy_index + 1
            cur = db.execute(
                "INSERT INTO target_sentence (document_id, position, text) VALUES (?, ?, ?)",
                (document_id, position, TRANSLATIONS[key]),
            )
            target_id = cur.lastrowid
            target_id_by_order.append(target_id)
            target_ids_by_key_and_copy[(key, copy_index)] = target_id

        # Pair each source with the *first* copy of its listed translation
        # key; S2's ["A"] therefore pairs with the second A row? We want S1
        # -> first A row and S2 -> second A row explicitly below.
        pairs: list[tuple[int, int]] = []
        for source_index, (_text, keys) in enumerate(SOURCES):
            for key in keys:
                # Default: first copy.  Special-case the shared-text fixture.
                copy = 0
                if source_index == 1 and key == "A":
                    copy = 1  # S2 -> duplicate A row
                if source_index == 3 and key == "B":
                    copy = 1  # S4 -> duplicate B row
                pairs.append(
                    (source_ids[source_index], target_ids_by_key_and_copy[(key, copy)])
                )
        for source_id, target_id in pairs:
            db.execute(
                "INSERT INTO pair (source_id, target_id) VALUES (?, ?)",
                (source_id, target_id),
            )
        db.commit()

        n_s = db.execute(
            "SELECT COUNT(*) AS c FROM source_sentence WHERE document_id=?", (document_id,)
        ).fetchone()["c"]
        n_t = db.execute(
            "SELECT COUNT(*) AS c FROM target_sentence WHERE document_id=?", (document_id,)
        ).fetchone()["c"]
        n_p = db.execute("SELECT COUNT(*) AS c FROM pair").fetchone()["c"]
        print(f"seeded document {document_id} at {db_path}: "
              f"{n_s} sources, {n_t} targets, {n_p} pairs")
        print("Teacher should tick source positions 1..8; expected max quiz = 5 questions; "
              "unused = positions 2, 4 (option conflict) and 8 (no pair).")
        return 0


if __name__ == "__main__":
    raise SystemExit(main("--force" in sys.argv[1:]))
