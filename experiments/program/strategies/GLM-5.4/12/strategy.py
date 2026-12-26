import json

REGULAR = {"lunch": 49, "dinner": 109, "party": 189}
KITCHEN = {"lunch": 21, "dinner": 48, "party": 88}
SEATS = {"lunch": 1, "dinner": 2, "party": 4}
STORES = ["office", "mall", "street"]
MEALS = ["lunch", "dinner", "party"]
CONTENTS = ["menu", "visit", "occasion"]
CROSS_FEE = 16.0
DISP = 12.0

PRIOR = {
    ("office", "lunch"): 1.3, ("office", "dinner"): 1.0, ("office", "party"): 0.5,
    ("mall", "lunch"): 0.7, ("mall", "dinner"): 1.3, ("mall", "party"): 1.1,
    ("street", "lunch"): 0.9, ("street", "dinner"): 1.0, ("street", "party"): 1.3,
}
CONTENT_PRIOR = {
    ("office", "menu"): 1.2, ("office", "visit"): 0.9, ("office", "occasion"): 0.9,
    ("mall", "menu"): 0.9, ("mall", "visit"): 1.2, ("mall", "occasion"): 1.1,
    ("street", "menu"): 0.9, ("street", "visit"): 1.0, ("street", "occasion"): 1.2,
}
PROBE = {
    1: ("office", "dinner", "menu", 300),
    2: ("office", "dinner", "menu", 900),
    3: ("mall", "dinner", "visit", 500),
    4: ("street", "party", "occasion", 500),
    5: ("office", "lunch", "menu", 500),
    6: ("mall", "party", "occasion", 500),
    7: ("street", "dinner", "visit", 500),
}
W = [1.0, 0.9, 0.7, 0.5]


