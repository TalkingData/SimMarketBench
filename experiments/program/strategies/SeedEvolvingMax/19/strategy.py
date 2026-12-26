"""Adaptive hotel revenue-management strategy (standard library only).

The public game has ten fixed arrival nights.  We treat each night as a
capacity problem, use non-binding offers to discover group terms, and only
reserve rooms for groups whose price covers an estimate of the transient
opportunity cost.
"""
import math
import statistics

NIGHTS = list(range(15, 25))


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _median(xs, default):
    xs = [x for x in xs if isinstance(x, (int, float)) and x > 0]
    return float(statistics.median(xs)) if xs else float(default)


class Strategy:
    def __init__(self):
        self.reset()

    def reset(self):
        self.last_day = 0
        self.initial = {}          # night -> initial sold at opening
        self.price_used = {}       # night -> price used on previous action
        self.peer_used = {}        # night -> peer median on previous observation
        self.q_ema = {}            # night -> smoothed pickup
        self.q_n = {}              # number of pickup observations
        self.last_q = {}
        self.history = {n: [] for n in NIGHTS}
        self.mem = {}              # group id -> negotiation memory
        self.kind_factor = {}      # kind -> learned accepted/target ratio
        self.demand_scale = 1.0
        self.elasticity = 1.45
        self.last_p = {}
        self.release_stats = {}
        self.last_bulletin = None
        self.day = 1
        self.debug = []

    # ---------- observation / bookkeeping ----------
    def _prior_q(self, n, sold0, day=None):
        # Early booking counts are a useful cross-night demand signal.
        # Event arrivals have a steeper booking curve; the multiplier is
        # intentionally modest because peers and realized pickup also learn.
        peak = 1.28 if n in (17, 18, 22, 23) else 1.08 if n in (16, 21) else 1.0
        base = 2.5 + 0.085 * max(0, int(sold0))
        return base * peak * self.demand_scale

    def _learn_receipt(self, obs):
        rec = obs.get(rec := "receipt") or {}
        if not rec or not isinstance(rec.get("day"), int):
            return
        day = rec["day"]
        pickup = rec.get("pickup") or [0] * 10
        epairs = []
        for i, n in enumerate(NIGHTS):
            if n < self.day:
                continue
            q = int(pickup[i]) if i < len(pickup) else 0
            p = self.price_used.get(n)
            if p is None:
                b = next((x for x in obs.get("board", []) if x.get("night") == n), None)
                p = b.get("rate") if b else 648
            if n in self.last_q and n in self.last_p and p and self.last_p[n]:
                epairs.append((n, q, int(self.last_q[n]), float(self.last_p[n]), float(p)))
            self.last_q[n] = q
            self.last_p[n] = p
            old = self.q_ema.get(n)
            # Store demand normalized to a 648-yuan reference price.
            price_ratio = _clamp(max(1.0, p) / 648.0, 0.02, 50.0)
            ref_q = q * price_ratio ** self.elasticity
            a = 0.48
            self.q_ema[n] = float(ref_q) if old is None else a * ref_q + (1.0 - a) * old
            self.q_n[n] = self.q_n.get(n, 0) + 1
            if len(self.history[n]) < 40:
                self.history[n].append((day, p, q))

        if len(epairs) >= 3:
            dys = []
            raw = []
            for n, q, q0, p0, p1 in epairs:
                dx = math.log(max(1.0, p1) / max(1.0, p0))
                if abs(dx) < 0.004:
                    continue
                dy = math.log((q + 0.5) / (q0 + 0.5))
                raw.append([dx, dy, q + q0])
                dys.append(dy)
            if len(raw) >= 3:
                meddy = statistics.median(dys)
                num = den = 0.0
                for dx, dy, qsum in raw:
                    # Remove a common day-of-window demand shock.
                    y = dy - meddy
                    w = min(3.0, 0.35 + math.sqrt(max(0, qsum)))
                    num += w * dx * (-y)
                    den += w * dx * dx
                if den > 0.0005:
                    est = _clamp(num / den, 0.45, 3.2)
                    # Prior strength is deliberately substantial; only pooled
                    # repeated price variation moves the estimate.
                    prior_den = 0.10
                    self.elasticity = _clamp((1.45 * prior_den + num) / (prior_den + den), 0.65, 2.65)

        for ev in rec.get("actions") or []:
            if not isinstance(ev, dict):
                continue
            gid = ev.get("id")
            if not gid:
                continue
            m = self.mem.setdefault(gid, {})
            st = ev.get("status")
            if st == "signed":
                off = ev.get("offer") or {}
                m["signed"] = True
                m["signed_rate"] = off.get("rate")
                self._update_kind(obs, gid, off.get("rate"), 0.25)
            elif st in ("elsewhere", "expired", "closed"):
                m["closed_status"] = st
                if st in ("elsewhere", "expired"):
                    lo = m.get("last_offer") or {}
                    ask = lo.get("rate")
                    target = m.get("target")
                    kind = m.get("kind")
                    if ask and target and kind:
                        val = _clamp(float(ask) / float(target), 0.7, 1.5)
                        cur = self.kind_factor.get(kind, 1.06)
                        self.kind_factor[kind] = _clamp(0.82 * cur + 0.18 * min(cur, val), 0.88, 1.16)
            elif st == "revise":
                m["revisions"] = m.get("revisions", 0) + 1
            elif st == "unavailable":
                m["unavailable_day"] = day
                m["blocked_night"] = ev.get("night")
            if ev.get("reply"):
                m["last_event_reply"] = ev["reply"]
                m["reply_day"] = day
                m["pending_reply"] = True
                rep0 = ev["reply"]
                if rep0.get("status") == "counter":
                    if rep0.get("rate") is not None:
                        m["counter_rate"] = int(rep0["rate"])
                    if rep0.get("deposit") is not None:
                        m["counter_deposit"] = int(rep0["deposit"])
                    if rep0.get("list_day") is not None:
                        m["list_day"] = int(rep0["list_day"])
                    if rep0.get("review_by") is not None:
                        m["review_by"] = int(rep0["review_by"])
            if st == "confirmed":
                rooms = ev.get("rooms") or []
                off0 = m.get("last_offer") or {}
                asked = off0.get("rooms") or rooms
                kind = m.get("kind", "unknown")
                stt = self.release_stats.setdefault(kind, [0, 0])
                for j, rr in enumerate(rooms):
                    aa = asked[j] if j < len(asked) else rr
                    stt[0] += max(0, int(aa))
                    stt[1] += max(0, int(aa) - int(rr))

    def _update_kind(self, obs, gid, rate, alpha=0.15):
        inq = next((x for x in obs.get("inquiries", []) if x.get("id") == gid), None)
        mm = self.mem.get(gid, {})
        target0 = (inq or {}).get("target") or mm.get("target")
        kind0 = (inq or {}).get("kind") or mm.get("kind")
        if not target0 or not rate or not kind0:
            return
        k = kind0
        val = _clamp(float(rate) / float(target0), 0.65, 1.5)
        old = self.kind_factor.get(k, 1.015)
        self.kind_factor[k] = (1 - alpha) * old + alpha * val

    def _sync_inquiries(self, obs):
        seen = set()
        for inq in obs.get("inquiries") or []:
            gid = inq.get("id")
            if not gid:
                continue
            seen.add(gid)
            m = self.mem.setdefault(gid, {})
            m["kind"] = inq.get("kind")
            m["target"] = int(inq.get("target") or 1)
            m["close"] = int(inq.get("close") or self.day)
            m["first"] = int(inq.get("first") or 15)
            m["rooms"] = list(inq.get("rooms") or [])
            rep = inq.get("reply")
            if rep:
                sig = repr(sorted(rep.items()))
                if sig != m.get("reply_sig"):
                    m["reply_sig"] = sig
                    m["reply_day"] = self.day
                    m["pending_reply"] = True
                    m["reply"] = rep
                    if rep.get("status") == "counter":
                        m["counter_rate"] = int(rep.get("rate") or m["target"])
                        m["counter_deposit"] = int(rep.get("deposit") or 0)
                        m["list_day"] = rep.get("list_day")
                        m["review_by"] = rep.get("review_by")
                    elif rep.get("status") == "firm":
                        # The rate in our last offer is the one accepted.
                        lo = m.get("last_offer")
                        if lo and not lo.get("firm"):
                            self._update_kind(obs, gid, lo.get("rate"), 0.12)
            held = inq.get("held")
            if held:
                m["held"] = held
            elif m.pop("held", None) is not None:
                m["released_day"] = self.day
        # Keep memories for recently finished items; active lookup is by id.
        return seen

    # ---------- transient pricing ----------
    def _night_values(self, obs):
        board = {int(b["night"]): b for b in obs.get("board", []) if b.get("night")}
        values = {}
        idx = int(obs.get("bulletin", {}).get("index", 100) or 100)
        bidx = _clamp(idx / 100.0, 0.55, 1.8)
        for n in NIGHTS:
            b = board.get(n)
            if not b:
                continue
            free = max(0, int(b.get("free", 0)))
            rate = max(1, int(b.get("rate", 648)))
            peers = [int(x) for x in b.get("peers", []) if isinstance(x, (int, float)) and x > 0]
            pmed = _median(peers, rate)
            ps = sorted(peers)
            pmin = ps[0] if ps else pmed
            pmax = ps[-1] if ps else pmed
            sold0 = self.initial.get(n, int(b.get("sold", 0)))
            days_left = max(1, n - self.day + 1)
            q = self.q_ema.get(n)
            qn = self.q_n.get(n, 0)
            prior_q = self._prior_q(n, sold0, self.day)
            # Convert observed bookings at yesterday's price into demand at
            # the current peer reference, so a high-price low-pickup day is
            # not misread as a permanently weak market.
            elasticity = self.elasticity
            if q is None:
                q_used = prior_q
            else:
                # Pool normalized pickup with the booking-count prior.
                w = min(5.0, 0.9 + 0.7 * qn)
                q_used = (w * q + 2.2 * prior_q) / (w + 2.2)
            event = 1.10 if n in (17, 18, 22, 23) else 1.0
            horizon = 1.0 + 0.12 * event
            expected_rate = max(1.0, 0.55 * rate + 0.45 * pmed)
            # Forecast at a realistic future transient rate rather than
            # mechanically extrapolating yesterday's price.
            price_demand_adj = (648.0 / expected_rate) ** elasticity
            bulletin_demand = _clamp(bidx, 0.6, 1.7) ** 0.80
            remaining_demand = max(0.0, q_used * days_left * horizon * price_demand_adj * bulletin_demand)
            pressure = remaining_demand / max(1.0, float(free))
            # Probability that one unit of group capacity displaces a transient
            # booking.  Excess rooms have near-zero opportunity cost; a full
            # house has a bid price close to transient net revenue.
            if pressure < 0.55:
                disp_prob = 0.025 + 0.10 * max(0.0, pressure) / 0.55
            else:
                disp_prob = 0.125 + 0.58 * min(1.25, (pressure - 0.55) / 1.05)
            if free <= 0:
                disp_prob = 0.97
            disp_prob = _clamp(disp_prob, 0.025, 0.94)
            uncertainty = 12.0 + 30.0 / (1.0 + qn)
            if pressure < 0.65:
                expected_rate *= _clamp(0.82 + 0.18 * pressure / 0.65, 0.82, 1.0)
            net = max(0.0, 0.89 * expected_rate - 95.0)
            demand_sigma = max(12.0, 0.30 * remaining_demand, 2.0 * math.sqrt(max(1.0, remaining_demand)))
            marginal = net * disp_prob
            floor_rate = (marginal + 95.0 + uncertainty) / 0.98
            values[n] = {
                "b": b, "free": free, "rate": rate, "pmed": pmed,
                "pmin": pmin, "pmax": pmax, "days": days_left,
                "q": q_used, "prior_q": prior_q, "D": remaining_demand,
                "pressure": pressure, "disp_prob": disp_prob,
                "net": net, "marginal": marginal, "floor": floor_rate,
                "sold0": sold0, "expected_rate": expected_rate, "sigma": demand_sigma,
            }
        return board, values, bidx

    def _transient_rate(self, n, v, bidx):
        current = int(v["rate"])
        if v["free"] <= 0:
            return current
        old = self.price_used.get(n, current)
        pmed = v["pmed"]
        pmin = v["pmin"]
        pressure = v["pressure"]
        days = v["days"]
        qn = self.q_n.get(n, 0)

        if self.day == 1:
            occ = v["sold0"] / 500.0
            occ_f = _clamp(0.88 + 0.80 * occ, 0.88, 1.12)
            anchor = 0.55 * pmed + 0.30 * pmin + 0.15 * current
            p = anchor * 0.985 * occ_f * (bidx ** 0.20)
            if occ < 0.14:
                p *= 0.97
        else:
            # Anchor to the lower half of the published market, then apply a
            # occupancy-pressure premium/discount.  Move only partway each
            # day to avoid reacting excessively to one pickup observation.
            anchor = 0.55 * pmed + 0.30 * pmin + 0.15 * old
            pr = _clamp(pressure / 0.82, 0.30, 2.4)
            pressure_factor = pr ** 0.16
            surprise = _clamp((v["q"] + 1.0) / (v["prior_q"] + 1.0), 0.55, 1.8)
            surprise_factor = surprise ** (0.10 if qn < 3 else 0.16)
            elast = self.elasticity
            markup_factor = (1.40 / elast) ** 0.42
            target = anchor * pressure_factor * surprise_factor * _clamp(markup_factor, 0.84, 1.28)
            if days <= 5 and pressure < 0.82:
                urgency = (6 - days) / 5.0
                urgency *= _clamp(elast / 1.45, 0.55, 1.20)
                target *= 1.0 - 0.20 * urgency * _clamp((0.82 - pressure) / 0.82, 0, 1)
            if days <= 2:
                target *= 0.93 if pressure < 1.0 else 1.0
            # New bulletin information is applied once, not compounded.
            bf = getattr(self, "_bulletin_factor_today", 1.0)
            target *= bf
            logmove = _clamp(math.log(max(1.0, target) / max(1.0, old)) * 0.42,
                             -0.115, 0.105)
            p = old * math.exp(logmove)

        if days <= 1 and qn >= 1:
            e = max(1.08, self.elasticity)
            if e > 1.081:
                p_margin = 95.0 * e / (0.89 * (e - 1.0))
            else:
                p_margin = 1.65 * pmed
            qref = max(0.2, v.get("q", 0.0))
            p_clear = 648.0 * (qref / max(1.0, float(v["free"]))) ** (1.0 / e)
            p_final = max(p_margin, p_clear, 0.62 * pmed)
            # Shrink toward the prior quoted price to reduce the effect of
            # one noisy pickup estimate and preserve the market anchor.
            p = 0.74 * p_final + 0.26 * old

        pmed = v["pmed"]
        abs_floor = max(118.0, 0.20 * pmin)
        if days <= 2:
            abs_floor = max(112.0, 0.16 * pmin)
        lo = max(112.0, abs_floor)
        hi = min(100000.0, max(900.0, 2.20 * v["pmax"], 1.75 * pmed))
        p = _clamp(p, lo, hi)
        ans = int(_clamp(round(p), 1, 9007199254740991))
        if abs(ans - current) == 1 and self.day > 2:
            ans = current
        return ans

    # ---------- group offers ----------
    def _max_until(self, inq):
        first = int(inq["first"])
        close = int(inq["close"])
        return min(close, first - 1)

    def _terms(self, inq, rate, until, release=None, deposit=None, fee=None,
               conservative=False):
        first = int(inq["first"])
        maxu = self._max_until(inq)
        until = int(_clamp(int(until), self.day, maxu)) if maxu >= self.day else maxu
        requested_release = release
        if release is None:
            release = min(first - 1, until)
        try:
            rr = int(requested_release) if requested_release is not None else None
        except Exception:
            rr = None
        if rr is not None and self.day <= rr < first:
            until = min(until, rr)
        until = max(self.day, until)
        if until > maxu:
            until = maxu
        release = int(_clamp(int(release), until, first - 1))
        if deposit is None:
            # A meaningful deposit discourages speculative cancellations and
            # funds the retention fee.  Buyer-proposed deposits always take
            # precedence in counter-offer branches.
            deposit = int(min(rate, max(40, round(0.22 * rate))))
        deposit = int(_clamp(int(deposit), 0, rate))
        if fee is None:
            fee = deposit
        fee = int(_clamp(int(fee), 0, deposit))
        return until, release, deposit, fee

    def _package_floor(self, inq, vals, rooms=None):
        """Quantity-weighted transient opportunity cost for full request."""
        first = int(inq["first"])
        qs = rooms or inq["rooms"]
        num = 0.0
        den = 0
        for j, q in enumerate(qs):
            n = first + j
            v = vals.get(n)
            f = v["floor"] if v else 350.0
            num += max(0, int(q)) * f
            den += max(0, int(q))
        return num / den if den else 400.0

    def _eligible_rooms(self, inq, rate, vals, remaining, floor_scale=1.0):
        """Choose the profitable prefix of rooms on each night.

        The first few rooms on a slack night have almost no transient
        opportunity cost.  As a block grows, however, later capacity units
        are increasingly likely to displace higher-rated transient demand.
        """
        first = int(inq["first"])
        qs = inq["rooms"]
        out = []
        for j, q0 in enumerate(qs):
            n = first + j
            v = vals.get(n)
            if v is None:
                out.append(0)
                continue
            cap = min(int(q0), max(0, int(remaining.get(n, 0))), int(v["free"]))
            net = max(0.0, v.get("net", 0.0))
            D = max(0.0, v.get("D", 0.0))
            sigma = max(8.0, float(v.get("sigma", 20.0)))
            days_h = max(1, n - self.day + 1)
            time_risk = _clamp(days_h / 5.0, 0.18, 1.0)
            uncertainty = (10.0 + 24.0 / (1.0 + self.q_n.get(n, 0))) * floor_scale * time_risk
            premium = (5.0 if n in (17, 18, 22, 23) else 0.0) * floor_scale
            group_net = 0.98 * rate - 95.0
            taken = 0
            for k in range(1, cap + 1):
                # After k-1 group rooms, this is the kth unit of transient
                # capacity.  P(D > free-k+0.5) is its displacement chance.
                avail = max(1, int(remaining.get(n, 0)))
                x = avail - k + 0.5
                z = (x - D) / (sigma * math.sqrt(2.0))
                pdisp = 0.5 * math.erfc(z)
                required_net = pdisp * net + uncertainty + premium
                if group_net + 1e-9 < required_net:
                    break
                taken = k
            out.append(taken)
        return out

    def _initial_ask(self, inq, vals):
        target = int(inq["target"])
        k = inq.get("kind", "unknown")
        f = self.kind_factor.get(k, 1.015)
        base = _clamp(f * 1.025, 1.02, 1.16)
        ask = int(round(target * base))
        return max(target, min(ask, int(round(target * 1.24))))

    def _choose_group_action(self, inq, vals, remaining):
        """Return (offer-spec or None, priority, reason)."""
        gid = inq["id"]
        m = self.mem.setdefault(gid, {})
        first = int(inq["first"])
        maxu = self._max_until(inq)
        if maxu < self.day or first <= self.day:
            return None, -1, "late"
        if inq.get("held"):
            return None, -1, "held"
        if m.get("signed") or m.get("closed_status") in ("elsewhere", "expired"):
            return None, -1, "closed"
        target = int(inq["target"])
        full_floor = self._package_floor(inq, vals)
        reply = inq.get("reply") or {}
        status = reply.get("status")
        lo = m.get("last_offer")
        days_close = int(inq["close"]) - self.day
        rounds = int(m.get("rounds", 0))
        last_chance = maxu <= self.day + 1 or days_close <= 1
        just_released = m.get("released_day") == self.day or m.get("unavailable_day") == self.day - 1
        fresh_reply = bool(m.get("pending_reply"))

        # Answer each newly received buyer response once.  If the same old
        # reply remains visible, wait briefly for consideration.
        if not last_chance and not just_released and lo and not fresh_reply:
            # A visible reply may be the same one we already answered.
            # Re-quote only after a new response, a release, or the deadline.
            if status:
                return None, -1, "awaiting-buyer"
            age = self.day - int(lo.get("day", self.day))
            if age <= 2:
                return None, -1, "review"

        def make(rate, firm, why, until=None, release=None,
                  deposit=None, fee=None, priority=600):
            if until is None:
                until = maxu if last_chance else min(maxu, self.day + 3)
            if release is None and m.get("list_day") is not None:
                release = m.get("list_day")
            return dict(rate=max(1, int(rate)), until=int(until),
                        release=release, deposit=deposit, fee=fee,
                        firm=bool(firm)), priority, why

        if status == "counter" and m.get("counter_rate") is not None:
            c = int(m["counter_rate"])
            cdep = int(m.get("counter_deposit", 0) or 0)
            # A counter can be attractive even when one peak night in a
            # multi-night inquiry is not.  Per-night filtering happens later.
            any_viable = False
            for jj, qq in enumerate(inq.get("rooms") or []):
                vv = vals.get(first + jj)
                ff = vv["floor"] if vv else 350.0
                if c >= 0.92 * ff + (6.0 if first + jj in (17, 18, 22, 23) else 0.0):
                    any_viable = True
                    break
            viable_floors = []
            for jj in range(len(inq.get("rooms") or [])):
                vv = vals.get(first + jj)
                if vv is not None:
                    viable_floors.append(vv["floor"])
            low_floor = min(viable_floors) if viable_floors else 350.0
            acceptable = any_viable
            if acceptable or last_chance:
                until = min(maxu, self.day + 2)
                rb = m.get("review_by")
                if isinstance(rb, int):
                    until = max(until, min(maxu, rb))
                if last_chance or rounds >= 4:
                    until = maxu
                release = m.get("list_day")
                if isinstance(release, int):
                    # An offer must remain valid through its release date;
                    # if the two buyer dates conflict, _terms picks the
                    # earliest legal release at or after validity expiry.
                    until = min(until, maxu, max(self.day, release))
                prior_fee = lo.get("fee") if lo else None
                return make(c, True, "counter", until=until,
                            release=release, deposit=cdep, fee=prior_fee,
                            priority=1100)
            prior = int(lo.get("rate")) if lo else self._initial_ask(inq, vals)
            desired = max(c + 1, int(round(target * 0.92)),
                          int(round(full_floor * 0.94)))
            rate = max(c + 1, min(prior, desired))
            return make(rate, False, "counter-reject", priority=650)

        if status == "firm":
            if lo:
                rate = int(lo.get("rate", target))
                deposit = lo.get("deposit")
                fee = lo.get("fee")
                release = m.get("list_day")
            else:
                rate = self._initial_ask(inq, vals)
                deposit = fee = release = None
            until = maxu if last_chance else min(maxu, self.day + 2)
            return make(rate, True, "firm", until=until, release=release,
                        deposit=deposit, fee=fee, priority=1000)

        if status == "terms":
            prior_rate = int(lo.get("rate")) if lo else self._initial_ask(inq, vals)
            if last_chance:
                rate = min(prior_rate, target)
                return make(rate, True, "terms-final", until=maxu,
                            release=m.get("list_day"),
                            deposit=(lo.get("deposit") if lo else None),
                            fee=(lo.get("fee") if lo else None), priority=950)
            if rounds <= 1 and prior_rate > target:
                rate = target
            elif prior_rate > target:
                rate = max(target, int(round(prior_rate * 0.95)))
            else:
                rate = max(1, int(round(prior_rate * 0.95)))
            dep = lo.get("deposit") if lo else None
            fee = lo.get("fee") if lo else None
            release = m.get("list_day")
            if rounds >= 1:
                if dep is not None:
                    dep = int(round(dep * 0.70))
                fee = 0 if rounds >= 2 else int(round((fee or 0) * 0.45))
            return make(rate, rate <= target, "terms", release=release,
                        deposit=dep, fee=fee, priority=750)

        # New inquiry, or no reply to a previous non-binding proposal.
        if not last_chance and not just_released and lo:
            age = self.day - int(lo.get("day", self.day))
            if age <= 2:
                return None, -1, "wait"
        rate = target if last_chance else self._initial_ask(inq, vals)
        return make(rate, last_chance, "new",
                    until=maxu if last_chance else None,
                    release=(m.get("list_day") if m.get("list_day") is not None else None),
                    deposit=(lo.get("deposit") if last_chance and lo else None),
                    fee=(lo.get("fee") if last_chance and lo else None),
                    priority=600)

    def _sanitize_action(self, obs, action):
        day = int(obs.get("round", self.day))
        inquiries = {q.get("id"): q for q in obs.get("inquiries") or [] if q.get("id")}
        board = {int(b["night"]): b for b in obs.get("board") or [] if b.get("night")}
        clean_rates = {}
        for k, v in (action.get("rates") or {}).items():
            try:
                n = int(k)
            except Exception:
                continue
            if n in board and n >= day and type(v) is int and v > 0:
                clean_rates[str(n)] = min(v, 9007199254740991)
        remaining = {n: max(0, int(b.get("free", 0))) for n, b in board.items()}
        clean_offers = []
        seen = set()
        for off in action.get("offers") or []:
            if not isinstance(off, dict):
                continue
            gid = off.get("id")
            q = inquiries.get(gid)
            if q is None or gid in seen or q.get("held"):
                continue
            m = self.mem.get(gid, {})
            if m.get("signed"):
                continue
            try:
                first = int(q["first"])
                qrooms = [int(x) for x in q["rooms"]]
                maxu = min(int(q["close"]), first - 1)
                opened = int(q.get("opened", day))
                if maxu < day or maxu < opened or first <= day:
                    continue
                rooms0 = off.get("rooms")
                if not isinstance(rooms0, list) or len(rooms0) != len(qrooms):
                    continue
                rooms = []
                for j, x in enumerate(rooms0):
                    if type(x) is not int or x < 0:
                        x = 0
                    rooms.append(min(x, qrooms[j]))
                if any(x > 0 for x in rooms) is False:
                    continue
                rate = off.get("rate")
                if type(rate) is not int or rate <= 0:
                    continue
                rate = min(rate, 9007199254740991)
                until = off.get("until")
                if type(until) is not int:
                    until = maxu
                until = min(maxu, max(day, until, int(q.get("opened", day))))
                if until > maxu:
                    continue
                release = off.get("release")
                if type(release) is not int:
                    release = first - 1
                release = min(first - 1, max(until, release))
                dep = off.get("deposit")
                if type(dep) is not int:
                    dep = 0
                dep = min(rate, max(0, dep))
                fee = off.get("fee")
                if type(fee) is not int:
                    fee = 0
                fee = min(dep, max(0, fee))
                firm = bool(off.get("firm"))
                if firm:
                    for j, x in enumerate(rooms):
                        n = first + j
                        cap = remaining.get(n, 0)
                        rooms[j] = min(x, max(0, cap))
                    if not any(rooms):
                        continue
                    for j, x in enumerate(rooms):
                        n = first + j
                        remaining[n] = max(0, remaining.get(n, 0) - x)
                clean_offers.append({
                    "id": gid, "firm": firm, "rooms": rooms, "rate": rate,
                    "until": until, "release": release,
                    "deposit": dep, "fee": fee,
                })
                seen.add(gid)
                mm = self.mem.setdefault(gid, {})
                mm["last_offer"] = dict(clean_offers[-1], day=day)
                mm["pending_reply"] = False
                mm["rounds"] = int(mm.get("rounds", 0)) + 1
            except Exception:
                continue
        return {"rates": clean_rates, "offers": clean_offers}

        try:
            return self._decide(obs)
        except Exception:
            # Last-resort validity: never submit malformed fields.  The
            # empty action is always accepted and preserves prior rates.
            return {}

    def decide(self, obs):
        try:
            return self._decide(obs)
        except Exception:
            # The empty action is always schema-valid and preserves rates.
            return {}

    def _decide(self, obs):
        day = int(obs.get("round", 1))
        if day == 1 and self.last_day != 0:
            self.reset()
        self.day = day
        if day == 1:
            self.initial = {}
            for b in obs.get("board") or []:
                n = int(b["night"])
                self.initial[n] = int(b.get("sold", 0))
        self._learn_receipt(obs)
        self._sync_inquiries(obs)
        bul = obs.get("bulletin") or {}
        issued = bul.get("issued")
        if day > 1 and issued != self.last_bulletin:
            bindex = _clamp(float(bul.get("index", 100) or 100) / 100.0, 0.55, 1.8)
            self._bulletin_factor_today = bindex ** 0.12
        else:
            self._bulletin_factor_today = 1.0
        self.last_bulletin = issued
        board, vals, bidx = self._night_values(obs)

        # Reset same-action remaining capacities.  Existing quoted/signed
        # rooms are already excluded from free.
        remaining = {n: int(v["free"]) for n, v in vals.items()}
        candidates = []
        for inq in obs.get("inquiries") or []:
            spec, priority, why = self._choose_group_action(inq, vals, remaining)
            if spec is None:
                continue
            gid = inq["id"]
            rate = int(_clamp(int(spec["rate"]), 1, 9007199254740991))
            # For an intent, quote the full request: it consumes no inventory
            # and gives the buyer the complete package to evaluate.  Formal
            # offers only include nights whose economics clear our floor.
            if spec.get("firm"):
                close_left = max(0, int(inq.get("close", day)) - day)
                max_left = self._max_until(inq) - day
                final_now = close_left <= 0 or max_left <= 0
                fscale = 0.88 if final_now else 1.0
                rooms = self._eligible_rooms(inq, rate, vals, remaining, fscale)
                if sum(rooms) <= 0:
                    # A formal offer with no room-night would be invalid.
                    # Keep negotiating non-binding instead when possible.
                    if why not in ("counter", "firm"):
                        spec["firm"] = False
                        rooms = list(inq["rooms"])
                    else:
                        continue
            else:
                rooms = [int(x) for x in inq["rooms"]]
            maxu = self._max_until(inq)
            if maxu < day:
                continue
            until, release, dep, fee = self._terms(
                inq, rate, spec.get("until", day + 2), spec.get("release"),
                spec.get("deposit"), spec.get("fee"))
            # If a concrete buyer list day is later than the proposed release,
            # _terms clamps to first-1; this is the closest feasible valid date.
            offer = {
                "id": gid, "firm": bool(spec.get("firm")),
                "rooms": rooms, "rate": rate, "until": until,
                "release": release, "deposit": dep, "fee": fee,
            }
            # Priority is adjusted by total positive contribution and by
            # whether rooms actually fit.
            qty = sum(rooms)
            if qty <= 0:
                continue
            value = qty * max(0.0, 0.98 * rate - 95.0)
            surplus = 0.0
            first0 = int(inq["first"])
            for j, q0 in enumerate(rooms):
                vv = vals.get(first0 + j)
                ff = vv["floor"] if vv else 350.0
                surplus += max(0, q0) * 0.98 * max(0.0, rate - ff)
            urgency = 120.0 / (1.0 + max(0, int(inq.get("close", day)) - day))
            econ_priority = surplus + 0.04 * value + urgency
            candidates.append({
                "inq": inq, "offer": offer, "priority": econ_priority,
                "why": why, "firm": bool(spec.get("firm")),
            })

        # Process formal candidates by expected value/priority.  Intents do
        # not consume capacity and can all be included (one per project).
        candidates.sort(key=lambda c: (not c["firm"], -c["priority"]))
        offers = []
        seen_ids = set()
        for c in candidates:
            off = c["offer"]
            gid = off["id"]
            if gid in seen_ids:
                continue
            seen_ids.add(gid)
            if off["firm"]:
                rooms = off["rooms"]
                # Recheck sequential capacity and trim where possible.
                newrooms = []
                inq = c["inq"]
                first = int(inq["first"])
                for j, q in enumerate(rooms):
                    n = first + j
                    take = min(int(q), int(remaining.get(n, 0)))
                    newrooms.append(take)
                if sum(newrooms) <= 0:
                    continue
                # Trimming can make an otherwise acceptable partial offer
                # smaller, but all entries remain within inquiry limits.
                off["rooms"] = newrooms
                for j, q in enumerate(newrooms):
                    remaining[first + j] = remaining.get(first + j, 0) - q
            offers.append(off)

        # Transient rates are based on capacity that remains after today's
        # proposed formal blocks.  Build a projected view for the controller.
        rates = {}
        for n, v in vals.items():
            oldfree = v["free"]
            v2 = dict(v)
            v2["free"] = max(0, remaining.get(n, oldfree))
            v2["pressure"] = v2.get("D", 0.0) / max(1.0, float(v2["free"]))
            # A new block is only a temporary hold; if it expires, the next
            # opening restores free and the controller reverses course.
            p = self._transient_rate(n, v2, bidx)
            current = int(v["rate"])
            if p != current:
                rates[str(n)] = p
            self.price_used[n] = p
            self.peer_used[n] = v["pmed"]
        self.last_day = day
        return self._sanitize_action(obs, {"rates": rates, "offers": offers})


def age_days(day, lo):
    try:
        return day - int(lo.get("day", day))
    except Exception:
        return 99


_STRATEGY = Strategy()


def decide(observation):
    return _STRATEGY.decide(observation)
