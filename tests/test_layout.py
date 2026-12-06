import itertools
import random

import pytest

import layout


def brute_force(n, m, edges):
    """Enumerate every safe-boundary chain and return the maximum row count."""
    def safe(k, t):
        return all(
            not ((i < k and j >= t) or (i >= k and j < t)) for i, j in edges
        )

    safe_points = [
        (k, t) for k in range(n + 1) for t in range(m + 1) if safe(k, t)
    ]
    best = 0
    for length in range(1, len(safe_points) + 1):
        found = False
        for chain in itertools.combinations(sorted(safe_points), length):
            if chain[0] != (0, 0) or chain[-1] != (n, m):
                continue
            if all(
                (a[0] <= b[0] and a[1] <= b[1]) and a != b
                for a, b in zip(chain, chain[1:])
            ):
                found = True
                best = max(best, length - 1)
        if not found and best:
            break
    return best


def validate(n, m, edges, result):
    rows = [row for page in result["pages"] for row in page["rows"]]
    source_seen = []
    target_seen = []
    for sources, targets in rows:
        assert sources == list(range(sources[0], sources[-1] + 1)) if sources else True
        assert targets == list(range(targets[0], targets[-1] + 1)) if targets else True
        source_seen.extend(sources)
        target_seen.extend(targets)
    assert source_seen == list(range(n))
    assert target_seen == list(range(m))
    row_edges = []
    for sources, targets in rows:
        for i, j in edges:
            if i in sources or j in targets:
                assert i in sources and j in targets
                row_edges.append((i, j))
    assert sorted(row_edges) == sorted(edges)


@pytest.mark.parametrize("seed", range(30))
def test_dp_matches_brute_force(seed):
    rng = random.Random(seed)
    n = rng.randint(0, 4)
    m = rng.randint(0, 4)
    candidates = [(i, j) for i in range(n) for j in range(m)]
    rng.shuffle(candidates)
    edges = candidates[: rng.randint(0, len(candidates))]
    result = layout.compute_layout(n, m, edges)
    validate(n, m, edges, result)
    assert result["row_count"] == brute_force(n, m, edges)


def test_empty_columns():
    assert layout.compute_layout(0, 0, [])["row_count"] == 0
    result = layout.compute_layout(3, 0, [])
    assert result["row_count"] == 3
    assert result["pages"][0]["rows"] == [([0], []), ([1], []), ([2], [])]


def test_one_to_many_stays_together():
    result = layout.compute_layout(2, 3, [(0, 0), (0, 1), (1, 2)])
    assert result["pages"][0]["rows"] == [([0], [0, 1]), ([1], [2])]


def test_crossing_pairs_share_row():
    result = layout.compute_layout(2, 2, [(0, 1), (1, 0)])
    assert result["row_count"] == 1


def test_breaks_split_pages():
    result = layout.compute_layout(
        4, 4, [(i, i) for i in range(4)], [{"id": 1, "k": 2, "t": 2}]
    )
    assert [len(p["rows"]) for p in result["pages"]] == [2, 2]


def test_break_rejected_when_crossed():
    with pytest.raises(layout.LayoutError):
        layout.compute_layout(3, 3, [(1, 2)], [{"id": 1, "k": 2, "t": 2}])


def test_crossing_breaks_reports_each_once():
    crossed = layout.crossing_breaks(
        [(0, 0), (1, 2)], [{"id": 1, "k": 1, "t": 1}, {"id": 2, "k": 2, "t": 2}]
    )
    assert [b["id"] for b in crossed] == [2]
