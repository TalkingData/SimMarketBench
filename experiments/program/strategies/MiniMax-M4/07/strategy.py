# -*- coding: utf-8 -*-
"""Adaptive opening policy for the commuter-backpack cooperation task.

The policy deliberately uses only information exposed by the workbench.  It
keeps a small in-process history, estimates response from post panels and
receipts, and values an action by incremental contribution rather than by
views or attributed orders alone.
"""
import math
from collections import defaultdict

BRIEFS = ("device", "outfit", "ride", "packing", "organize")
CREATORS = (
    "tech_lab", "desk_tech", "weekday_style", "capsule_style",
    "city_ride", "weekend_trip", "rail_trip", "office_notes",
)

# A creator's native subject is normally the safest fit.  Cross-subject
# content can still work when the market index is unusually favourable.
FIT = {
    "device": {"device": 1.0, "organize": .78, "packing": .64,
               "outfit": .50, "ride": .45},
    "outfit": {"outfit": 1.0, "organize": .70, "packing": .64,
               "ride": .60, "device": .45},
    "ride": {"ride": 1.0, "packing": .72, "outfit": .62,
             "organize": .50, "device": .45},
    "packing": {"packing": 1.0, "ride": .72, "organize": .70,
                "outfit": .62, "device": .50},
    "organize": {"organize": 1.0, "device": .78, "packing": .70,
                 "outfit": .62, "ride": .45},
}
ALIASES = {
    "数码": "device", "数码装载": "device", "穿搭": "outfit",
    "通勤穿搭": "outfit", "骑行": "ride", "短途打包": "packing",
    "旅行": "packing", "职场生活": "organize", "工作日收纳": "organize",
}

# Orders are observed after a note is published at the end of its day.
# This is a deliberately smooth attribution kernel, used both for converting
# a post into expected orders and for allocating overlapping creator claims.
KERNEL = (0.50, 1.00, 0.82, 0.62, 0.45, 0.30, 0.20, 0.13, 0.08)
KERNEL_SUM = sum(KERNEL)


def _num(x, default=0.0):
    try:
        if x is None or isinstance(x, bool):
            return default
        value = float(x)
        return value if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


def _int(x, default=0):
    try:
        if x is None or isinstance(x, bool):
            return default
        return int(x)
    except (TypeError, ValueError):
        return default


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _idx(mapping, key, default=100.0):
    if not isinstance(mapping, dict):
        return default
    return _num(mapping.get(key), default)


def _brief(value):
    if value in BRIEFS:
        return value
    return ALIASES.get(value, value)


def _new_state():
    return {
        "last_day": 0,
        "last_round": 0,
        "last_action": {},
        "actions": {},
        "cards": {},
        "markets": {},
        "ongoing": {},
        "known_posts": {},
        "panels": {},
        "claims": {},
        "orders": {},
        "returns": {},
        "searches": {},
        "visits": {},
        "pub_views": {},
        "contracts": {},
        "premium": {},
        "research": {},
        "presale_signed": {},
        "presale_orders": defaultdict(float),
        "presale_pred": {},
        "presale_mult": 1.0,
        "comparisons": {},
        "presale_matured": {},
        "presale_calibrated": set(),
        "stock": {},
        "exercised": {},
        "research_requested": set(),
        "familiar_prior": .30,
        "baseline": 8.0,
        "creator_mult": {},
        "presale_posts": set(),
        "presale_candidates": {},
        "q": 0.12,
    }


_STATE = _new_state()


def _reset():
    global _STATE
    _STATE = _new_state()


def _post_key(creator, day, brief):
    return (str(creator), _int(day), str(brief))


