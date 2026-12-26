"""Adaptive procurement strategy for the 28-day used-phone market.

Only the Python standard library is used.  Prices are built as total payouts
first and converted to the required (C price, A increment, B increment)
representation afterwards.  This keeps every grade economically sensible.
"""

KEYS = ("desk1", "desk2", "visit1", "visit2", "mail1", "mail2")
HANDOVER = (12, 12, 32, 32, 20, 20)
MODEL = (0, 1, 0, 1, 0, 1)


class Strategy:
    def __init__(self):
        self.reset()

    def reset(self):
        self.bias = [1.0] * 6       # 0 = lower peer, 1 = higher peer
        self.value_frac = [0.915] * 6
        self.extra = [0.0] * 6
        self.peer_scale = [1.0] * 6
        self.conversion = [0.16] * 6
        self.grade_mix = [[0.22, 0.48, 0.30] for _ in range(6)]
        self.promo_scale = [0.72] * 6
        self.check_scale = [0.30] * 6
        self.last_limit = [0] * 6
        self.last_contacts = [0] * 6
        self.last_positions = [0] * 6
        self.last_quotes = [None] * 6
        self.weight = [1.0] * 6
        self.previous_day = 0

    @staticmethod
    def _int(x, default=0):
        # Booleans are deliberately not propagated into monetary decisions.
        if isinstance(x, int) and not isinstance(x, bool):
            return x
        return default

    def learn(self, receipt):
        """Update cautious EWMA-style controls from the preceding receipt."""
        panel = receipt.get("panel") or []
        flow = receipt.get("flow") or []
        if len(flow) == 6:
            for i, f in enumerate(flow):
                if isinstance(f, list) and len(f) >= 3 and sum(f[:3]) >= 5:
                    n = float(sum(f[:3]))
                    for g in range(3):
                        self.grade_mix[i][g] = 0.75 * self.grade_mix[i][g] + 0.25 * f[g] / n
        if len(panel) != 6:
            return
        for i, p in enumerate(panel):
            if not isinstance(p, list) or len(p) < 15:
                continue
            positions, contacts = p[0], p[1]
            applications, accepted = p[4], p[11]
            rejected = p[12] + p[13] + p[14]
            self.last_positions[i] = positions
            self.last_contacts[i] = contacts
            if contacts > 0:
                observed_conversion = min(0.85, accepted / float(contacts))
                self.conversion[i] = 0.70 * self.conversion[i] + 0.30 * observed_conversion
            # Recent demand determines both fair capacity allocation and checks.
            self.weight[i] = max(1.0, 0.55 * self.weight[i] +
                                 0.45 * (contacts + 2 * applications + 1))
            old_limit = self.last_limit[i]
            congested = rejected > 0 or (old_limit > 0 and accepted >= 0.92 * old_limit)
            if congested:
                # If capacity, rather than demand, is binding, buying the lead at
                # the highest peer price is unnecessary and promotion is wasted.
                self.bias[i] = max(0.0, self.bias[i] - 0.10)
                self.extra[i] = max(0.0, self.extra[i] - 0.01)
                self.value_frac[i] = max(0.875, self.value_frac[i] - 0.006)
                self.peer_scale[i] = max(0.92, self.peer_scale[i] * 0.994)
                self.promo_scale[i] = max(0.12, self.promo_scale[i] * 0.76)
            elif contacts > 0:
                if applications == 0:
                    self.value_frac[i] = min(0.965, self.value_frac[i] + 0.012)
                    self.extra[i] = min(0.035, self.extra[i] + 0.007)
                    self.peer_scale[i] = min(1.08, self.peer_scale[i] * 1.010)
                    self.promo_scale[i] = max(0.15, self.promo_scale[i] * 0.94)
                elif accepted > 0:
                    self.extra[i] = max(0.0, self.extra[i] - 0.003)
                    self.promo_scale[i] = min(1.0, self.promo_scale[i] * 1.055)
                    # Slowly restore competitiveness after a quiet period.
                    self.bias[i] = min(1.0, self.bias[i] + 0.025)
                if applications < max(1, contacts // 30):
                    self.promo_scale[i] = max(0.12, self.promo_scale[i] * 0.90)
            else:
                self.promo_scale[i] = min(1.0, self.promo_scale[i] * 1.04)

            # Reports which remain contactable are a useful source of demand.
            reports = sum(p[5:8])
            reachable = sum(p[8:11])
            if reports >= 8:
                if reachable < 0.35 * reports:
                    self.check_scale[i] = max(0.12, self.check_scale[i] - 0.04)
                elif reachable > 0.60 * reports:
                    self.check_scale[i] = min(0.42, self.check_scale[i] + 0.015)

    def schedule(self, i, channel, wholesale, group):
        """Return a three-integer price table, or None for no usable quote."""
        peers = channel.get("peer_yuan") or []
        if len(peers) < 2:
            return None
        try:
            low = [min(int(peers[k][g]) for k in (0, 1)) for g in range(3)]
            high = [max(int(peers[k][g]) for k in (0, 1)) for g in range(3)]
            whole = [int(x) for x in wholesale]
        except (TypeError, ValueError, IndexError):
            return None
        b = self.bias[i]
        frac = self.value_frac[i]
        premium = self.extra[i]
        multiplier = 1.0
        if group == 1:       # no anomaly: slightly more valuable and reliable
            frac = min(0.97, frac + 0.018)
            premium += 0.004
        elif group == 2:     # needs review: protect against extra resale discount
            frac = max(0.78, frac - 0.075)
            multiplier = 0.965
            premium = 0.0
        elif group == 3:     # incomplete documents
            frac = max(0.82, frac - 0.022)
            multiplier = 0.985
            premium *= 0.5

        # Acquisition costs besides the owner payment.  The value fraction also
        # reserves the 1.5% downstream fee and a normal-sale profit margin.
        fees = HANDOVER[i] + 15 + 14 + 5
        totals = []
        for g in range(3):
            peer_price = (low[g] + b * (high[g] - low[g])) * self.peer_scale[i]
            peer_price = peer_price * (1.0 + premium) + 1.0
            peer_price *= multiplier
            cap = whole[g] * frac - fees
            value = int(min(peer_price, cap))
            totals.append(max(0, value))
        # A >= B >= C avoids strange confirmations and nonsensical increments.
        totals[1] = max(totals[1], totals[2])
        totals[0] = max(totals[0], totals[1])
        # Enforce caps again if monotonicity raised a lower-grade total.
        if totals[0] <= 0 or max(whole) <= 0:
            return None
        base = totals[2]
        ans = [int(base), int(totals[0] - base), int(totals[1] - base)]
        return ans if max(ans) > 0 else None

    def allocate(self, total, weights):
        """Integer largest-remainder allocation; every result is nonnegative."""
        total = max(0, int(total))
        sw = sum(max(0.01, w) for w in weights)
        raw = [total * max(0.01, w) / sw for w in weights]
        out = [int(x) for x in raw]
        left = total - sum(out)
        order = sorted(range(6), key=lambda i: raw[i] - out[i], reverse=True)
        for i in order[:left]:
            out[i] += 1
        return out

    def decide(self, obs):
        day = self._int(obs.get("round"), 1)
        if day == 1 and self.previous_day != 0:
            self.reset()
        self.previous_day = day
        receipt = obs.get("receipt") or {}
        if receipt:
            self.learn(receipt)

        available = max(0, self._int(obs.get("available_yuan")))
        channels = obs.get("channels") or {}
        wholesale = obs.get("wholesale") or [[0, 0, 0], [0, 0, 0]]
        slots = obs.get("inspection_slots") or [0, 0, 0]
        while len(slots) < 3:
            slots = list(slots) + [0]

        # Prechecks: enough to learn and create a next-day pipeline, but never
        # delay every new lead.  Day 28 has no new report allocation.
        checks = [0] * 6
        if day < 28:
            for i in range(6):
                if self.last_contacts[i] > 0:
                    checks[i] = max(8, int(self.last_contacts[i] * self.check_scale[i]))
                else:
                    checks[i] = 40
                checks[i] = min(100, checks[i])
            # Never request more than the shared daily laboratory capacity.
            while sum(checks) > 600:
                j = max(range(6), key=lambda k: checks[k])
                checks[j] -= 1

        # Budgets buy whole positions.  Rank channels by protected gross margin
        # per yuan of advertising and cap total daily spend to preserve cash for
        # owner payments.  Promotion never receives an overdraft authorization.
        desired = []
        margins = []
        for i, key in enumerate(KEYS):
            ch = channels.get(key) or {}
            price = max(0, self._int(ch.get("contact_yuan")))
            supply = max(0, self._int(ch.get("positions")))
            w = wholesale[MODEL[i]]
            mix = self.grade_mix[i]
            typical = sum(mix[g] * w[g] for g in range(3))
            q = self.schedule(i, ch, w, 0)
            if q:
                payouts = [q[0] + q[1], q[0] + q[2], q[0]]
                paid = sum(mix[g] * payouts[g] for g in range(3))
                margin = typical * 0.985 - paid - HANDOVER[i] - 34
            else:
                margin = 1.0
            margin = max(1.0, margin)
            margins.append(margin)
            n = int(supply * self.promo_scale[i])
            # Extremely expensive positions are not bought without evidence of
            # several contacts per position.
            leads_per_position = 1.0
            if self.last_positions[i] > 0:
                leads_per_position = max(1.0, self.last_contacts[i] / self.last_positions[i])
            allowable = max(12.0, margin * leads_per_position * self.conversion[i] * 0.82)
            if price > allowable:
                n = 0
            desired.append(n)
            # Temporarily store unit costs in a parallel attribute-free list.
        costs = [max(0, self._int((channels.get(k) or {}).get("contact_yuan"))) for k in KEYS]
        full_cost = sum(desired[i] * costs[i] for i in range(6))
        reserve = sum(checks) * 9
        promo_cap = min(max(0, available - reserve), 420000, int(available * 0.14))
        positions_to_buy = list(desired)
        if full_cost > promo_cap:
            if full_cost > 0:
                ratio = promo_cap / full_cost
                positions_to_buy = [int(n * ratio) for n in desired]
            # Spend any rounding remainder on the best affordable channels.
            order = sorted(range(6), key=lambda i: margins[i] / max(1, costs[i]), reverse=True)
            def spend(ns):
                return sum(ns[j] * costs[j] for j in range(6))
            for i in order:
                while (positions_to_buy[i] < desired[i] and
                       spend(positions_to_buy) + costs[i] <= promo_cap):
                    positions_to_buy[i] += 1
        budgets = [positions_to_buy[i] * costs[i] for i in range(6)]

        # Authorization safety net (also handles unusual tiny opening balances).
        used = sum(budgets) + sum(checks) * 9
        if used > available:
            for i in sorted(range(6), key=lambda j: budgets[j], reverse=True):
                while budgets[i] > 0 and used > available:
                    budgets[i] -= costs[i]
                    positions_to_buy[i] -= 1
                    used = sum(budgets) + sum(checks) * 9
            while used > available and sum(checks) > 0:
                j = max(range(6), key=lambda k: checks[k])
                checks[j] -= 1
                used -= 9

        # One day's sustainable intake is approximately tomorrow's shared lab
        # capacity.  A small mail contribution uses capacity from the next day.
        s0, s1, s2 = [max(0, self._int(x)) for x in slots[:3]]
        intake_cap = int(s0 * 1.04 + min(s1, s0) * 0.04)
        if intake_cap <= 0:
            intake_cap = max(s1, s2, 0)
        intake_cap = max(0, intake_cap)
        cash_left = max(0, available - used)
        # A conservative average authorization prevents cash rejection from
        # starving all later rows while still letting the server fill capacity.
        avg_freeze = 0.0
        quotes_today = []
        for i, key in enumerate(KEYS):
            ch = channels.get(key) or {}
            q = self.schedule(i, ch, wholesale[MODEL[i]], 0)
            quotes_today.append(q)
            if q:
                avg_freeze += q[0] + max(q[1], q[2], 0) + HANDOVER[i] + 33
            else:
                avg_freeze += max(100, wholesale[MODEL[i]][1] * 0.8)
        avg_freeze = max(1.0, avg_freeze / 6.0)
        affordable = int(cash_left * 0.94 / avg_freeze)
        intake_cap = min(intake_cap, affordable)
        limits = self.allocate(intake_cap, self.weight)
        self.last_limit = list(limits)
        self.last_quotes = list(quotes_today)

        action = {}
        for i, key in enumerate(KEYS):
            ch = channels.get(key) or {}
            w = wholesale[MODEL[i]]
            direct = quotes_today[i]
            inst = {
                "budget": int(budgets[i]),
                "checks": int(checks[i]),
                "limit": int(limits[i]),
                "direct": direct,
                "clear": self.schedule(i, ch, w, 1),
                "review": self.schedule(i, ch, w, 2),
                "missing": self.schedule(i, ch, w, 3),
            }
            action[key] = inst
        return action


_strategy = Strategy()


def decide(observation):
    return _strategy.decide(observation)
