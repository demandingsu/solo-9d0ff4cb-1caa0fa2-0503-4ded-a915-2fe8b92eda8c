"""Maximum-size "choose the translation" quiz generator.

A teacher ticks at most ``MAX_STEMS`` source sentences on the handout page.
For every ticked stem the generated quiz needs one correct translation and
two distractors, all drawn from the *same* handout's target sentences.

Rules implemented here
---------------------

1. Target sentences with identical text are the same option.  An option
   text may be used at most once anywhere in the whole quiz (the same text
   can never appear in two questions, nor twice in one question).
2. A text is a correct option for a stem whenever at least one target
   sentence carrying that text is linked to the stem by a ``pair`` row.
   This matters when duplicate target texts exist: one paired copy makes the
   shared text correct even if another copy is unpaired.
3. The output is a maximum-cardinality set of questions: among the ticked
   stems we keep as many as the global uniqueness constraint allows.
   Ties between equal-size plans are resolved deterministically in handout
   order (earlier stems win).
4. Ticked stems that cannot be part of the optimal plan are returned with a
   Chinese reason so the teacher can see which original sentences were not
   used and why.

The feasibility of a chosen subset of stems is an exact capacitated flow
problem.  Network::

    source -> correct-slot(s)      cap 1  -> text node t (only if t is
                                              correct for s)
    source -> distractor-slot(s)   cap 2  -> text node t (only if t is not
                                              correct for s), each edge cap 1
    text node t -> sink            cap 1  (global one-use-per-text)

A subset is feasible exactly when the max flow equals ``3 * |subset|``.
Because the teacher may tick at most 8 stems, enumerating subsets in
decreasing size is cheap and gives the provably largest quiz.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

MAX_STEMS = 8

# Reason codes for ticked stems that do not end up in the quiz.
REASON_NO_PAIR = "no_pair"
REASON_TOO_FEW_DISTRACTORS = "too_few_distractors"
REASON_CONFLICT = "conflict"
REASON_NOT_SELECTED = "not_selected"


@dataclass(frozen=True)
class Stem:
    """A candidate question stem (one ticked source sentence)."""

    source_id: int
    position: int
    text: str
    # Distinct translation texts that are correct for this stem, in the
    # order of the first target sentence carrying them.
    correct_texts: tuple[str, ...] = ()


@dataclass
class GeneratedQuestion:
    uid: str
    source_id: int
    source_position: int
    stem: str
    correct_text: str
    options: list[dict[str, Any]] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "source_id": self.source_id,
            "source_position": self.source_position,
            "stem": self.stem,
            "options": list(self.options),
            "correct_option_uid": next(
                o["uid"] for o in self.options if o["correct"]
            ),
        }


@dataclass
class GenerationResult:
    questions: list[GeneratedQuestion]
    payload_questions: list[dict[str, Any]]
    used_source_ids: list[int]
    unused: list[dict[str, Any]]
    selected: list[dict[str, Any]]
    pool_distinct: int
    reason: str | None = None

    @property
    def question_count(self) -> int:
        return len(self.questions)


# --------------------------------------------------------------------------
# tiny max-flow (Edmonds-Karp is enough: total demand is at most 24 units)
# --------------------------------------------------------------------------


class _Edge:
    __slots__ = ("to", "rev", "cap", "init_cap")

    def __init__(self, to: int, rev: int, cap: int) -> None:
        self.to = to
        self.rev = rev
        self.cap = cap
        self.init_cap = cap


class _FlowNetwork:
    def __init__(self, n: int) -> None:
        self.graph: list[list[_Edge]] = [[] for _ in range(n)]

    def add_edge(self, fr: int, to: int, cap: int) -> _Edge:
        forward = _Edge(to, len(self.graph[to]), cap)
        backward = _Edge(fr, len(self.graph[fr]), 0)
        forward.rev = len(self.graph[to])
        backward.rev = len(self.graph[fr])
        self.graph[fr].append(forward)
        self.graph[to].append(backward)
        return forward

    def max_flow(self, source: int, sink: int) -> int:
        total = 0
        n = len(self.graph)
        while True:
            parent_node = [-1] * n
            parent_edge: list[_Edge | None] = [None] * n
            parent_node[source] = source
            queue = [source]
            head = 0
            while head < len(queue) and parent_node[sink] == -1:
                v = queue[head]
                head += 1
                for edge in self.graph[v]:
                    if edge.cap > 0 and parent_node[edge.to] == -1:
                        parent_node[edge.to] = v
                        parent_edge[edge.to] = edge
                        queue.append(edge.to)
            if parent_node[sink] == -1:
                return total
            # All capacities are small integers; push the bottleneck.
            push = 10**9
            v = sink
            while v != source:
                edge = parent_edge[v]
                assert edge is not None
                push = min(push, edge.cap)
                v = parent_node[v]
            v = sink
            while v != source:
                edge = parent_edge[v]
                assert edge is not None
                edge.cap -= push
                self.graph[v][edge.rev].cap += push
                v = parent_node[v]
            total += push


def _try_assign(
    subset: Sequence[Stem], pool_texts: Sequence[str]
) -> list[tuple[str, tuple[str, str]]] | None:
    """Assign one correct + two distinct distractors per stem.

    Returns ``[(correct_text, (d1, d2)), ...]`` aligned with ``subset``, or
    ``None`` when the global one-use-per-text constraint makes the subset
    infeasible.
    """
    k = len(subset)
    n_text = len(pool_texts)
    if n_text < 3 * k:
        # Quick necessary condition; the flow would reject it too.
        return None

    source = 0
    correct_node = [1 + 2 * r for r in range(k)]
    distractor_node = [1 + 2 * r + 1 for r in range(k)]
    text_node_base = 1 + 2 * k
    sink = text_node_base + n_text
    net = _FlowNetwork(sink + 1)

    # Each distinct text may be used at most once across the whole quiz.
    for p in range(n_text):
        net.add_edge(text_node_base + p, sink, 1)

    correct_edges: list[list[tuple[int, str, _Edge]]] = [[] for _ in range(k)]
    distractor_edges: list[list[tuple[int, str, _Edge]]] = [[] for _ in range(k)]

    for r, stem in enumerate(subset):
        net.add_edge(source, correct_node[r], 1)
        net.add_edge(source, distractor_node[r], 2)
        correct_set = set(stem.correct_texts)
        for p, text in enumerate(pool_texts):
            tnode = text_node_base + p
            if text in correct_set:
                edge = net.add_edge(correct_node[r], tnode, 1)
                correct_edges[r].append((p, text, edge))
            else:
                edge = net.add_edge(distractor_node[r], tnode, 1)
                distractor_edges[r].append((p, text, edge))

    flow = net.max_flow(source, sink)
    if flow != 3 * k:
        return None

    assignment: list[tuple[str, tuple[str, str]]] = []
    for r in range(k):
        chosen_correct = [
            text for _p, text, edge in correct_edges[r] if edge.init_cap - edge.cap == 1
        ]
        chosen_distractors = [
            text
            for _p, text, edge in distractor_edges[r]
            if edge.init_cap - edge.cap == 1
        ]
        if len(chosen_correct) != 1 or len(chosen_distractors) != 2:
            # Should be impossible after a full flow; stay defensive.
            return None
        assignment.append((chosen_correct[0], (chosen_distractors[0], chosen_distractors[1])))
    return assignment


# --------------------------------------------------------------------------
# diagnostics and public entry point
# --------------------------------------------------------------------------


def diagnose(stem: Stem, pool_texts: Sequence[str]) -> tuple[str, str]:
    """Return ``(reason_code, human_readable_reason)`` for one stem."""
    correct_set = set(stem.correct_texts)
    if not correct_set:
        return REASON_NO_PAIR, "该原文在讲义中没有任何对照译文，无法确定正确选项。"
    wrong = [text for text in pool_texts if text not in correct_set]
    if len(wrong) < 2:
        return (
            REASON_TOO_FEW_DISTRACTORS,
            f"讲义中不属于该句对照译文的不同译文只有 {len(wrong)} 条，"
            "凑不齐两条干扰项（每题至少需要 2 条不同干扰译文）。",
        )
    return (
        REASON_CONFLICT,
        "与其他题目争抢同一译文选项；在“相同文字算同一选项、整套只出现一次”"
        "的约束下，题数最多的方案没有纳入该句。",
    )


def _zero_reason(stems: Sequence[Stem], codes: Sequence[str]) -> str:
    n = len(stems)
    n_no_pair = sum(code == REASON_NO_PAIR for code in codes)
    n_few = sum(code == REASON_TOO_FEW_DISTRACTORS for code in codes)
    parts: list[str] = []
    if n_no_pair:
        parts.append(f"{n_no_pair} 句原文没有对照译文")
    if n_few:
        parts.append(f"{n_few} 句原文可用的不同干扰译文不足两条")
    if not parts:
        parts.append("勾选的句子无法在选项不重复的约束下组成题目")
    return (
        f"一道题也出不了：勾选的 {n} 句原文中，"
        + "，".join(parts)
        + "。请先在讲义中补充原文/译文或对照关系，再重新生成。"
    )


def generate_quiz(
    stems: Sequence[Stem],
    pool_texts: Iterable[str],
    rng: random.Random | None = None,
    title: str = "随堂练习：选译文",
) -> GenerationResult:
    """Build the largest possible quiz from ``stems``.

    ``pool_texts`` is every distinct target-sentence text in the handout, in
    first-appearance order (duplicates may be passed; they are collapsed).
    """
    stems = list(stems)
    pool = list(dict.fromkeys(text for text in pool_texts if text is not None and text != ""))
    rng = rng or random.Random()

    selected_meta = [
        {"source_id": s.source_id, "position": s.position, "text": s.text}
        for s in stems
    ]

    if not stems:
        return GenerationResult(
            questions=[],
            payload_questions=[],
            used_source_ids=[],
            unused=[],
            selected=selected_meta,
            pool_distinct=len(pool),
            reason="请至少勾选 1 句原文。",
        )
    if len(stems) > MAX_STEMS:
        raise ValueError(f"at most {MAX_STEMS} source sentences may be selected")

    diagnostics = [diagnose(s, pool) for s in stems]

    chosen_combo: tuple[int, ...] | None = None
    assignment: list[tuple[str, tuple[str, str]]] | None = None

    # Largest cardinality first; combinations() yields lexicographic order,
    # so among equal-size plans the one keeping earlier stems wins.
    for k in range(min(len(stems), MAX_STEMS), 0, -1):
        for combo in itertools.combinations(range(len(stems)), k):
            subset = [stems[i] for i in combo]
            found = _try_assign(subset, pool)
            if found is not None:
                chosen_combo = combo
                assignment = found
                break
        if chosen_combo is not None:
            break

    if chosen_combo is None or assignment is None:
        unused = [
            {
                "source_id": stems[i].source_id,
                "position": stems[i].position,
                "text": stems[i].text,
                "code": diagnostics[i][0],
                "reason": diagnostics[i][1],
            }
            for i in range(len(stems))
        ]
        codes = [code for code, _msg in diagnostics]
        return GenerationResult(
            questions=[],
            payload_questions=[],
            used_source_ids=[],
            unused=unused,
            selected=selected_meta,
            pool_distinct=len(pool),
            reason=_zero_reason(stems, codes),
        )

    questions: list[GeneratedQuestion] = []
    used_ids: list[int] = []
    used_set = set(chosen_combo)
    for local_r, global_i in enumerate(chosen_combo):
        stem = stems[global_i]
        correct_text, distractors = assignment[local_r]
        q_index = len(questions) + 1
        uid = f"q{q_index}"
        option_texts = [correct_text, distractors[0], distractors[1]]
        # Shuffle the display order; the answer key travels with the snapshot.
        rng.shuffle(option_texts)
        options = []
        for oi, text in enumerate(option_texts):
            options.append(
                {
                    "uid": f"{uid}-o{oi}",
                    "text": text,
                    "correct": text == correct_text,
                }
            )
        question = GeneratedQuestion(
            uid=uid,
            source_id=stem.source_id,
            source_position=stem.position,
            stem=stem.text,
            correct_text=correct_text,
            options=options,
        )
        questions.append(question)
        used_ids.append(stem.source_id)

    unused = [
        {
            "source_id": stems[i].source_id,
            "position": stems[i].position,
            "text": stems[i].text,
            "code": diagnostics[i][0] if i not in used_set else REASON_NOT_SELECTED,
            "reason": diagnostics[i][1]
            if i not in used_set
            else "",
        }
        for i in range(len(stems))
        if i not in used_set
    ]

    payload_questions = [q.to_payload() for q in questions]
    return GenerationResult(
        questions=questions,
        payload_questions=payload_questions,
        used_source_ids=used_ids,
        unused=unused,
        selected=selected_meta,
        pool_distinct=len(pool),
        reason=None,
    )


def grade_answer(payload_question: dict[str, Any], chosen_option_uid: str) -> bool:
    """Grade one snapshot question against a submitted option uid."""
    for option in payload_question.get("options", []):
        if option.get("uid") == chosen_option_uid:
            return bool(option.get("correct"))
    return False