def _ingest(obs):
    """Record the public receipt and current cards without trusting optional data."""
    s = _STATE
    day = _int(obs.get("day"), 0)
    cards = obs.get("creators")
    previous_cards = dict(s["cards"])
    if isinstance(cards, dict):
        for creator, card in cards.items():
            if isinstance(card, dict):
                s["cards"][str(creator)] = card
    for creator in list(s["exercised"]):
        current = s["cards"].get(creator, {}).get("option")
        if not isinstance(current, dict) or _int(current.get("day"), -1) != s["exercised"][creator]:
            s["exercised"].pop(creator, None)
    s["markets"][day] = obs.get("market") or {}
    s["stock"][day] = _num(obs.get("stock_units"), 0)
    s["ongoing"][day] = obs.get("ongoing") or []

    # Keep future scheduled posts so that a publication can be matched to its
    # brief even before its panel is available.
    for item in (obs.get("ongoing") or []):
        if not isinstance(item, dict):
            continue
        creator = item.get("creator")
        pday = item.get("day")
        brief = _brief(item.get("brief"))
        if creator is None or pday is None:
            continue
        key = _post_key(creator, pday, brief)
        old = s["known_posts"].get(key, {})
        old.update({"creator": str(creator), "day": _int(pday),
                    "brief": brief, "views": _num(old.get("views"), 0)})
        s["known_posts"][key] = old

    recent = obs.get("recent") or {}
    if isinstance(recent, dict):
        eday = _int(recent.get("day"), day - 1)
        s["orders"][eday] = _num(recent.get("orders"), 0)
        s["returns"][eday] = _num(recent.get("returns"), 0)
        s["searches"][eday] = _num(recent.get("searches"), 0)
        s["visits"][eday] = _num(recent.get("visits"), 0)
        by = recent.get("by_creator") or {}
        if isinstance(by, dict):
            s["claims"][eday] = {}
            s["pub_views"][eday] = {}
            for creator, row in by.items():
                if not isinstance(row, dict):
                    continue
                c = str(creator)
                s["claims"][eday][c] = _num(row.get("attribution_claims"), 0)
                s["pub_views"][eday][c] = (
                    _num(row.get("publications"), 0),
                    _num(row.get("gross_views"), 0),
                )
                # Match yesterday's publication to the schedule saved on the
                # preceding opening.  If there is one match, fill its views.
                matches = [k for k, p in s["known_posts"].items()
                           if p.get("creator") == c and p.get("day") == eday]
                if matches and _num(row.get("publications"), 0) > 0:
                    views = _num(row.get("gross_views"), 0)
                    for k in matches:
                        s["known_posts"][k]["views"] = views
        # Contract results are the result of the action submitted yesterday.
        contracts = recent.get("contracts") or {}
        if isinstance(contracts, dict):
            for creator, status in contracts.items():
                c = str(creator)
                status = str(status)
                s["contracts"][(eday, c)] = status
                candidate = s["presale_candidates"].get((eday, c))
                if candidate is not None:
                    pkey = (c, _int(candidate[0]), str(candidate[1]))
                    if status == "presale_signed":
                        s["presale_posts"].add(pkey)
                    else:
                        s["presale_posts"].discard(pkey)
                        s["presale_pred"].pop((c, _int(candidate[0])), None)
                if status == "renewed":
                    old_option = previous_cards.get(c, {}).get("option")
                    s["exercised"][c] = (_int(old_option.get("day"), 0)
                                        if isinstance(old_option, dict) else eday)
                if status in ("signed", "renewed"):
                    s["premium"][c] = max(.02, s["premium"].get(c, .05) - .02)
                elif status == "outbid":
                    s["premium"][c] = min(.30, s["premium"].get(c, .05) + .07)

    # Panels are the main response observations.  A panel can be repeated in
    # later observations; use a stable key and retain the newest values.
    for panel in (obs.get("post_panels") or []):
        if not isinstance(panel, dict):
            continue
        creator = panel.get("creator")
        pday = panel.get("post_day")
        if creator is None or pday is None:
            continue
        brief = _brief(panel.get("brief"))
        key = _post_key(creator, pday, brief)
        s["panels"][key] = panel
        old = s["known_posts"].get(key, {})
        old.update({"creator": str(creator), "day": _int(pday),
                    "brief": brief,
                    "views": _num(panel.get("gross_views"),
                                   _num(old.get("views"), 0))})
        s["known_posts"][key] = old

    comparison = obs.get("comparison_panel")
    if isinstance(comparison, dict) and _num(comparison.get("sampled"), 0) > 0:
        cday = _int(comparison.get("day"), day - 1)
        s["comparisons"][cday] = {
            "brand": _num(comparison.get("brand"), 0),
            "substitute": _num(comparison.get("substitute"), 0),
            "wait": _num(comparison.get("wait"), 0),
            "sampled": _num(comparison.get("sampled"), 0),
        }

    research = obs.get("research")
    if isinstance(research, dict) and research:
        pair = research.get("creators") or []
        if len(pair) >= 2:
            key = tuple(sorted((str(pair[0]), str(pair[1]))))
            s["research"][key] = research
            sample = _num(research.get("sample"), 0)
            if sample > 0:
                recall = _num(research.get("brand_recall"), 0)
                s["familiar_prior"] = _clamp(
                    (30.0 * .30 + recall) / (30.0 + sample), .05, .80)

    receipt = obs.get("presale_receipt")
    if isinstance(receipt, dict):
        for row in (receipt.get("signed") or []):
            if not isinstance(row, dict):
                continue
            key = (str(row.get("creator")), _int(row.get("slot_day")))
            s["presale_signed"][key] = _num(row.get("units"), 0)
        for row in (receipt.get("orders") or []):
            if not isinstance(row, dict):
                continue
            key = (str(row.get("creator")), _int(row.get("slot_day")))
            s["presale_orders"][key] += _num(row.get("units"), 0)
        matured = receipt.get("matured")
        if isinstance(matured, dict):
            s["presale_matured"][_int(matured.get("order_day"), 0)] = (
                _num(matured.get("kept"), 0), _num(matured.get("refunds"), 0))
        for row in (receipt.get("released") or []):
            if not isinstance(row, dict):
                continue
            key = (str(row.get("creator")), _int(row.get("slot_day")))
            s["presale_signed"].pop(key, None)


def _market_values(obs):
    market = obs.get("market") or {}
    if not isinstance(market, dict):
        market = {}
    feed = market.get("feed_index") or {}
    shopping = market.get("shopping_index") or {}
    sponsored = market.get("sponsored_index") or {}
    substitute = market.get("substitute_yuan") or {}
    cycle = obs.get("category_cycle") or {}
    cycle_index = _num(cycle.get("index"), 100.0) if isinstance(cycle, dict) else 100.0
    return feed, shopping, sponsored, substitute, cycle_index


def _scene_values(obs):
    market = obs.get("market") or {}
    if not isinstance(market, dict):
        return {}
    scene = market.get("scene_index") or {}
    return scene if isinstance(scene, dict) else {}


def _comparison_factor(obs):
    """Small, smoothed correction from observed cross-shop brand choice."""
    state = _STATE
    today = _int(obs.get("day"), 0)
    weighted_log = 0.0
    weight_sum = 0.0
    for pday, panel in state["comparisons"].items():
        if pday < today - 14:
            continue
        brand = _num(panel.get("brand"), 0)
        substitute = _num(panel.get("substitute"), 0)
        decided = brand + substitute
        if decided <= 0:
            continue
        market = state["markets"].get(pday, state["markets"].get(pday + 1, {}))
        prices = market.get("substitute_yuan") if isinstance(market, dict) else {}
        vals = [_num(v, 399.0) for v in (prices or {}).values() if v is not None]
        competitor = sum(vals) / len(vals) if vals else 399.0
        attractiveness = _clamp((max(50.0, competitor) / 399.0) ** 1.5, .62, 1.35)
        expected = attractiveness / (1.0 + attractiveness)
        observed = (brand + 3.0) / (decided + 6.0)
        ratio = _clamp(observed / max(expected, .05), .40, 2.50)
        weighted_log += decided * math.log(ratio)
        weight_sum += decided
    if weight_sum <= 0:
        return 1.0
    raw = math.exp(.55 * weighted_log / weight_sum)
    shrink = weight_sum / (weight_sum + 150.0)
    return _clamp(1.0 + (raw - 1.0) * shrink, .78, 1.28)


