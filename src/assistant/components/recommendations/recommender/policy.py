"""Define editorial evidence rules and balance the daily newspaper."""

import random
from collections import deque
from assistant.components.recommendations.categories import RecommendationCategory
from assistant.components.recommendations.discovery.models import BREADTHS, PaperCandidate
from assistant.components.recommendations.evidence_reader.models import PaperEvidence


COLUMN_PURPOSES = {
    "Understanding Daily": "Teach a useful principle, theory, or technique. Explain how it works and use a concrete worked example or a practice lesson with conditions for use.",
    "Mainline Deep Read": "Start from a concrete current research question. Explain what the original method, derivation, or results contribute to it, including applicable assumptions or limits. State the actual reading scope.",
    "Frontier Radar": "Explain the credible new research signal and why it merits attention. Give the verified original date and distinguish observed support from source claims.",
    "Exceptional Event": "Explain the noteworthy public development, what the official record genuinely demonstrates, and why it merits attention. Attribute the available evidence to its original source.",
}


def has_substantive_evidence(evidence: PaperEvidence) -> bool:
    """Check reading depth, with verified full text as a fallback for older records."""
    depth = getattr(evidence, "evidence_depth", None)
    return depth == "substantive" or (depth is None and evidence.full_text)


def column_order(candidates: list[PaperCandidate], columns: list[RecommendationCategory]) -> list[PaperCandidate]:
    """Give each hinted column a turn while retaining the prior ordering within it."""
    queues = [deque(c for c in candidates if column in getattr(c, "column_hints", []))
              for column in columns]
    queues.append(deque(c for c in candidates if not set(columns).intersection(getattr(c, "column_hints", []))))
    ordered = []
    used = set()
    while any(queues):
        for queue in queues:
            while queue and queue[0].id in used:
                queue.popleft()
            if queue:
                candidate = queue.popleft()
                ordered.append(candidate)
                used.add(candidate.id)
    return ordered


def exploration_order(candidates: list[PaperCandidate], counts: dict[str, int],
                      weights: dict[str, float], seed: str) -> list[PaperCandidate]:
    """Order ranked candidates by coverage deficit with reproducible tie sampling.

    Args:
        candidates: Model-ranked metadata; order within each breadth is retained.
        counts: Actual historical publication counts, not assumed daily quotas.
        weights: Relative long-term target shares across breadths.
        seed: Edition identity for stable randomness during checkpoint replay.

    Returns:
        Reading order mixing broad exploration with the best core candidates.
    """
    queues = {breadth: [c for c in candidates if c.breadth == breadth] for breadth in BREADTHS}
    working = {breadth: counts.get(breadth, 0) for breadth in BREADTHS}
    total_weight = sum(max(0, weights.get(breadth, 0)) for breadth in BREADTHS)
    if total_weight <= 0:
        raise ValueError("Recommendation exploration weights must include a positive share")
    rng = random.Random(seed)
    result = []
    while any(queues.values()):
        available = [breadth for breadth in BREADTHS if queues[breadth]]
        rng.shuffle(available)
        total = sum(working.values()) + 1
        breadth = max(available, key=lambda b: max(0, weights.get(b, 0)) / total_weight * total - working[b])
        result.append(queues[breadth].pop(0))
        working[breadth] += 1
    return result
