import math

STORES = ("office", "mall", "street")
MEALS = ("lunch", "dinner", "party")
CONTENTS = ("menu", "visit", "occasion")

REGULAR = {"lunch": 49, "dinner": 109, "party": 189}
KITCHEN = {"lunch": 21, "dinner": 48, "party": 88}
SEATS = {"lunch": 1, "dinner": 2, "party": 4}
FLOOR = {"lunch": 22, "dinner": 50, "party": 92}
PREFERRED_CONTENT = {"lunch": "menu", "dinner": "visit", "party": "occasion"}

CHANNEL = 0.04
REPEAT_NET = 22.0
DISPLACE = 12.0

STORE_MEAL = (
    (1.10, 0.90, 0.80),
    (0.95, 1.10, 0.95),
    (0.90, 1.05, 0.85),
)


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _f(x, d=0.0):
    try:
        return float(x)
    except Exception:
        return d


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


class Strategy:
    def __init__(self):
        self.round = 0
        self.last_action = None
        self.last_pred = 0.0
        self.slot_ratio = [[1.0, 1.0] for _ in range(3)]
        self.slot_last = [[0, 0] for _ in range(3)]
        self.repeat_rate = 0.08
        self.disp_rate = 0.30

    def _cash_yuan(self, obs):
        return max(0, _i(obs.get("cash_fen", 0), 0) // 100)

    def _forecast(self, obs):
        sf = obs.get("seat_forecast") or []
        out = []
        for d in range(4):
            day = []
            for s in range(3):
                row = [0, 0]
                try:
                    arr = sf[d][s]
                    row[0] = max(0, _i(arr[0], 0))
                    row[1] = max(0, _i(arr[1], 0))
                except Exception:
                    pass
                day.append(row)
            out.append(day)
        return out

    @staticmethod
    def _session(meal_i):
        return 0 if meal_i == 0 else 1

    def _cap_orders(self, sf, si, mi):
        sess = self._session(mi)
        seats = 0
        for d in range(4):
            seats += sf[d][si][sess]
        return seats / float(SEATS[MEALS[mi]])

    def _district(self, obs, si):
        arr = obs.get("district_index") or [100, 100, 100]
        return max(1.0, _f(arr[si], 100.0)) if si < len(arr) else 100.0

    def _peer(self, obs, mi):
        arr = obs.get("peer_prices_yuan") or []
        if isinstance(arr, (list, tuple)) and mi < len(arr):
            return max(1, _i(arr[mi], REGULAR[MEALS[mi]]))
        return REGULAR[MEALS[mi]]

    def _peer_active(self, obs, mi):
        arr = obs.get("peer_through_day") or []
        if isinstance(arr, (list, tuple)) and mi < len(arr):
            return _i(arr[mi], 0) >= self.round
        return False

    def _weekday_factor(self, si, mi, day):
        wd = (day - 1) % 7
        weekend = wd >= 5
        if mi == 0:
            if si == 0:
                return 0.70 if weekend else 1.10
            if si == 1:
                return 1.10 if weekend else 0.95
            return 1.00 if weekend else 0.95
        if si == 0:
            return 0.70 if weekend else 1.00
        if si == 1:
            return 1.20 if weekend else 1.00
        return 1.10 if weekend else 1.00

    def _window_factor(self, si, mi):
        total = 0.0
        for d in range(1, 5):
            total += self._weekday_factor(si, mi, self.round + d)
        return total / 4.0

    def _base_demand(self, obs, si, mi, sf):
        cap = self._cap_orders(sf, si, mi)
        if cap <= 0.01:
            return 0.0
        meal = MEALS[mi]
        frac = {"lunch": 0.60, "dinner": 0.45, "party": 0.30}[meal]
        base = cap * frac
        base *= self._district(obs, si) / 100.0
        base *= STORE_MEAL[si][mi]
        base *= self.slot_ratio[si][self._session(mi)]
        base *= self._window_factor(si, mi)
        return _clamp(base, 0.0, cap * 1.25)

    def _predict(self, obs, sf, si, mi, price, media):
        meal = MEALS[mi]
        base = self._base_demand(obs, si, mi, sf)
        if base <= 0.0:
            return 0.0, 0.0
        reg = REGULAR[meal]
        peer = self._peer(obs, mi)
        if self._peer_active(obs, mi):
            ref = 0.55 * peer + 0.45 * reg
        else:
            ref = float(reg)
        if ref <= 0:
            ref = float(reg)
        price_eff = (price / ref) ** (-1.10)
        media_eff = 1.0 + 0.40 * math.log1p(max(0.0, media) / 50.0)
        cap = self._cap_orders(sf, si, mi)
        d = base * price_eff * media_eff
        return max(0.0, min(d, cap * 1.6 + 1.0)), base

    def _learn(self, obs):
        r = obs.get("receipt")
        if not isinstance(r, dict) or not r or not self.last_action:
            return
        sold = _i(r.get("sold", 0), 0)
        if self.last_pred > 0.0:
            a = self.last_action
            si = STORES.index(a.get("store", "office"))
            mi = MEALS.index(a.get("meal", "lunch"))
            sess = self._session(mi)
            limit = _i(a.get("limit", 0), 0)
            if sold < limit * 0.98:
                ratio = sold / self.last_pred if self.last_pred > 0.0 else 1.0
                ratio = _clamp(ratio, 0.25, 2.5)
                self.slot_ratio[si][sess] = _clamp(
                    self.slot_ratio[si][sess] * (ratio ** 0.40), 0.25, 2.5)
            elif self.last_pred < sold:
                ratio = _clamp(sold / self.last_pred, 1.0, 2.5)
                self.slot_ratio[si][sess] = _clamp(
                    self.slot_ratio[si][sess] * (ratio ** 0.40), 0.25, 2.5)

        visits = r.get("visits")
        total_visits = sum(_i(x) for x in visits[:3]) if isinstance(visits, (list, tuple)) else 0
        if total_visits > 0:
            rr = _i(r.get("repeat_orders", 0), 0) / float(total_visits)
            rr = _clamp(rr, 0.0, 0.50)
            self.repeat_rate = 0.80 * self.repeat_rate + 0.20 * rr
        disp = r.get("displaced")
        disp_total = 0
        if isinstance(disp, (list, tuple)):
            for row in disp:
                if isinstance(row, (list, tuple)):
                    disp_total += sum(_i(x) for x in row[:2])
        if total_visits > 0:
            seats_used = total_visits * 2.0 + _i(r.get("repeat_orders", 0), 0)
            if seats_used > 0:
                dr = _clamp(disp_total / seats_used, 0.0, 1.0)
                self.disp_rate = 0.80 * self.disp_rate + 0.20 * dr

    def decide(self, observation):
        obs = observation if isinstance(observation, dict) else {}
        self.round = _i(obs.get("round", 1), 1)
        if self.round > 1:
            self._learn(obs)

        cash = self._cash_yuan(obs)
        sf = self._forecast(obs)

        media_options = [0]
        for frac in (0.01, 0.025, 0.05):
            v = int(cash * frac)
            if v >= 1:
                media_options.append(v)
        media_options = sorted(set(media_options))

        best = None
        best_val = -1e100
        for si in range(3):
            for mi, meal in enumerate(MEALS):
                sess = self._session(mi)
                last = self.slot_last[si][sess]
                if last > 0 and self.round - last < 4:
                    continue
                cap = self._cap_orders(sf, si, mi)
                if cap < 0.5:
                    continue
                reg = REGULAR[meal]
                peer = self._peer(obs, mi)
                anchor = peer if self._peer_active(obs, mi) else reg
                max_price = max(reg, min(anchor, int(reg * 1.25))) + 1
                prices = set()
                for m in (0.85, 0.92, 0.97, 1.0, 1.03, 1.06):
                    prices.add(int(round(anchor * m)))
                for m in (0.90, 0.95, 1.0, 1.05, 1.10, 1.15):
                    prices.add(int(round(reg * m)))
                prices.add(anchor - 1)
                prices.add(anchor)
                prices.add(anchor + 1)
                prices = sorted({max(FLOOR[meal], min(max_price, p)) for p in prices})
                limit = max(1, int(cap * 0.95))
                for price in prices:
                    if price < FLOOR[meal]:
                        continue
                    unit = price * (1.0 - CHANNEL) - KITCHEN[meal]
                    for media in media_options:
                        dmd, base = self._predict(obs, sf, si, mi, price, media)
                        redeemed = min(dmd, float(limit))
                        repeat = self.repeat_rate * redeemed
                        seats_used = redeemed * SEATS[meal] + repeat
                        displace = self.disp_rate * seats_used * DISPLACE
                        val = redeemed * unit + repeat * REPEAT_NET - float(media) - displace
                        if val > best_val:
                            best_val = val
                            best = (si, mi, price, media, limit, dmd)

        if best is None:
            action = {"store": "office", "meal": "lunch", "content": "menu",
                      "price_yuan": 49, "media_yuan": 0, "limit": 0, "network": False}
            self.last_action = dict(action)
            self.last_pred = 0.0
            return action

        si, mi, price, media, limit, dmd = best
        meal = MEALS[mi]
        action = {
            "store": STORES[si],
            "meal": meal,
            "content": PREFERRED_CONTENT[meal],
            "price_yuan": int(price),
            "media_yuan": int(min(media, cash)),
            "limit": int(limit),
            "network": False,
        }
        self.slot_last[si][self._session(mi)] = self.round
        self.last_action = dict(action)
        # Recompute prediction for the selected action for next-day learning.
        self.last_pred, _ = self._predict(obs, sf, si, mi, price, media)
        return action


_STRATEGY = None

def decide(observation):
    global _STRATEGY
    if _STRATEGY is None:
        _STRATEGY = Strategy()
    return _STRATEGY.decide(observation)