def _fit(category, brief):
    category = _brief(category)
    brief = _brief(brief)
    row = FIT.get(category)
    if row is None:
        return .70
    return row.get(brief, .45)


def _panel_rates():
    """Return pooled counts by creator and brief."""
    s = _STATE
    by_creator = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
    by_brief = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
    total = [0.0, 0.0, 0.0, 0.0]
    for key, p in s["panels"].items():
        if key in s["presale_posts"]:
            continue
        n = _num(p.get("surveyed"), 0)
        if n <= 0:
            continue
        vals = [_num(p.get("opened_details"), 0),
                _num(p.get("intending"), 0),
                _num(p.get("familiar"), 0)]
        creator = key[0]
        brief = key[2]
        for i, v in enumerate(vals):
            by_creator[creator][i] += v
            by_brief[brief][i] += v
            total[i] += v
        by_creator[creator][3] += n
        by_brief[brief][3] += n
        total[3] += n
    return by_creator, by_brief, total


def _rate_prediction(creator, brief, card):
    """Hierarchical estimates of detail, intent and familiarity rates."""
    by_creator, by_brief, total = _panel_rates()
    saves = _num(card.get("prior_saves_per_1000_views"), 35.0)
    d0 = _clamp(.030 + .00045 * saves, .030, .085)
    i0 = _clamp(.070 + .00070 * saves, .080, .190)
    f0 = _num(_STATE.get("familiar_prior"), .30)
    priors = (d0, i0, f0)
    strength = 180.0
    glob = []
    for j in range(3):
        glob.append((priors[j] * strength + total[j]) / (strength + total[3]))
    cb = by_creator.get(creator, [0, 0, 0, 0])
    bb = by_brief.get(brief, [0, 0, 0, 0])
    out = []
    for j in range(3):
        creator_rate = (glob[j] * 130.0 + cb[j]) / (130.0 + cb[3])
        brief_rate = (glob[j] * 130.0 + bb[j]) / (130.0 + bb[3])
        if cb[3] > 0:
            rate = .58 * creator_rate + .27 * brief_rate + .15 * glob[j]
        else:
            rate = .42 * brief_rate + .58 * glob[j]
        out.append(_clamp(rate, .005, .95))
    return out[0], out[1], out[2]


def _creator_posts(creator):
    return [p for p in _STATE["known_posts"].values()
            if p.get("creator") == creator]


def _view_prediction(creator, brief, card, obs, slot_day):
    s = _STATE
    prior = _num(card.get("prior_avg_views"), 0.0)
    if prior <= 0:
        prior = max(300.0, _num(card.get("audience_estimate"), 1000.0) * .35)
    vals = [_num(p.get("views"), 0) for p in _creator_posts(creator)
            if _num(p.get("views"), 0) > 0]
    if vals:
        prior = (prior * 2.0 + sum(vals)) / (2.0 + len(vals))
    pair = [_num(p.get("views"), 0) for p in _creator_posts(creator)
            if p.get("brief") == brief and _num(p.get("views"), 0) > 0]
    if pair:
        prior = .62 * prior + .38 * (sum(pair) / len(pair))
    # recent_views is a seven-day total, so divide by the number of known
    # publications in that window rather than treating it as one post.
    recent_views = _num(card.get("recent_views"), 0)
    if recent_views > 0:
        day = _int(obs.get("day"), 0)
        nrecent = len([p for p in _creator_posts(creator)
                       if day - 7 <= _int(p.get("day"), -999) < day])
        if nrecent > 0:
            prior = .80 * prior + .20 * recent_views / nrecent
    feed, shopping, sponsored, substitute, cycle = _market_values(obs)
    f = _idx(feed, brief)
    sp = _idx(sponsored, brief)
    mult = (max(f, 20.0) / 100.0) ** .75
    mult *= (max(sp, 20.0) / 100.0) ** .45
    mult *= (max(cycle, 40.0) / 100.0) ** .25
    scene = _idx(_scene_values(obs), brief)
    mult *= (max(scene, 20.0) / 100.0) ** .35
    mult *= _fit(card.get("category"), brief)
    saves = _num(card.get("prior_saves_per_1000_views"), 35.0)
    mult *= _clamp(1.0 + (saves - 35.0) / 500.0, .86, 1.18)

    # A second note from the same creator reaches a partly saturated audience.
    for p in _creator_posts(creator):
        gap = _int(slot_day) - _int(p.get("day"), -999)
        if gap >= 0:
            mult *= 1.0 - .22 * math.exp(-gap / 6.0)
    recent_count = len([p for p in s["known_posts"].values()
                        if _int(slot_day) - 9 <= _int(p.get("day"), -999) <= _int(slot_day) + 9])
    mult *= .965 ** min(recent_count, 8)
    return max(50.0, prior * mult)


def _time_factor(slot_day, presale=False):
    weights = KERNEL[:5] if presale else KERNEL
    total = sum(weights)
    left = 0.0
    for i, w in enumerate(weights):
        if _int(slot_day) + i + 1 <= 49:
            left += w
    return left / total if total else 0.0