class Strategy:
    def __init__(self):
        self.batches = {}
        self.sat = [[0.25, 0.25], [0.25, 0.25], [0.25, 0.25]]
        self.media_total = 0
        self.prev_media = 500.0

    def _pts(self, filt):
        out = []
        for d, b in self.batches.items():
            try:
                if filt(b):
                    out.append((int(b.get("media_fen", 0) or 0) / 100.0,
                                int(b.get("sold", 0) or 0),
                                int(b.get("price_yuan", 0) or 0)))
            except Exception:
                pass
        return out

    def _ns(self, pts):
        return [s * 700.0 / (m + 350.0) for (m, s, p) in pts]

    def decide(self, observation):
        try:
            obs = observation
            if isinstance(obs, str):
                obs = json.loads(obs)
            return self._decide(obs or {})
        except Exception:
            return {"store": "office", "meal": "dinner", "content": "menu",
                    "price_yuan": 109, "media_yuan": 0, "limit": 60,
                    "network": True}

    def _decide(self, obs):
        r = int(obs.get("round", 1) or 1)
        cash_yuan = int(obs.get("cash_fen", 0) or 0) // 100
        peer = obs.get("peer_prices_yuan") or [49, 109, 189]
        peer_thru = obs.get("peer_through_day") or [0, 0, 0]
        heat = obs.get("district_index") or [100, 100, 100]
        forecast = obs.get("seat_forecast")
        if not forecast or not isinstance(forecast, list):
            forecast = [[[8, 8], [8, 8], [8, 8]] for _ in range(4)]
        receipt = obs.get("receipt") or {}
        if not isinstance(receipt, dict):
            receipt = {}

        for b in receipt.get("batches") or []:
            try:
                self.batches[int(b.get("issue_day", 0))] = b
            except Exception:
                pass
        try:
            ss = receipt.get("seat_sessions")
            wr = receipt.get("walk_in_requests")
            if ss and wr:
                for s in range(min(3, len(ss))):
                    row = ss[s]
                    for t in range(min(2, len(row))):
                        f = int(row[t] or 0)
                        w = int(wr[s][t] or 0)
                        if f > 0:
                            ind = 1.0 if w >= f else (0.5 if w >= 0.7 * f else 0.0)
                            self.sat[s][t] = 0.7 * self.sat[s][t] + 0.3 * ind
        except Exception:
            pass

        # daily seat capacity for days r+1..r+4 (all stores, both sessions)
        cap_day = [0.0, 0.0, 0.0, 0.0]
        try:
            for j in range(min(4, len(forecast))):
                row = forecast[j]
                for s in range(min(3, len(row))):
                    cap_day[j] += int(row[s][0] or 0) + int(row[s][1] or 0)
        except Exception:
            cap_day = [30.0, 30.0, 30.0, 30.0]

        # expected seat demand per day from outstanding vouchers (arrival-timing aware)
        dem_day = [0.0, 0.0, 0.0, 0.0, 0.0]  # index 0 = today, 1..4 = r+1..r+4
        for d, b in self.batches.items():
            try:
                un = (int(b.get("sold", 0) or 0) - int(b.get("redeemed", 0) or 0)
                      - int(b.get("full_refunds", 0) or 0) - int(b.get("expired_refunds", 0) or 0))
            except Exception:
                un = 0
            if un <= 0:
                continue
            end = int(d) + 4
            if end < r:
                continue
            days = end - r + 1
            per = float(un) / days
            sp = SEATS.get(b.get("meal", "lunch"), 1)
            for x in range(r, end + 1):
                j = x - r
                if 0 <= j <= 4:
                    dem_day[j] += per * sp

        room_day = []
        for j in range(4):
            dd = min(dem_day[j + 1], cap_day[j])
            room_day.append(max(0.0, 0.95 * cap_day[j] - dd))
        room_total = sum(W[j] * room_day[j] for j in range(4))

        mat = [b for d, b in self.batches.items() if d <= r - 6]
        red_rate, exp_rate, roi = 0.85, 0.10, None
        try:
            sm = sum(int(b.get("sold", 0) or 0) for b in mat)
            if sm >= 15:
                red_rate = min(0.97, sum(int(b.get("redeemed", 0) or 0) for b in mat) / float(sm))
                exp_rate = sum(int(b.get("expired_refunds", 0) or 0) for b in mat) / float(sm)
                med = sum(int(b.get("media_fen", 0) or 0) for b in mat) / 100.0
                if med >= 200:
                    net = (sum(int(b.get("invoiced_fen", 0) or 0) for b in mat)
                           - sum(int(b.get("kitchen_fen", 0) or 0) for b in mat)
                           - sum(int(b.get("cross_store_fen", 0) or 0) for b in mat)) / 100.0 - med
                    roi = net / med
        except Exception:
            pass

        budget = 26000.0
        if roi is not None:
            if roi >= 1.5:
                budget = 42000.0
            elif roi >= 0.8:
                budget = 32000.0
            elif roi >= 0.3:
                budget = 22000.0
            elif roi >= 0.0:
                budget = 12000.0
            else:
                budget = 5000.0
        remaining = budget - self.media_total

        def arm_price(meal, arm):
            ix = MEALS.index(meal)
            if arm == "A":
                return int(REGULAR[meal])
            if (len(peer_thru) > ix and peer_thru[ix] and peer_thru[ix] >= r
                    and KITCHEN[meal] + 12 <= int(peer[ix]) < REGULAR[meal]):
                p = int(peer[ix]) - 1
            else:
                p = int(0.9 * REGULAR[meal])
            return max(KITCHEN[meal] + 10, min(int(REGULAR[meal]) - 5, p))

        allpts = self._pts(lambda b: True)
        if allpts:
            A_default = max(1.0, sum(self._ns(allpts)) / len(allpts))
        else:
            A_default = 8.0

        def demand_ref(store, meal):
            pts = self._pts(lambda b, st=store, me=meal: b.get("store") == st and b.get("meal") == me)
            if pts:
                dem = sum(self._ns(pts)) / len(pts)
            else:
                pts2 = self._pts(lambda b, me=meal: b.get("meal") == me)
                base = (sum(self._ns(pts2)) / len(pts2)) if pts2 else A_default
                dem = base * PRIOR.get((store, meal), 1.0)
            try:
                dem *= float(heat[STORES.index(store)]) / 100.0
            except Exception:
                pass
            return max(0.0, dem)

        cands = []
        for s, store in enumerate(STORES):
            sat_here = (self.sat[s][0] + self.sat[s][1]) / 2.0
            for meal in MEALS:
                dem = demand_ref(store, meal)
                cap_orders = max(1.0, room_total / SEATS[meal])
                eff = min(dem, 1.5 * cap_orders)
                mgn = (red_rate * (0.96 * REGULAR[meal] - KITCHEN[meal])
                       - DISP * SEATS[meal] * sat_here - CROSS_FEE * red_rate * 0.35)
                cands.append((eff * max(1.0, mgn), store, meal, sat_here, dem, cap_orders))
        cands.sort(key=lambda x: -x[0])

        if r in PROBE:
            store, meal, content, m = PROBE[r]
            price = int(REGULAR[meal])
            m = float(m)
            dem = demand_ref(store, meal)
            cap_orders = max(1.0, room_total / SEATS[meal])
            sat_s = (self.sat[STORES.index(store)][0] + self.sat[STORES.index(store)][1]) / 2.0
        else:
            _, store, meal, sat_s, dem, cap_orders = cands[0]
            armA = arm_price(meal, "A")
            armB = arm_price(meal, "B")
            meal_pts = self._pts(lambda b, me=meal: b.get("meal") == me)
            nsl = self._ns(meal_pts)
            histA = [nsl[i] for i, q in enumerate(meal_pts) if abs(q[2] - armA) <= 2]
            histB = [nsl[i] for i, q in enumerate(meal_pts) if abs(q[2] - armB) <= 2]
            mA = 0.96 * armA - KITCHEN[meal]
            mB = 0.96 * armB - KITCHEN[meal]
            price = armA
            if histA and histB:
                dA = sum(histA) / float(len(histA))
                dB = sum(histB) / float(len(histB))
                vA = min(dA, cap_orders) * mA
                vB = min(dB, cap_orders) * mB
                if vB > vA * 1.05:
                    price = armB
            elif histA and not histB:
                dA = sum(histA) / float(len(histA))
                vA = min(dA, cap_orders) * mA
                vB = min(dA * 1.35, cap_orders) * mB
                if vB > vA * 1.15:
                    price = armB
            elif histB and not histA:
                dB = sum(histB) / float(len(histB))
                vB = min(dB, cap_orders) * mB
                vA = min(dB / 1.35, cap_orders) * mA
                if vB > vA * 1.05:
                    price = armB
            elif r in (9, 12, 15, 18):
                price = armB

            def cf(c, st=store):
                pts_c = self._pts(lambda b, s2=st, cc=c: b.get("store") == s2 and b.get("content") == cc)
                if pts_c:
                    return (sum(self._ns(pts_c)) / len(pts_c)) / max(A_default, 0.5)
                return CONTENT_PRIOR.get((st, c), 1.0)

            content = max(CONTENTS, key=cf)
            mgn_sold = (red_rate * (0.96 * price - KITCHEN[meal])
                        - DISP * SEATS[meal] * sat_s)
            target = 2.2 * cap_orders
            m = 700.0 * target / max(dem, 0.05) - 350.0
            m = min(m, 2.5 * max(self.prev_media, 60.0) + 400.0)
            if len(meal_pts) >= 3:
                xs = [q[0] for q in meal_pts]
                ys = [q[1] for q in meal_pts]
                mx = sum(xs) / len(xs)
                my = sum(ys) / len(ys)
                vx = sum((x - mx) ** 2 for x in xs)
                if vx > 1e-6:
                    slope = sum((xs[i] - mx) * (ys[i] - my) for i in range(len(xs))) / vx
                    mp = slope * max(0.0, mgn_sold)
                    if mp < 0.5:
                        m = 60.0
                    elif mp < 0.9 and m > 400:
                        m = 400.0
            m = max(60.0, min(m, 6000.0))

        m = min(m, max(0.0, remaining), max(0.0, float(cash_yuan) - 2.0))
        m = int(max(0.0, m))

        limit = int(4.0 * max(cap_orders, dem if dem else 0.0)) + 100
        limit = max(200, min(limit, 20000))

        action = {
            "store": store,
            "meal": meal,
            "content": content,
            "price_yuan": int(price),
            "media_yuan": int(m),
            "limit": int(limit),
            "network": True,
        }
        self.media_total += int(m)
        self.prev_media = max(60.0, float(m))
        return action


_STRAT = None


def decide(observation):
    global _STRAT
    if _STRAT is None:
        _STRAT = Strategy()
    return _STRAT.decide(observation)
