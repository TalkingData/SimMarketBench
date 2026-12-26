"""Second-hand phone recycling strategy.

Standard-library only.  Entry point: decide(observation) -> Action dict.
"""

KEYS = ("desk1", "desk2", "visit1", "visit2", "mail1", "mail2")
HANDOVER = (12, 12, 32, 32, 20, 20)
INSPECT = 15
CLEAR = 14
RETURN = 18
CHECK_COST = 9
SERVICE_RATE = 0.015


def _i(x, default=0):
    try:
        v = int(x)
        return v if v >= 0 else 0
    except Exception:
        return default


def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        # Never return an invalid action if unexpected input appears.
        return {}


def _decide(obs):
    r = _i(obs.get("round"), 1)
    rounds = _i(obs.get("rounds"), 28)
    cash = _i(obs.get("available_yuan"), 0)

    inspection = [_i(x) for x in (obs.get("inspection_slots") or [0, 0, 0])]
    while len(inspection) < 3:
        inspection.append(0)

    wholesale = obs.get("wholesale") or [[0, 0, 0], [0, 0, 0]]
    channels = obs.get("channels") or {}
    receipt = obs.get("receipt") or {}

    # Receipt fields are top-level in the schema.  First day's receipt is {}.
    panel = receipt.get("panel") or [[0] * 15 for _ in range(6)]
    flow = receipt.get("flow") or [[0] * 13 for _ in range(6)]

    contacts = [0] * 6
    for i in range(6):
        p = panel[i] if i < len(panel) and isinstance(panel[i], list) else []
        contacts[i] = _i(p[1]) if len(p) > 1 else 0

    def wholesale_values(i):
        row = wholesale[i % 2] if (i % 2) < len(wholesale) else []
        return [_i(row[j]) if j < len(row) else 0 for j in range(3)]

    def quote_for(i, group):
        """Return [base, A premium, B premium].

        group: 0 direct, 1 clear report, 2 review report, 3 missing info.
        A phone owner prefers the highest payout.  We therefore bid just
        above the highest peer quote when that bid is still below our
        profitable cap; otherwise we bid the cap.  If no peer quote exists,
        we bid the cap.
        """
        ch = channels.get(KEYS[i]) or {}
        peers = ch.get("peer_yuan") or []
        w = wholesale_values(i)

        # Expected resale realization relative to the wholesale reference.
        # Direct and clean-report leads normally sell in days 1-2; review and
        # missing leads carry more risk and closing-contract haircut risk.
        if group == 0:
            factor = 1.00
        elif group == 1:
            factor = 1.00
        elif group == 2:
            factor = 0.65
        else:
            factor = 0.65
        resale = [int(w[j] * factor) for j in range(3)]

        # Highest peer payout for each grade.
        peer = [0, 0, 0]
        for j in range(3):
            vals = []
            for prow in peers:
                if isinstance(prow, list) and j < len(prow):
                    vals.append(_i(prow[j]))
            if vals:
                peer[j] = max(vals)

        # Per-unit economics.  The 18 yuan return fee is not added here; it
        # only applies to failed inspections, while the purchase case pays
        # clearance/shipping of 14.  A 15 yuan reserve covers acquisition and
        # failed-inspection overhead, and we require at least a small margin.
        logistics = HANDOVER[i] + INSPECT + CLEAR
        reserve = 2
        cap = []
        for j in range(3):
            # Round the downstream service fee up to a whole yuan; the actual
            # charge is rounded to cents per batch, so this is conservative.
            fee = int(resale[j] * SERVICE_RATE + 0.999)
            margin = max(1, int(resale[j] * 0.01))
            cap.append(max(0, resale[j] - logistics - fee - reserve - margin))

        totals = []
        for j in range(3):
            if peer[j] > 0:
                # Be the highest bidder by one yuan if it remains profitable.
                totals.append(min(cap[j], peer[j] + 1))
            else:
                totals.append(cap[j])

        # Keep grade totals monotone A >= B >= C.
        totals = [max(0, int(x)) for x in totals]
        totals[0] = max(totals[0], totals[1], totals[2])
        totals[1] = max(totals[1], totals[2])
        base = totals[2]
        return [base, totals[0] - base, totals[1] - base]

    # ---------- precheck requests --------------------------------------
    # Prechecks cost 9 yuan per completed report and remove those leads from
    # same-day direct quoting.  Use a moderate share (about 25%) of estimated
    # fresh contacts, never more than 600 reports/day, and none on day 28.
    checks = [0] * 6
    if cash > 0 and r < rounds:
        est = [0] * 6
        for i, k in enumerate(KEYS):
            ch = channels.get(k) or {}
            pos = _i(ch.get("positions"))
            if contacts[i] > 0:
                e = contacts[i]
            elif r <= 1:
                e = pos * 3 + 5
            else:
                e = max(5, pos * 2)
            est[i] = max(0, e)
            c = est[i] * 25 // 100
            if c < 5 and est[i] >= 5:
                c = 5
            checks[i] = min(100, c)

        total_checks = sum(checks)
        if total_checks > 600:
            scaled = [c * 600 // total_checks for c in checks]
            rem = 600 - sum(scaled)
            for i in range(6):
                if rem <= 0:
                    break
                scaled[i] += 1
                rem -= 1
            checks = scaled

    # ---------- promotion budgets --------------------------------------
    # Budget is only an authorization cap; actual charge is per obtained
    # position.  Buying all available positions is worthwhile when phone
    # margins are positive.  Keep total promotion at most 20% of cash so that
    # appointment freezing always retains working capital.
    max_promo = [0] * 6
    for i, k in enumerate(KEYS):
        ch = channels.get(k) or {}
        c = _i(ch.get("contact_yuan"))
        pos = _i(ch.get("positions"))
        max_promo[i] = c * pos

    promo_cap = cash * 20 // 100
    total_max = sum(max_promo)
    if total_max <= promo_cap:
        promo = list(max_promo)
    elif total_max > 0:
        promo = [promo_cap * max_promo[i] // total_max for i in range(6)]
        # Keep budgets in whole positions where possible.
        for i, k in enumerate(KEYS):
            c = _i((channels.get(k) or {}).get("contact_yuan"))
            if c > 0:
                promo[i] = (promo[i] // c) * c
    else:
        promo = [0] * 6

    # Final authorization guard: promotion + requested checks*9 <= cash.
    total_plan = sum(promo) + sum(checks) * CHECK_COST
    if total_plan > cash:
        over = total_plan - cash
        for i in range(6):
            cut = min(promo[i], over)
            promo[i] -= cut
            over -= cut
            if over <= 0:
                break
        while over > 0:
            cut_any = False
            for i in range(5, -1, -1):
                if checks[i] > 0:
                    checks[i] -= 1
                    over -= CHECK_COST
                    cut_any = True
                    if over <= 0:
                        break
            if not cut_any:
                break

    action = {}
    for i, k in enumerate(KEYS):
        direct = quote_for(i, 0)
        clear = quote_for(i, 1)
        review = quote_for(i, 2)
        missing = quote_for(i, 3)

        ins = {}
        if promo[i] > 0:
            ins["budget"] = int(promo[i])
        if checks[i] > 0 and r < rounds:
            ins["checks"] = int(checks[i])

        def set_quote(name, q):
            if q == [0, 0, 0]:
                ins[name] = None
            else:
                ins[name] = [int(q[0]), int(q[1]), int(q[2])]

        set_quote("direct", direct)
        set_quote("clear", clear)
        set_quote("review", review)
        set_quote("missing", missing)
        # No explicit limit: the platform's shared inspection-slot and cash
        # authorization checks already stop excess appointments.  Every quote
        # we issue is designed to be profitable, so maximizing accepted volume
        # is desirable.
        action[k] = ins

    return action