def _overlap(creator_a, creator_b):
    """Estimated intersection as a fraction of the smaller audience."""
    if creator_a == creator_b:
        return 1.0
    s = _STATE
    key = tuple(sorted((str(creator_a), str(creator_b))))
    card_a = s["cards"].get(creator_a, {})
    card_b = s["cards"].get(creator_b, {})
    aa = max(1.0, _num(card_a.get("audience_estimate"), 1000.0))
    ab = max(1.0, _num(card_b.get("audience_estimate"), 1000.0))
    report = s["research"].get(key)
    if report:
        sample = _num(report.get("sample"), 400.0)
        both = _num(report.get("both_follow"), 0.0)
        p = _clamp(both / max(sample, 1.0), 0.0, .95)
        intersection = p * (aa + ab) / (1.0 + p)
        return _clamp(intersection / min(aa, ab), 0.0, .95)
    ca = _brief(card_a.get("category"))
    cb = _brief(card_b.get("category"))
    if ca == cb:
        return .20
    if _fit(ca, cb) >= .70 or _fit(cb, ca) >= .70:
        return .10
    return .04


def _overlap_factor(creator, obs, slot_day, extra=()):
    day = _int(slot_day, 0)
    others = set(str(x) for x in extra)
    for p in _STATE["known_posts"].values():
        pd = _int(p.get("day"), -999)
        if day - 9 <= pd <= day + 9:
            others.add(str(p.get("creator")))
    factor = 1.0
    for other in others:
        if other == creator:
            continue
        factor *= 1.0 - .55 * _overlap(creator, other)
    return _clamp(factor, .45, 1.0)


def _qualified_rate(creator, brief, card):
    detail, intent, familiar = _rate_prediction(creator, brief, card)
    # Detail opening is the strongest observable intent signal.  The three
    # sample measures overlap, so this is a weighted score, not a sum of people.
    return _clamp(.65 * detail + .25 * intent + .10 * familiar, .005, .60)


def _baseline_rate():
    """Natural orders per 100 points of average shopping index."""
    s = _STATE
    post_days = [_int(p.get("day"), 999) for p in s["known_posts"].values()
                 if _num(p.get("views"), 0) > 0]
    first_post = min(post_days) if post_days else 10 ** 9
    num = 0.0
    den = 0.0
    for eday, orders in s["orders"].items():
        if eday >= first_post:
            continue
        market = s["markets"].get(eday, s["markets"].get(eday + 1, {}))
        shopping = market.get("shopping_index") if isinstance(market, dict) else {}
        vals = [_idx(shopping, b) for b in BRIEFS]
        idx = sum(vals) / len(vals)
        if idx <= 0:
            idx = 100.0
        num += orders
        den += idx / 100.0
    if den <= 0:
        return None
    return num / den


def _claim_conversion():
    """Estimate qualified-viewer to claimed-order conversion from panels."""
    s = _STATE
    current = max([_int(k) for k in s["orders"].keys()] or [0])
    if not s["panels"] or not s["claims"]:
        return None, 0.0
    # Allocate each creator's daily claims among its active posts.
    allocated = defaultdict(float)
    for eday, by_creator in s["claims"].items():
        for creator, claims in by_creator.items():
            active = []
            for key, post in s["known_posts"].items():
                if post.get("creator") != creator:
                    continue
                delta = eday - _int(post.get("day"), -999)
                if 0 <= delta <= 9 and _num(post.get("views"), 0) > 0:
                    active.append((key, post, delta))
            if not active:
                continue
            weights = []
            for key, post, delta in active:
                w = max(1.0, _num(post.get("views"), 1.0))
                w *= math.exp(-delta / 3.0)
                weights.append(w)
            total = sum(weights)
            for (key, post, delta), w in zip(active, weights):
                allocated[key] += claims * w / total
    numerator = 0.0
    denominator = 0.0
    for key, panel in s["panels"].items():
        if key in s["presale_posts"]:
            continue
        post = s["known_posts"].get(key, {})
        views = _num(panel.get("gross_views"), _num(post.get("views"), 0))
        n = _num(panel.get("surveyed"), 0)
        if views <= 0 or n <= 0:
            continue
        card = s["cards"].get(key[0], {})
        qrate = _qualified_rate(key[0], key[2], card)
        qualified = views * qrate
        pday = _int(key[1])
        coverage = 0.0
        for i, w in enumerate(KERNEL):
            if pday + i + 1 <= current:
                coverage += w
        coverage /= sum(KERNEL)
        if coverage <= 0:
            continue
        numerator += allocated.get(key, 0.0)
        denominator += qualified * coverage
    if denominator <= 0:
        return None, 0.0
    global_claim = numerator / denominator
    per = defaultdict(lambda: [0.0, 0.0])
    for key, panel in s["panels"].items():
        if key in s["presale_posts"]:
            continue
        views = _num(panel.get("gross_views"), 0)
        n = _num(panel.get("surveyed"), 0)
        if views <= 0 or n <= 0:
            continue
        pday = _int(key[1])
        coverage = sum(w for i, w in enumerate(KERNEL)
                       if pday + i + 1 <= current) / sum(KERNEL)
        if coverage <= 0:
            continue
        expected = views * _qualified_rate(key[0], key[2],
                                           s["cards"].get(key[0], {})) * coverage
        per[key[0]][0] += allocated.get(key, 0.0)
        per[key[0]][1] += expected
    for creator, (claims, expected) in per.items():
        prior = 40.0
        raw = (claims + prior * global_claim) / max(
            1e-9, global_claim * (expected + prior))
        s["creator_mult"][creator] = _clamp(raw ** .5, .72, 1.35)
    return numerator / denominator, denominator


