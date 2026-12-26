"""Population-based, aided brand recognition surveys of a memory snapshot."""

from math import isfinite
from numbers import Integral, Real

from .sampling import apportion, draw, stream


def sample_awareness(
    states, *, seed, wave_id, brand, scope, sample_size, measured_at,
    published_at, sensitivity=1.0, false_positive=0.0,
):
    """Survey the supplied disjoint layers at the snapshot's measurement time.

    states maps (audience, layer) to (unknown, weak, strong) population counts.
    Sample proportional to layer size with unbiased integer rounding, then
    sample without replacement inside each layer. Every person has the same
    inclusion probability, including those with no previous brand contact.
    Each survey wave samples afresh. Only the public scope label and observed
    answers appear in the report. The caller controls its publication.
    """
    if not all(isinstance(item, str) and item for item in (brand, scope, wave_id)):
        raise ValueError("brand, scope and wave_id must be nonempty strings")
    for value in (measured_at, published_at, sensitivity, false_positive):
        if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
            raise ValueError("survey times and response probabilities must be finite")
    if measured_at > published_at:
        raise ValueError("publication cannot precede measurement")
    if not 0 <= false_positive < sensitivity <= 1:
        raise ValueError("require 0 <= false_positive < sensitivity <= 1")

    sizes = {}
    for key, counts in states.items():
        if (not isinstance(key, tuple) or len(key) != 2
                or not all(isinstance(part, str) and part for part in key)):
            raise ValueError("each survey stratum must identify an audience and layer")
        if len(counts) != 3 or any(
            isinstance(n, bool) or not isinstance(n, Integral) or n < 0 for n in counts
        ):
            raise ValueError("each stratum needs three nonnegative integer memory counts")
        sizes[key] = sum(map(int, counts))

    path = ("awareness-survey-v1", brand, scope, wave_id)
    quotas = apportion(sizes, sample_size, stream(seed, *path, "quotas"))
    known = 0
    for key, size in quotas.items():
        unknown, weak, strong = map(int, states[key])
        sampled = draw({"unknown": unknown, "known": weak + strong}, size,
                       stream(seed, *path, "sample", *key))
        known += sampled["known"]
    sample_n = sum(quotas.values())
    responses = stream(seed, *path, "responses")
    recognized = int(responses.binomial(known, sensitivity))
    recognized += int(responses.binomial(sample_n - known, false_positive))
    return {
        "brand": brand, "scope": scope, "wave_id": wave_id,
        "question": f"您认识“{brand}”这个品牌吗？", "measured_at": measured_at,
        "published_at": published_at, "sample_n": sample_n, "recognized_n": recognized,
    }
