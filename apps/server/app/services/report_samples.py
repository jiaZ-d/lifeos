"""Deterministic chronological examples from all authorized categories."""

MODEL_LIMIT = 40
LOCAL_PER_CATEGORY = 4


def spread(count: int, slots: int) -> set[int]:
    """One-based chronological positions, including both ends when possible."""
    if count <= slots:
        return set(range(1, count + 1))
    if slots == 1:
        return {1}
    return {1 + (count - 1) * i // (slots - 1) for i in range(slots)}


def model_positions(counts: dict[str, int]) -> dict[str, set[int]]:
    # Six primary categories fit at least two examples each. Give the next
    # slot to the category with the most entries per example, with stable ties.
    slots = {name: min(2, count) for name, count in sorted(counts.items()) if count}
    for _ in range(min(MODEL_LIMIT, sum(counts.values())) - sum(slots.values())):
        available = (key for key in slots if slots[key] < counts[key])
        next_key = max(available, key=lambda key: counts[key] / slots[key])
        slots[next_key] += 1
    return {key: spread(counts[key], size) for key, size in slots.items()}