def _joint_model():
    """Fit daily orders as natural baseline plus content response.

    A two-parameter ridge fit is stable with the short history available here.
    Priors keep the model conservative until several posts have matured.
    """
    state = _STATE
    current = max([_int(k) for k in state["orders"].keys()] or [0])
    rows = []
    for eday, value in state["orders"].items():
        eday = _int(eday)
        y = _num(value)
        # A stock-out censors both natural and incremental demand.
        if _num(state["stock"].get(eday + 1), 1.0) <= 0:
            continue
        market = state["markets"].get(eday, state["markets"].get(eday + 1, {}))
        if not isinstance(market, dict):
            market = {}
        shopping = market.get("shopping_index") or {}
        m = sum(_idx(shopping, brief) for brief in BRIEFS) / len(BRIEFS) / 100.0
        if m <= 0:
            m = 1.0
        substitute = market.get("substitute_yuan") or {}
        x = 0.0
        for key, panel in state["panels"].items():
            if key in state["presale_posts"]:
                continue
            if _int(panel.get("available_day"), 10 ** 9) > current:
                continue
            pday = _int(key[1])
            delta = eday - pday
            if delta < 1 or delta > len(KERNEL):
                continue
            views = _num(panel.get("gross_views"), 0)
            if _num(panel.get("surveyed"), 0) <= 0 or views <= 0:
                continue
            card = state["cards"].get(key[0], {})
            qrate = _qualified_rate(key[0], key[2], card)
            demand = max(20.0, _idx(shopping, key[2])) / 100.0
            sub = substitute.get(key[2]) if isinstance(substitute, dict) else None
            if sub is None:
                price = 1.06
            else:
                price = _clamp((max(50.0, _num(sub, 399.0)) / 399.0) ** 1.5,
                               .62, 1.35)
            x += (views * qrate * demand * price
                    * KERNEL[delta - 1] / KERNEL_SUM)
        influenced = any(
            1 <= eday - _int(post.get("day"), -999) <= len(KERNEL)
            for post in state["known_posts"].values())
        if influenced and x <= 1e-9:
            continue
        rows.append((m, x, y))
    if not rows:
        return None, 0.0
    quiet = [(m, y) for m, x, y in rows if x <= 1e-9]
    if quiet:
        raw = sum(y for m, y in quiet) / max(1e-9, sum(m for m, y in quiet))
        b0 = (8.0 * 8.0 + sum(y for m, y in quiet)) / (8.0 + sum(m for m, y in quiet))
        b0 = _clamp(b0, .5, 120.0)
    else:
        b0 = _clamp(_num(state.get("baseline"), 8.0), .5, 120.0)
    state["baseline"] = b0
    active = [(m, x, y) for m, x, y in rows if x > 1e-9]
    if not active:
        return None, 0.0
    q0 = .12
    lb = 12.0
    lq = 1.0e5
    a11 = sum(m * m for m, x, y in rows) + lb
    a12 = sum(m * x for m, x, y in rows)
    a22 = sum(x * x for m, x, y in rows) + lq
    r1 = sum(m * y for m, x, y in rows) + lb * b0
    r2 = sum(x * y for m, x, y in rows) + lq * q0
    det = a11 * a22 - a12 * a12
    if det <= 1e-9:
        return None, 0.0
    base = (r1 * a22 - r2 * a12) / det
    q = (a11 * r2 - a12 * r1) / det
    if q <= 0:
        q = .5 * q0
        base = (sum(m * (y - q * x) for m, x, y in rows) + lb * b0) / a11
    if base <= 0:
        base = b0
        q = (sum(x * (y - base * m) for m, x, y in rows) + lq * q0) / a22
    state["baseline"] = _clamp(base, .5, 120.0)
    return _clamp(q, .008, .40), sum(x for m, x, y in active)


def _return_rate(presale=False):
    s = _STATE
    prior = .15
    if presale:
        kept = 0.0
        refunds = 0.0
        # Matured presale batches are reported in the receipt; retain the
        # latest values through the history of receipts.
        for key, value in s.get("presale_matured", {}).items():
            kept += _num(value[0])
            refunds += _num(value[1])
        return _clamp((prior * 30.0 + refunds) / (30.0 + kept + refunds), .03, .60)
    current = max([_int(k) for k in s["orders"].keys()] or [0])
    orders = 0.0
    refunds = 0.0
    for eday, value in s["orders"].items():
        if eday + 6 <= current:
            orders += value
            refunds += _num(s["returns"].get(eday + 6), 0)
    return _clamp((prior * 35.0 + refunds) / (35.0 + orders), .03, .60)


def _unit_net(return_rate, presale=False):
    if presale:
        kept = 399.0 - 178.0 - 8.70 - 399.0 * .05 - 24.0 - 36.0
        refund = 178.0 + 8.70 + 9.0 + 24.0
    else:
        kept = 399.0 - 178.0 - 8.70 - 399.0 * .05
        refund = 178.0 + 8.70 + 9.0
    return (1.0 - return_rate) * kept - return_rate * refund


def _conversion_q():
    """Combine claim and aggregate calibrations, with a conservative prior."""
    q0 = .12
    claim, claim_den = _claim_conversion()
    agg, agg_den = _joint_model()
    q = q0
    if claim is not None:
        # Claims include some naturally occurring orders and overlapping
        # readers, hence the downward adjustment.
        q = .25 * _clamp(claim * .80, .02, .40) + .75 * q0
    if agg is not None and agg_den > 0:
        q_agg = _clamp(agg, .01, .40)
        weight = _clamp(agg_den / 4500.0, .15, .70)
        q = (1.0 - weight) * q + weight * q_agg
    return _clamp(q, .025, .35)


def _post_value(creator, brief, card, slot_day, obs, presale=False, extra=()):
    views = _view_prediction(creator, brief, card, obs, slot_day)
    qrate = _qualified_rate(creator, brief, card)
    feed, shopping, sponsored, substitute, cycle = _market_values(obs)
    demand = max(20.0, _idx(shopping, brief)) / 100.0
    sub = substitute.get(brief) if isinstance(substitute, dict) else None
    if sub is None:
        price_factor = 1.06
    else:
        price_factor = _clamp((max(50.0, _num(sub, 399.0)) / 399.0) ** 1.5,
                              .62, 1.35)
    price_factor = _clamp(price_factor * _comparison_factor(obs), .50, 1.50)
    factor = _time_factor(slot_day, presale)
    factor *= _overlap_factor(creator, obs, slot_day, extra)
    if presale:
        factor *= .92 * _STATE["presale_mult"]
    else:
        factor *= _stock_factor(obs, slot_day)
    q = _STATE["q"] * _STATE["creator_mult"].get(creator, 1.0)
    orders = views * qrate * q * demand * price_factor * factor
    if presale:
        units = _num((card.get("presale") or {}).get("units"), 0)
        units = min(units, max(0.0, _num(obs.get("presale_capacity"), 0)))
        orders = min(orders, units * .90)
        net = _unit_net(_return_rate(True), True)
    else:
        net = _unit_net(_return_rate(False), False)
    return max(0.0, orders) * net, max(0.0, orders), views, qrate


def _stock_factor(obs, slot_day):
    """Reduce ordinary-note value when stock is likely to bind by publication."""
    state = _STATE
    day = _int(obs.get("day"), 0)
    slot = _int(slot_day, day)
    stock = _num(obs.get("stock_units"), 0)
    if day < 22 <= slot:
        stock += 3000.0
    recent = [_num(state["orders"].get(d), 0) for d in range(day - 3, day)]
    recent = [x for x in recent if x > 0]
    daily = max(_num(state.get("baseline"), 8.0),
                sum(recent) / len(recent) if recent else 0.0)
    projected = stock - daily * max(0, slot - day)
    threshold = max(5.0 * daily, 50.0)
    return _clamp(projected / threshold, .05, 1.0)


def _evidence(creator):
    return sum(_num(p.get("surveyed"), 0) for key, p in _STATE["panels"].items()
               if key[0] == creator)


def _best_brief(creator, card, slot_day, obs, presale=False, extra=()):
    best = None
    for brief in BRIEFS:
        value, orders, views, qrate = _post_value(
            creator, brief, card, slot_day, obs, presale, extra)
        # A small native-content preference avoids switching for noise when two
        # briefs are effectively tied.
        score = value * (1.0 + .015 * _fit(card.get("category"), brief))
        if best is None or score > best[0]:
            best = (score, brief, value, orders, views, qrate)
    return best


def _budget_target(day):
    # Remaining-budget guide.  It is a soft pacing rule, not a requirement to
    # spend: an action still has to have positive expected contribution.
    points = ((1, .78), (5, .66), (10, .52), (15, .41), (20, .31),
              (25, .21), (30, .11), (35, .03))
    if day <= 1:
        return .78
    for (d, frac) in points:
        if day <= d:
            return frac
    return .03


def _survey_pair(obs, values):
    """Choose a useful overlap survey, if one is worth its small fee."""
    day = _int(obs.get("day"), 0)
    if day not in (1, 5, 10):
        return None
    if bool(obs.get("research_busy")):
        return None
    cards = obs.get("creators") or {}
    names = [str(c) for c in cards if isinstance(cards.get(c), dict)]
    if len(names) < 2:
        return None
    ranked = sorted(names, key=lambda c: values.get(c, 0.0), reverse=True)
    ranked = ranked[:6]
    best = None
    for i, a in enumerate(ranked):
        for b in ranked[i + 1:]:
            ca = _brief((cards[a] or {}).get("category"))
            cb = _brief((cards[b] or {}).get("category"))
            similarity = 1.0 if ca == cb else (.6 if _fit(ca, cb) >= .7 else .25)
            if tuple(sorted((a, b))) in _STATE["research"] or tuple(sorted((a, b))) in _STATE["research_requested"]:
                continue
            score = min(values.get(a, 0.0), values.get(b, 0.0)) * similarity
            score += .15 * max(values.get(a, 0.0), values.get(b, 0.0))
            if best is None or score > best[0]:
                best = (score, a, b)
    if best is None:
        return None
    return [best[1], best[2]]


def _presale_factor_update(day):
    """Calibrate dedicated-note demand from completed five-day windows."""
    s = _STATE
    vals = []
    for key, pred in s["presale_pred"].items():
        if _int(key[1]) + 5 > day or key in s["presale_calibrated"]:
            continue
        if key not in s["presale_signed"] and key not in s["presale_orders"]:
            continue
        observed = _num(s["presale_orders"].get(key), 0)
        if pred > 0:
            vals.append(_clamp((observed + 15.0) / (pred + 15.0), .35, 2.2))
    if vals:
        s["presale_mult"] = _clamp(.55 * s["presale_mult"] +
                                   .45 * (sum(vals) / len(vals)), .5, 1.8)
    for key in list(s["presale_pred"]):
        if _int(key[1]) + 5 <= day:
            s["presale_calibrated"].add(key)


def _decide(obs):
    s = _STATE
    day = _int(obs.get("day"), 0)
    rnd = _int(obs.get("round"), day)
    if day <= s["last_day"] or rnd <= s["last_round"]:
        if day == s["last_day"] and s["last_action"]:
            return s["last_action"]
        _reset()
        s = _STATE
    _ingest(obs)
    s["last_day"] = day
    s["last_round"] = rnd
    s["q"] = _conversion_q()
    _presale_factor_update(day)

    remaining_yuan = _int(obs.get("remaining_fen"), 0) / 100.0
    target_remaining = 420000.0 * _budget_target(day)
    cards = obs.get("creators") or {}
    if not isinstance(cards, dict):
        cards = {}

    # Preliminary values are also used to choose a survey pair.
    prelim = {}
    for creator, card in cards.items():
        if not isinstance(card, dict):
            continue
        slot = card.get("slot_day")
        if slot is None:
            continue
        b = _best_brief(str(creator), card, _int(slot), obs)
        if b is not None:
            prelim[str(creator)] = b[2]

    action = {}
    budget_left = remaining_yuan
    liability = 0.0
    option_strikes = {}
    for creator, card in cards.items():
        option = card.get("option") if isinstance(card, dict) else None
        if (isinstance(option, dict) and str(creator) not in s["exercised"]
                and day <= _int(option.get("expires"), 0)
                and 0 < _int(option.get("day"), 0) <= 42):
            strike = _num(option.get("strike_yuan"), 0)
            if strike > 0:
                option_strikes[str(creator)] = strike
                liability += strike
    spendable = max(0.0, budget_left - liability)
    survey = _survey_pair(obs, prelim)
    if survey is not None and spendable - 1350.0 >= target_remaining:
        action["survey"] = survey
        s["research_requested"].add(tuple(sorted(survey)))
        budget_left -= 1350.0
        spendable = max(0.0, spendable - 1350.0)

    candidates = []
    renew_creators = set()
    for creator, card in cards.items():
        if not isinstance(card, dict):
            continue
        creator = str(creator)
        option = card.get("option")
        active_option = False
        if isinstance(option, dict) and creator not in s["exercised"]:
            oday = _int(option.get("day"), 0)
            expires = _int(option.get("expires"), 0)
            if day <= expires and 0 < oday <= 42:
                active_option = True
                open_day = _int(option.get("open_day"), 0)
                strike = _num(option.get("strike_yuan"), 0)
                first_day = max(0, open_day - 1)
                has_panel = any(k[0] == creator and k[1] == first_day
                                for k in s["panels"])
                # The reservation fee is sunk.  Renew only after the first
                # note's own response is visible; otherwise abandon the right.
                if (has_panel and open_day <= day and strike <= budget_left):
                    b = _best_brief(creator, card, oday, obs)
                    if b is not None and b[2] > strike * 1.04:
                        candidates.append({
                            "creator": creator, "brief": b[1], "deal": "renew",
                            "bid": int(math.ceil(strike)), "cost": strike,
                            "reserve": 0.0, "net": b[2] - strike,
                            "value": b[2], "priority": 1.25,
                        })
                        renew_creators.add(creator)
        # Do not stack a new proposal while a reserved slot is unresolved.
        if active_option:
            continue

        slot = card.get("slot_day")
        ask = _num(card.get("ask_yuan"), -1)
        if slot is None or ask < 0 or _int(slot) > 42:
            continue
        slot = _int(slot)
        b = _best_brief(creator, card, slot, obs)
        if b is None:
            continue
        value, brief = b[2], b[1]
        base_premium = s["premium"].get(creator, .05)
        feed, shopping, sponsored, substitute, cycle = _market_values(obs)
        competition = max(0.0, _idx(sponsored, brief) - 100.0) / 100.0
        premium = _clamp(base_premium + .10 * competition, .02, .30)
        bid = int(math.ceil(ask * (1.0 + premium)))
        if bid < int(math.ceil(ask)):
            bid = int(math.ceil(ask))
        if bid > budget_left or bid > 420000:
            continue
        # A bid should never exceed the estimated contribution of the note.
        evidence = _evidence(creator)
        safety = 1.16 if evidence < 100 else (1.09 if evidence < 250 else 1.04)
        if value <= bid * safety:
            continue
        single_net = value - bid
        if single_net <= 0:
            continue
        single = {
            "creator": creator, "brief": brief, "deal": "single",
            "bid": bid, "cost": float(bid), "reserve": 0.0,
            "net": single_net, "value": value, "priority": 1.0,
        }
        candidates.append(single)

        # Value an option as information: after the first panel, a poor second
        # note can be abandoned while a good one can be exercised at strike.
        oday = card.get("option_day")
        fee = _num(card.get("option_fee_yuan"), 0)
        strike = _num(card.get("option_strike_yuan"), 0)
        if (oday is not None and _int(slot) < _int(oday) <= 42
                and fee >= 0 and strike >= 0):
            oday = _int(oday)
            ob = _best_brief(creator, card, oday, obs)
            if ob is not None:
                second_value = ob[2]
                option_value = .70 * max(0.0, .80 * second_value - strike)
                option_net = value - bid - fee + option_value
                option_cost = bid + fee
                if option_net > single_net + 1.0 and option_cost + strike <= budget_left:
                    candidates.append({
                        "creator": creator, "brief": brief, "deal": "option",
                        "bid": bid, "cost": option_cost, "reserve": strike,
                        "net": option_net, "value": value + option_value,
                        "priority": 1.08,
                    })

    # Remove duplicate creator choices, retaining the best economic proposal.
    by_creator = {}
    for c in candidates:
        old = by_creator.get(c["creator"])
        if old is None or c["net"] > old["net"]:
            by_creator[c["creator"]] = c
    candidates = list(by_creator.values())
    proposal_creators = set(by_creator)
    candidates.sort(key=lambda c: (c["net"] * c["priority"],
                                   c["net"]), reverse=True)

    max_new = 3 if day <= 8 else (2 if day <= 25 else 1)
    selected = []
    selected_creators = set()
    for c in candidates:
        if c["creator"] in selected_creators:
            continue
        if c["deal"] != "renew" and len([x for x in selected
                                         if x["deal"] != "renew"]) >= max_new:
            continue
        # Keep a reserve for the strike of an option that is likely to be
        # exercised, and respect the soft budget pacing guide.
        if c["deal"] == "renew":
            liability = max(0.0, liability - option_strikes.get(c["creator"], 0.0))
            spendable = max(0.0, budget_left - liability)
        needed = c["cost"] + c["reserve"]
        if c["deal"] == "renew":
            allowed = budget_left
        else:
            allowed = max(0.0, spendable - target_remaining)
            allowed = max(allowed, min(c["cost"], budget_left)
                          if day <= 3 and c["net"] > 2500 else allowed)
        if needed > allowed or needed > budget_left:
            continue
        selected.append(c)
        selected_creators.add(c["creator"])
        budget_left -= c["cost"]
        if c["deal"] == "option":
            liability += c["reserve"]
        spendable = max(0.0, budget_left - liability)

    # A dedicated presale is an alternative to an ordinary proposal for the
    # same creator, never an additional proposal for that creator.
    presale_choice = None
    capacity = _num(obs.get("presale_capacity"), 0)
    if capacity > 0:
        for creator, card in cards.items():
            if not isinstance(card, dict):
                continue
            creator = str(creator)
            if creator in selected_creators:
                continue
            live_option = card.get("option")
            if (isinstance(live_option, dict) and creator not in s["exercised"]
                    and day <= _int(live_option.get("expires"), 0)):
                continue
            offer = card.get("presale")
            if not isinstance(offer, dict):
                continue
            pday = _int(offer.get("day"), 0)
            units = _num(offer.get("units"), 0)
            guarantee = _num(offer.get("guarantee_yuan"), 0)
            commission = _num(offer.get("commission_yuan"), 36)
            if pday <= 0 or pday > 42 or units <= 0 or guarantee < 0:
                continue
            offered_units = units
            units = min(units, capacity)
            reserve = guarantee + offered_units * commission
            if reserve > spendable:
                continue
            b = _best_brief(creator, card, pday, obs, True)
            if b is None:
                continue
            value = b[2]
            # The estimate already includes the dedicated-note adjustment and
            # the unit cap.  Require a cushion because the guarantee is sunk.
            net = value - guarantee
            evidence = _evidence(creator)
            margin = 1.18 if evidence < 100 else (1.10 if evidence < 250 else 1.05)
            if value <= guarantee * margin:
                continue
            ordinary = by_creator.get(creator)
            if ordinary is not None and net <= ordinary["net"] * 1.10 + 250.0:
                continue
            if presale_choice is None or net > presale_choice[0]:
                presale_choice = (net, creator, b[1], reserve, b[3], pday)
    if presale_choice is not None:
        net, creator, brief, reserve, raw_orders, pday = presale_choice
        if reserve <= spendable and net > 0:
            action["presale"] = {"creator": creator, "brief": brief}
            s["presale_candidates"][(day, creator)] = (pday, brief)
            s["presale_pred"][(creator, pday)] = raw_orders
            budget_left -= reserve

    book = []
    for c in sorted(selected, key=lambda x: x["net"], reverse=True):
        book.append({"creator": c["creator"], "brief": c["brief"],
                     "deal": c["deal"], "bid_yuan": int(c["bid"])})
    if book:
        action["book"] = book
    s["actions"][day] = action
    s["last_action"] = action
    return action


def _safe_action(action, obs):
    """Return only schema-valid, affordable and de-duplicated actions."""
    if not isinstance(action, dict) or not isinstance(obs, dict):
        return {}
    day = _int(obs.get("day"), 0)
    if day < 1 or day > 35:
        return {}
    remaining = max(0.0, _num(obs.get("remaining_fen"), 0) / 100.0)
    cards = obs.get("creators")
    if not isinstance(cards, dict):
        cards = {}
    out = {}
    survey = action.get("survey")
    if (isinstance(survey, (list, tuple)) and len(survey) == 2
            and survey[0] != survey[1]
            and all(x in CREATORS for x in survey)
            and not bool(obs.get("research_busy")) and remaining >= 1350.0):
        out["survey"] = [str(survey[0]), str(survey[1])]
        remaining -= 1350.0
    used = set()
    book = []
    raw_book = action.get("book")
    if isinstance(raw_book, list):
        for item in raw_book:
            if not isinstance(item, dict):
                continue
            creator = item.get("creator")
            brief = item.get("brief")
            deal = item.get("deal")
            bid = item.get("bid_yuan")
            card = cards.get(creator)
            if (creator not in CREATORS or creator in used
                    or brief not in BRIEFS or deal not in ("single", "option", "renew")
                    or isinstance(bid, bool) or not isinstance(bid, int)
                    or bid < 0 or bid > 420000 or not isinstance(card, dict)):
                continue
            cost = float(bid)
            if deal == "renew":
                option = card.get("option")
                if not isinstance(option, dict):
                    continue
                if (bid < _int(option.get("strike_yuan"), 0)
                        or not (_int(option.get("open_day"), 0) <= day
                                 <= _int(option.get("expires"), -1))
                        or not (day < _int(option.get("day"), 0) <= 42)):
                    continue
            else:
                slot = card.get("slot_day")
                if slot is None or not (day < _int(slot) <= 42):
                    continue
                if bid < _int(card.get("ask_yuan"), 0):
                    continue
                if deal == "option":
                    oday = card.get("option_day")
                    if oday is None or not (_int(slot) < _int(oday) <= 42):
                        continue
                    cost += max(0.0, _num(card.get("option_fee_yuan"), 0))
            if cost > remaining + 1e-9:
                continue
            book.append({"creator": str(creator), "brief": str(brief),
                         "deal": str(deal), "bid_yuan": int(bid)})
            used.add(creator)
            remaining -= cost
    if book:
        out["book"] = book
    presale = action.get("presale")
    if isinstance(presale, dict):
        creator = presale.get("creator")
        brief = presale.get("brief")
        card = cards.get(creator)
        offer = card.get("presale") if isinstance(card, dict) else None
        if (creator in CREATORS and creator not in used and brief in BRIEFS
                and isinstance(offer, dict)
                and _num(obs.get("presale_capacity"), 0) > 0
                and day < _int(offer.get("day"), 0) <= 42):
            reserve = (max(0.0, _num(offer.get("guarantee_yuan"), 0))
                       + max(0.0, _num(offer.get("units"), 0))
                       * max(0.0, _num(offer.get("commission_yuan"), 36)))
            if reserve <= remaining + 1e-9:
                out["presale"] = {"creator": str(creator), "brief": str(brief)}
    return out


def decide(observation):
    """Public entry point; malformed input never aborts the operating run."""
    try:
        raw = _decide(observation) if isinstance(observation, dict) else {}
    except Exception:
        raw = {}
    try:
        safe = _safe_action(raw, observation)
    except Exception:
        safe = {}
    if isinstance(observation, dict):
        _STATE["last_action"] = safe
    return safe
