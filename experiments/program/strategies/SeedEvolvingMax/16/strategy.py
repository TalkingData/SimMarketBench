#!/usr/bin/env python3
"""Adaptive weekly strategy for the instant-retail merchant project.

The planner deliberately uses worst-case (all recruitment succeeds) cash and
hour accounting.  It only uses information exposed in the weekly observation.
"""

import math
import statistics

VERSION = 1
VISIT_FEN = 8000
SETUP_FEN = 20000
SUPPORT_FEN = 10000
BORROW_FEN = 2000       # 20 yuan per hour
MOVE_FEN = 300          # 3 yuan per hour
SHIFT_FEN = 6000        # 60 yuan
SHIFT_CAPACITY = 20
ORDER_NET_FEN = 500     # 8 receivable - 3 rider cost

MEM = {
    "last_round": 0,
    "offers": {},       # id -> [round, bonus, per_order]
    "failures": {},     # id -> unanswered recent offers
    "accepted": [],     # (round, bonus, per_order, id)
    "outcomes": [],
    "conversion_cal": 1.0,
    "q_pending": {},
    "q_obs": [],
    "asked": [],
    "order_history": [],
    "history": {},       # id -> recent observed performance tuples
    "last_error": "",
    "last_dispatch": {},
}


def _median(xs, default=0):
    xs = [int(x) for x in xs if x is not None]
    if not xs:
        return default
    try:
        return int(round(statistics.median(xs)))
    except Exception:
        return xs[len(xs) // 2]


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _band_mid(b, default=None):
    if isinstance(b, (list, tuple)) and len(b) >= 2:
        try:
            lo, hi = int(b[0]), int(b[1])
            if hi >= lo:
                return (lo + hi) / 2.0
        except Exception:
            pass
    return default


def _district_index(d):
    try:
        return (_district_number(d) - 1) // 6
    except Exception:
        return 0


def _district_number(d):
    return int(str(d).replace("D", "").strip())


def _empty_metrics():
    return {
        "R": 0, "D": 0, "S": 0, "M": 0, "A": 0,
        "K": 0, "B": 0, "need": 0.0, "rider_need": 0.0,
    }


def _remember_outcomes(obs):
    """Use this week's roster to evaluate offers made last week."""
    t = int(obs.get("round", 1))
    merchants = obs.get("merchants") or []
    by_id = {int(m.get("id", 0)): m for m in merchants if isinstance(m, dict)}
    offers = MEM["offers"]
    for mid, off in list(offers.items()):
        if len(off) < 4 or off[3]:
            continue
        rnd, bonus, per_order, evaluated = off[0], off[1], off[2], off[3]
        if rnd != t - 1:
            continue
        m = by_id.get(mid)
        if not m:
            continue
        off[3] = True
        success = bool(m.get("joined")) or int(m.get("activation_week") or 0) >= t
        predicted = float(off[4]) if len(off) >= 5 else 0.5
        MEM.setdefault("outcomes", []).append((predicted, 1 if success else 0))
        if len(MEM["outcomes"]) > 800:
            MEM["outcomes"] = MEM["outcomes"][-800:]
        recent = MEM["outcomes"][-120:]
        if len(recent) >= 12:
            expected = sum(x[0] for x in recent)
            actual = sum(x[1] for x in recent)
            MEM["conversion_cal"] = _clip((actual + 3.0) / (expected + 3.0), 0.65, 1.45)
        if success:
            MEM["failures"][mid] = 0
            MEM["accepted"].append((t, int(bonus), int(per_order), mid))
            if len(off) >= 7 and float(off[5]) > 0.5:
                MEM.setdefault("q_pending", {})[str(mid)] = [
                    int(t), float(off[5]), str(off[6])]
        else:
            MEM["failures"][mid] = int(MEM["failures"].get(mid, 0)) + 1
    # Asked-bonus observations are useful even for merchants not selected.
    for m in merchants:
        a = m.get("requested_bonus_yuan")
        if isinstance(a, int) and not isinstance(a, bool) and a >= 0:
            MEM["asked"].append(int(a))
    if len(MEM["asked"]) > 1500:
        MEM["asked"] = MEM["asked"][-1500:]
    if len(MEM["accepted"]) > 1000:
        MEM["accepted"] = MEM["accepted"][-1000:]


def _update_q_calibration(obs):
    pending = MEM.get("q_pending") or {}
    if not pending:
        return
    t = int(obs.get("round") or 1)
    by_id = {int(m.get("id") or 0): m for m in (obs.get("merchants") or [])}
    obs_list = MEM.setdefault("q_obs", [])
    for key, rec in list(pending.items()):
        try:
            mid = int(key)
            offer_t, pred_q, cat = int(rec[0]), float(rec[1]), str(rec[2])
            m = by_id.get(mid)
            if not m:
                del pending[key]
                continue
            age = t - offer_t
            orders = int(m.get("last_orders") or 0)
            consec = int(m.get("consecutive_weeks") or 0)
            if orders > 0 and (consec >= 2 or age >= 3):
                ratio = _clip(orders / max(1.0, pred_q), 0.15, 3.0)
                obs_list.append((t, int(round(100 * ratio)), cat, mid))
                del pending[key]
            elif age >= 5:
                # No usable positive order observation in the activation
                # window; do not turn missing data into a zero estimate.
                del pending[key]
        except Exception:
            pending.pop(key, None)
    if len(obs_list) > 500:
        del obs_list[:-500]


def _build_metrics(obs):
    cells = obs.get("cells") or []
    metrics = {}
    cell_info = {}
    for c in cells:
        if not isinstance(c, dict):
            continue
        d = str(c.get("district", "D01"))
        s = str(c.get("slot", "day"))
        K = int(c.get("rider_capacity") or 0)
        B = int(c.get("scheduled_riders") or 0)
        cell_info[(d, s)] = {"K": K, "B": B}
        for catrow in c.get("categories") or []:
            if not isinstance(catrow, dict):
                continue
            cat = str(catrow.get("category", "grocery"))
            z = _empty_metrics()
            z["K"] = K
            z["B"] = B
            z["R"] = int(catrow.get("requests") or 0)
            z["D"] = int(catrow.get("delivered") or 0)
            z["S"] = int(catrow.get("stockouts") or 0)
            z["M"] = int(catrow.get("rider_misses") or 0)
            z["A"] = int(catrow.get("scheduled_stock") or 0)
            metrics[(d, s, cat)] = z
    return metrics, cell_info


def _available_weekly(m, cap):
    rb = _band_mid(m.get("reserved_band"))
    if rb is None:
        riv = _band_mid(m.get("rival_orders_band"))
        if riv is not None:
            rb = 0.65 * riv
        else:
            rb = 0.35 * cap
    return _clip(cap - rb, 0.0, float(cap))


def _estimate_q(m, cap, med_margin, med_cap):
    cap = float(cap)
    if cap <= 0:
        return 0.0
    mid = int(m.get("id") or 0)
    avail = _available_weekly(m, cap)
    margin = float(m.get("unit_margin_fen") or 0)
    rel = margin / max(1.0, float(med_margin))
    # Willingness to allocate stock rises with merchant contribution.  The
    # range is deliberately smooth because capacity bands are noisy.
    rate = _clip(0.27 + 0.18 * rel, 0.22, 0.72)
    q = avail * rate
    try:
        qobs = MEM.get("q_obs") or []
        cat = str(m.get("category") or "")
        gr = [float(x[1]) for x in qobs[-80:] if len(x) >= 2]
        global_ratio = _median(gr, 100) / 100.0 if gr else 1.0
        cr = [float(x[1]) for x in qobs[-120:] if len(x) >= 3 and str(x[2]) == cat]
        if len(cr) >= 4:
            cat_ratio = _median(cr[-40:], 100) / 100.0
            ratio = (len(cr) * cat_ratio + 4.0 * global_ratio) / (len(cr) + 4.0)
        else:
            ratio = global_ratio
        q *= _clip(float(ratio), 0.45, 1.80)
    except Exception:
        pass
    hist = MEM.get("history", {}).get(mid) or []
    recent_orders = []
    recent_listed = []
    for rec in hist[-4:]:
        if len(rec) >= 3:
            recent_orders.append(float(rec[1]))
            recent_listed.append(float(rec[2]))
    last_orders = int(m.get("last_orders") or 0)
    listed = int(m.get("last_listed_units") or 0)
    if last_orders > 0:
        typical = 0.65 * last_orders + 0.35 * (_median(recent_orders[:-1], last_orders) if len(recent_orders) > 1 else last_orders)
        q = max(q * 0.55, 0.88 * typical)
    elif listed > 0:
        # Listed but unsold stock is weak evidence of sellable volume.
        q = max(q * 0.70, 0.22 * listed)
    elif m.get("status") in ("dormant", "expired"):
        q *= 0.55
    lifetime = int(m.get("lifetime_orders") or 0)
    if m.get("status") == "expired" and lifetime == 0:
        q *= 0.25
    consec = int(m.get("consecutive_weeks") or 0)
    if consec >= 2 and last_orders > 0:
        q *= 1.0 + min(0.20, 0.03 * consec)
    riv = _band_mid(m.get("rival_orders_band"))
    if riv is not None and cap > 0:
        q *= 1.0 + 0.08 * _clip(riv / cap, 0.0, 1.0)
    return _clip(q, 0.0, cap)


def _expected_horizon(t, m=None):
    # Opening week can produce deliveries in weeks 1/2 and then continue to
    # week 12.  Allow about half a week for onboarding delay.
    # Signing in week t is followed by activation in t+1 or t+2.  Count
    # remaining selling weeks after an average 1.5-week lag.
    h = max(0.0, 11.35 - float(t))
    if h <= 0:
        return 0.0
    if m is not None:
        margin = int(m.get("unit_margin_fen") or 0)
        if margin < 160:
            h *= 0.62
        elif margin < 240:
            h *= 0.80
        elif margin < 320:
            h *= 0.92
        profit = int(m.get("last_own_profit_fen") or 0)
        if profit < 0:
            h *= 0.80
        if m.get("status") == "expired":
            h *= 0.80
    return h


def _subsidy_net(gross_orders_per_week, h, per_order=1):
    """Platform net after merchant order subsidy (only first two weeks)."""
    subsidized_weeks = min(2.0, max(0.0, h))
    plain_weeks = max(0.0, h - subsidized_weeks)
    return gross_orders_per_week * (subsidized_weeks * (5.0 - per_order) +
                                    plain_weeks * 5.0)

class Planner:
    def __init__(self, obs, metrics, cell_info):
        self.obs = obs
        self.t = int(obs.get("round") or 1)
        self.merchants = [m for m in (obs.get("merchants") or []) if isinstance(m, dict)]
        self.by_id = {int(m.get("id", 0)): m for m in self.merchants}
        self.metrics = metrics
        self.cell_info = cell_info
        self.staff = [int(x) for x in (obs.get("staffing") or [320, 320, 320])]
        while len(self.staff) < 3:
            self.staff.append(320)
        self.staff = self.staff[:3]
        self.available = max(0, int(obs.get("available_cash_fen") or 0))
        # Leave a tiny integer cushion for implementation-dependent validation.
        self.budget = self.available - min(100, self.available // 100)
        self.field_limit = min(960, int(obs.get("field_hours") or 0))
        self.hours = [0, 0, 0]
        self.recruit_cash = 0
        self.support_cash = 0
        self.dispatch_cash = 0
        self.recruits = []       # plan dicts
        self.supports = []       # (id, kind or None)
        self.supported_ids = set()
        self.dispatch = {}       # (d,s) -> shifts
        self.prev_shifts = int((obs.get("last_receipt") or {}).get("shifts") or 0)
        caps = [int(m.get("weekly_capacity") or 0) for m in self.merchants]
        margins = [int(m.get("unit_margin_fen") or 0) for m in self.merchants]
        self.med_cap = max(1, _median(caps, 40))
        self.med_margin = max(1, _median(margins, 300))
        self.ask_global = _median(MEM["asked"], 80)
        self.ask_by_cat = {}
        for cat in ("grocery", "fresh", "beverage", "care", "home", "pet"):
            vals = []
            for m in self.merchants:
                if m.get("category") != cat:
                    continue
                a = m.get("requested_bonus_yuan")
                if isinstance(a, int) and not isinstance(a, bool) and a >= 0:
                    vals.append(a)
            if len(vals) >= 3:
                self.ask_by_cat[cat] = _median(vals, self.ask_global)
        self.accepted_global = _median([x[1] for x in MEM["accepted"][-80:]], -1)
        self.conv_cal = float(MEM.get("conversion_cal", 1.0) or 1.0)
        self.ask_values = [int(x) for x in MEM.get("asked", []) if int(x) >= 0]
        self.ask_cat_values = {}
        for m in self.merchants:
            a = m.get("requested_bonus_yuan")
            if isinstance(a, int) and not isinstance(a, bool) and a >= 0:
                self.ask_values.append(a)
                self.ask_cat_values.setdefault(str(m.get("category")), []).append(a)
        self.q = {}
        self.cc = {}
        for m in self.merchants:
            mid = int(m.get("id") or 0)
            cap = int(m.get("weekly_capacity") or 0)
            self.q[mid] = _estimate_q(m, cap, self.med_margin, self.med_cap)
            key = self._cc(m)
            self.cc[mid] = key
        self.reactivated = {}   # cc -> expected extra weekly supply from supports
        self.support_stock_lift = {}
        self._prepare_needs()

    def _cc(self, m):
        return (str(m.get("district", "D01")), str(m.get("slot", "day")),
                str(m.get("category", "grocery")))

    def _active_listed_by_cc(self):
        out = {}
        for m in self.merchants:
            if not bool(m.get("joined")):
                continue
            status = m.get("status")
            if status not in ("active", "onboarding"):
                continue
            key = self._cc(m)
            out[key] = out.get(key, 0.0) + float(m.get("last_listed_units") or 0)
        return out

    def _prepare_needs(self):
        active_listed = self._active_listed_by_cc()
        # First infer this week's cell-level capacity delta versus last week.
        # It is shared by all six categories and must not be subtracted from
        # each category independently.
        cell_delta = {}
        for (d, slot), ci in self.cell_info.items():
            K = int(ci.get("K") or 0)
            B = int(ci.get("B") or 0)
            prev_map = MEM.get("last_dispatch") or {}
            ps = int(prev_map.get(d + "|" + slot, prev_map.get((d, slot), 0)) or 0)
            if not prev_map and self.prev_shifts > 0:
                excess = max(0, K - B)
                ps = min(4, int(round(excess / float(SHIFT_CAPACITY))))
            prev_base = max(0, K - SHIFT_CAPACITY * ps)
            if self.t == 1:
                delta = 0.75 * (B - K)
            elif B < prev_base:
                delta = 0.85 * (B - prev_base)
            else:
                delta = 0.85 * (B - prev_base)
            cell_delta[(d, slot)] = delta
        cell_misses = {}
        cell_delivered = {}
        for key, z in self.metrics.items():
            d, slot, cat = key
            cell_misses[(d, slot)] = cell_misses.get((d, slot), 0.0) + float(z["M"])
            cell_delivered[(d, slot)] = cell_delivered.get((d, slot), 0.0) + float(z["D"])
        repeat_rate = 0.0
        rec = (self.obs.get("last_receipt") or {})
        total_prev_orders = float(rec.get("orders") or 0)
        if total_prev_orders > 0:
            repeat_rate = _clip(float(rec.get("repeat_orders") or 0) / total_prev_orders, 0.0, 0.85)
        for key, z in self.metrics.items():
            d, slot, cat = key
            # Requests not lost to rider shortage, less current original
            # stock and listed stock of previously recruited stores, approximate
            # the stock gap that another merchant can fill.
            supply = float(z["A"]) + active_listed.get(key, 0.0)
            raw_need = max(0.0, float(z["D"] + z["S"]) - supply)
            growth = 0.025 + 0.045 * repeat_rate
            z["supply"] = supply
            z["need"] = raw_need * 1.08 + growth * float(z["D"])
            M = float(z["M"])
            mtot = max(1.0, cell_misses.get((d, slot), 0.0))
            delta = cell_delta.get((d, slot), 0.0)
            if delta >= 0:
                total_miss = max(0.0, mtot - delta)
                share = M / mtot if mtot > 0 else 0.0
                z["rider_need"] = _clip(total_miss * share, 0.0,
                                         float(max(z["R"], z["M"], 1)))
            else:
                # A capacity cut can turn some previously delivered orders
                # into misses; cap the added misses by prior deliveries.
                dtot = max(1.0, cell_delivered.get((d, slot), 0.0))
                extra = min(-delta, dtot)
                total_miss = mtot + extra
                if mtot > 0:
                    share = M / mtot
                else:
                    share = float(z["D"]) / dtot
                z["rider_need"] = _clip(total_miss * share, 0.0,
                                         float(max(z["R"], z["M"], z["D"], 1)))

    def _borrow(self, hours=None):
        h = self.hours if hours is None else hours
        return sum(max(0, h[i] - self.staff[i]) for i in range(3))

    def _fixed_cost(self):
        return (self.recruit_cash + self.support_cash + self.dispatch_cash +
                BORROW_FEN * self._borrow())

    def _marginal_borrow_yuan(self, d, hours):
        if hours <= 0:
            return 0.0
        old = max(0, self.hours[d] - self.staff[d])
        new = max(0, self.hours[d] + hours - self.staff[d])
        return float(BORROW_FEN * max(0, new - old)) / 100.0

    def _can_add_hours(self, d, dh):
        if dh <= 0:
            return True
        if sum(self.hours) + dh > self.field_limit:
            return False
        return True

    def _try_spend(self, extra_cash, new_hours):
        old_borrow = self._borrow()
        d = 0
        return True

    def _add_support(self, m, kind=None, paired=False):
        mid = int(m.get("id") or 0)
        if mid in self.supported_ids:
            return False
        d = _district_index(m.get("district"))
        sh = max(1, int(m.get("support_hours") or 1))
        if not self._can_add_hours(d, sh):
            return False
        old_borrow = self._borrow()
        old_cost = self._fixed_cost()
        new_hours = list(self.hours)
        new_hours[d] += sh
        new_borrow = self._borrow(new_hours)
        new_cost = old_cost + SUPPORT_FEN + BORROW_FEN * (new_borrow - old_borrow)
        if new_cost > self.budget:
            return False
        self.hours = new_hours
        self.support_cash += SUPPORT_FEN
        self.supported_ids.add(mid)
        self.supports.append((mid, kind))
        return True

    def _add_recruit(self, m, bonus, per_order, support_kind):
        mid = int(m.get("id") or 0)
        if any(x["id"] == mid for x in self.recruits):
            return False
        if mid in self.supported_ids:
            return False
        d = _district_index(m.get("district"))
        vh = max(1, int(m.get("visit_hours") or 1))
        sh = max(1, int(m.get("support_hours") or 1)) if support_kind is not False else 0
        dh = vh + sh
        if not self._can_add_hours(d, dh):
            return False
        cap = max(0, int(m.get("weekly_capacity") or 0))
        weeks = 2 if self.t <= 10 else (1 if self.t == 11 else 0)
        incentive = per_order * 100 * cap * weeks
        direct = VISIT_FEN + SETUP_FEN + bonus * 100 + incentive
        if support_kind is not False:
            direct += SUPPORT_FEN
        old_borrow = self._borrow()
        old_cost = self._fixed_cost()
        new_hours = list(self.hours)
        new_hours[d] += dh
        new_borrow = self._borrow(new_hours)
        new_cost = old_cost + direct + BORROW_FEN * (new_borrow - old_borrow)
        if new_cost > self.budget:
            return False
        self.hours = new_hours
        self.recruit_cash += direct - (SUPPORT_FEN if support_kind is not False else 0)
        if support_kind is not False:
            self.support_cash += SUPPORT_FEN
            self.supported_ids.add(mid)
        self.recruits.append({"id": mid, "bonus": int(bonus),
                              "per": int(per_order), "support": support_kind,
                              "cash": direct, "hours": dh})
        return True

    def _dispatch_candidates(self, extra=None):
        """Return marginal shift opportunities, best first.

        Existing shifts are subtracted first so repeated calls do not count
        the same rider misses twice.  Within a cell, shift values are
        non-increasing and each prefix is valid.
        """
        out = []
        extra = extra or {}
        for (d, s), ci in self.cell_info.items():
            n = 0.0
            delivered_total = 0.0
            for (dd, ss, cat), z in self.metrics.items():
                if dd == d and ss == s:
                    rn = float(z.get("rider_need") or 0)
                    supply = float(z.get("supply", z.get("D", 0)) or 0)
                    denom = float(z.get("D", 0)) + float(z.get("M", 0))
                    stock_factor = _clip(supply / max(1.0, denom), 0.15, 1.0)
                    n += rn * stock_factor
                    delivered_total += float(z.get("D") or 0)
            incremental_stock = max(0.0, float(extra.get((d, s), 0.0)))
            slack = max(0.0, float(ci.get("B") or 0) - delivered_total)
            n += max(0.0, incremental_stock - 0.85 * slack)
            n = max(0.0, n)
            already = int(self.dispatch.get((d, s), 0))
            remaining = max(0.0, n - SHIFT_CAPACITY * already)
            j = already
            while j < 80:
                orders = min(float(SHIFT_CAPACITY), remaining)
                if orders <= 0:
                    break
                net = orders * ORDER_NET_FEN - SHIFT_FEN
                if net < 1500:  # about 15 filled orders per 20-order shift
                    break
                out.append((net, d, s, j))
                remaining -= orders
                j += 1
                if remaining <= 0:
                    break
        out.sort(key=lambda x: (-x[0], x[1], x[2], x[3]))
        return out

    def add_dispatch(self, extra=None):
        used = sum(self.dispatch.values())
        limit = min(80, int(self.obs.get("dispatch_shifts") or 0))
        for net, d, s, j in self._dispatch_candidates(extra):
            if used >= limit:
                break
            old_cost = self._fixed_cost()
            if old_cost + SHIFT_FEN > self.budget:
                continue
            self.dispatch[(d, s)] = self.dispatch.get((d, s), 0) + 1
            self.dispatch_cash += SHIFT_FEN
            used += 1

    def _preferred_kind(self, m):
        req = m.get("service_request")
        if req in ("assortment", "picking"):
            return req
        z = self.metrics.get(self.cc.get(int(m.get("id") or 0)))
        if z and float(z.get("rider_need") or 0) > 1.15 * float(z.get("need") or 0):
            return "picking"
        return "assortment"

    def _support_plan(self, m):
        """Return (kind, lift, horizon, priority) or None.

        kind is None for ordinary support, otherwise assortment/picking.
        """
        status = m.get("status")
        req = m.get("service_request")
        q = self.q.get(int(m.get("id") or 0), 0.0)
        H = _clip(13 - self.t, 0, 9)
        if H <= 0:
            return None
        if status == "dormant":
            if req in ("assortment", "picking"):
                kind = req
            else:
                kind = None
            lift = 0.80
            horizon = max(1, min(6, H))
            return kind, lift, horizon, 1000 + q * 5
        if status not in ("active", "onboarding"):
            return None
        if req in ("assortment", "picking"):
            kind = req
            lift = 0.52 if req == "assortment" else 0.42
            horizon = 1.0 + 0.35 * max(0, min(6, H) - 1)
            priority = 800 + q
            # A request is explicit evidence that this intervention matters.
            return kind, lift, horizon, priority
        profit = int(m.get("last_own_profit_fen") or 0)
        until = int(m.get("contract_until") or 0)
        activation = int(m.get("activation_week") or 0)
        if until <= self.t + 1 and (profit < 1500 or (profit < 4000 and q >= 22)):
            # A 100-yuan visit can preserve a productive store for several
            # further weekly contracts.  Low recent own-profit is the best
            # available signal that non-renewal risk is elevated.
            kind = self._preferred_kind(m)
            return kind, 0.30, max(1.0, min(7.0, H)), 850 + q
        if profit < 0 and until <= self.t + 2:
            kind = self._preferred_kind(m)
            return kind, 0.30, max(2.0, min(6.0, H)), 700 + q
        if profit < 0 and q >= 20:
            kind = self._preferred_kind(m)
            return kind, 0.24, max(2.0, min(5.0, H)), 650 + q
        if int(m.get("last_orders") or 0) == 0 and q >= 28:
            kind = self._preferred_kind(m)
            return kind, 0.30, max(1.5, min(4.0, H)), 600 + q
        if activation >= self.t - 1 and q >= 18 and self.t <= 9:
            return None, 0.18, min(1.2, H), 400 + q
        return None

    def add_standalone_supports(self):
        growth_left = {}
        qsum = {}
        for m in self.merchants:
            if bool(m.get("joined")) or m.get("status") not in ("prospect", "expired"):
                continue
            mid = int(m.get("id") or 0)
            key = self.cc.get(mid)
            if key is not None:
                qsum[key] = qsum.get(key, 0.0) + self.q.get(mid, 0.0)
        for key, val in qsum.items():
            # A small segment-level allowance for assortment-induced demand
            # and repeat creation.  It is shared by all candidates.
            growth_left[key] = 0.055 * val
        candidates = []
        for m in self.merchants:
            mid = int(m.get("id") or 0)
            if mid in self.supported_ids:
                continue
            plan = self._support_plan(m)
            if not plan:
                continue
            kind, lift, horizon, priority = plan
            q = self.q[mid]
            if q <= 0:
                continue
            last_sup = int(m.get("last_support_week") or 0)
            if last_sup >= self.t - 1 and m.get("status") != "dormant":
                # Allow at least one clear week between interventions unless
                # the store was dormant and has just been reactivated.
                continue
            inc = q * lift
            # Remove any current per-order subsidy from expected net value.
            p = 0
            off = MEM["offers"].get(mid)
            if off and self.t - int(off[0]) <= 2:
                p = int(off[2])
            hh = float(horizon)
            subsidy_weeks = 0
            activation = int(m.get("activation_week") or 0)
            if activation and self.t - activation < 2:
                subsidy_weeks = min(2, max(0, 2 - (self.t - activation)))
            elif MEM["offers"].get(mid) and self.t - int(MEM["offers"][mid][0]) < 2:
                subsidy_weeks = 2 - (self.t - int(MEM["offers"][mid][0]))
            subsidy_weeks = max(0, min(2, subsidy_weeks, hh))
            gross_yuan = inc * (subsidy_weeks * (5.0 - p) +
                                max(0.0, hh - subsidy_weeks) * 5.0)
            d = _district_index(m.get("district"))
            sh = max(1, int(m.get("support_hours") or 1))
            # Approximate marginal borrowing cost for ranking/filtering.
            borrow_yuan = self._marginal_borrow_yuan(d, sh)
            if gross_yuan < 100.0 + borrow_yuan + 15.0:
                continue
            score = (gross_yuan - 100.0 - borrow_yuan) / max(1.0, sh)
            candidates.append((score, priority, mid, kind, q, inc))
        candidates.sort(key=lambda x: (-x[0], -x[1], x[2]))
        for score, priority, mid, kind, q, inc in candidates:
            m = self.by_id[mid]
            if self._add_support(m, kind):
                key = self.cc[mid]
                if m.get("status") == "dormant":
                    self.reactivated[key] = self.reactivated.get(key, 0.0) + q
                else:
                    self.support_stock_lift[key] = self.support_stock_lift.get(key, 0.0) + inc * 0.5

    def _predicted_bonus(self, m):
        cat = str(m.get("category") or "grocery")
        base = self.ask_by_cat.get(cat, self.ask_global)
        if self.accepted_global >= 0:
            base = int(round(0.45 * base + 0.55 * self.accepted_global))
        cap = int(m.get("weekly_capacity") or 0)
        if cap > self.med_cap * 2:
            base = int(round(base * 1.10))
        return max(0, base)

    def _offer_bonus(self, m):
        mid = int(m.get("id") or 0)
        asked = m.get("requested_bonus_yuan")
        if not isinstance(asked, int) or isinstance(asked, bool) or asked < 0:
            asked = None
        prev = MEM["offers"].get(mid)
        fails = int(MEM["failures"].get(mid, 0))
        base = int(asked) if asked is not None else self._predicted_bonus(m)
        if prev and fails > 0:
            prev_bonus = int(prev[1])
            # Each rejected round reveals a higher reservation value.
            bumped = int(round(prev_bonus * (1.0 + 0.30 * min(fails, 4)) +
                               15 * min(fails, 4)))
            base = max(base, bumped)
        if m.get("status") == "expired" and prev and fails == 0:
            base = max(base, int(prev[1]))
        return max(0, int(base)), asked is not None

    def _cell_rider_pressure(self, key, q):
        d, s, cat = key
        z = self.metrics.get(key)
        if not z:
            return 0.0
        n = float(z.get("rider_need") or 0)
        d, slot, cat = key
        n = max(0.0, n - SHIFT_CAPACITY * int(self.dispatch.get((d, slot), 0)))
        slack = max(0.0, float(z["B"]) - float(z["D"]))
        structural = max(0.0, float(z["S"]) - slack)
        n += 0.30 * structural
        return 3.0 * _clip(n / max(1.0, q), 0.0, 1.0)

    def _bonus_probability(self, m, bonus, explicit, fails, prev_bonus):
        if explicit:
            p = 0.90
            if fails:
                p *= max(0.62, 1.0 - 0.05 * fails)
            return p
        cat = str(m.get("category") or "")
        vals = list(self.ask_cat_values.get(cat) or [])
        if len(vals) < 5:
            vals = list(self.ask_values)
        vals = [v for v in vals if v >= 0]
        if not vals:
            return 0.48
        if prev_bonus > 0 and fails > 0:
            conditional = [v for v in vals if v > prev_bonus]
            if len(conditional) >= 2:
                below = sum(1 for v in conditional if v <= bonus)
                cdf = (below + 0.5) / (len(conditional) + 1.0)
                p = 0.22 + 0.68 * _clip(cdf, 0.0, 1.0)
            else:
                p = 0.34
            p *= max(0.72, 1.0 - 0.035 * max(0, fails - 1))
        else:
            below = sum(1 for v in vals if v <= bonus)
            cdf = (below + 0.5) / (len(vals) + 1.0)
            p = 0.25 + 0.65 * _clip(cdf, 0.0, 1.0)
        rel_margin = float(m.get("unit_margin_fen") or 0) / max(1.0, float(self.med_margin))
        rel_cap = float(m.get("weekly_capacity") or 0) / max(1.0, float(self.med_cap))
        p *= _clip(0.86 + 0.14 * rel_margin, 0.78, 1.20)
        p *= _clip(1.06 - 0.06 * rel_cap, 0.88, 1.08)
        return _clip(p * self.conv_cal, 0.08, 0.96)

    def _bonus_options(self, m, base, explicit, fails):
        mid = int(m.get("id") or 0)
        prev = MEM["offers"].get(mid)
        prev_bonus = int(prev[1]) if prev and fails > 0 else 0
        if explicit:
            return [max(0, int(base))], prev_bonus
        cat = str(m.get("category") or "")
        vals = list(self.ask_cat_values.get(cat) or [])
        if len(vals) < 5:
            vals = list(self.ask_values)
        vals = sorted(set(int(v) for v in vals if v >= 0))
        options = {max(0, int(base))}
        if prev_bonus:
            options.add(int(prev_bonus + max(15, round(0.18 * prev_bonus + 10))))
            options.add(int(round(prev_bonus * 1.40 + 25)))
        if vals:
            for q in (0.35, 0.50, 0.65, 0.78, 0.88):
                idx = min(len(vals) - 1, max(0, int(q * (len(vals) - 1))))
                options.add(vals[idx])
        else:
            options.update([0, 50, 100, 180, 300])
        if prev_bonus:
            options = {b for b in options if b > prev_bonus}
            if not options:
                options.add(prev_bonus + 20)
        return sorted(options), prev_bonus

    def _evaluate_recruit(self, m, need):
        """Return best current offer tuple for a merchant and residual gap."""
        mid = int(m.get("id") or 0)
        q0 = self.q[mid]
        if q0 <= 0 or need < 0.75:
            return None
        base_bonus, explicit = self._offer_bonus(m)
        H = _expected_horizon(self.t, m)
        if H <= 0.2:
            return None
        p_order = 1
        key = self.cc[mid]
        log_cost = self._cell_rider_pressure(key, max(1.0, q0))
        options = [False]
        req = m.get("service_request")
        if req in ("assortment", "picking"):
            options.append(req)
        elif q0 >= 25 and self.t <= 6 and need >= q0 * 0.45:
            options.append(None)
        best = None
        fails = int(MEM["failures"].get(mid, 0))
        for sk in options:
            qi0 = min(q0, need)
            if qi0 < 0.75:
                continue
            qi = qi0
            lift = 0.30 if sk == "assortment" else (0.22 if sk == "picking" else (0.14 if sk is None else 0.0))
            if sk is not False:
                qi = min(q0 * (1.0 + lift), max(qi0, need * 1.05))
            net_after_logistics = max(0.5, 5.0 - log_cost)
            subsidized_weeks = min(2.0, H)
            gross = max(0.0, qi * (subsidized_weeks * (net_after_logistics - p_order) +
                                   max(0.0, H - subsidized_weeks) * net_after_logistics))
            support_sign_cost = 0.0 if sk is False else 100.0
            vh = max(1, int(m.get("visit_hours") or 1))
            sh = 0 if sk is False else max(1, int(m.get("support_hours") or 1))
            borrow = self._marginal_borrow_yuan(_district_index(m.get("district")), vh + sh)
            bonus_options, prev_bonus = self._bonus_options(m, base_bonus, explicit, fails)
            for bonus in bonus_options:
                conv = self._bonus_probability(m, bonus, explicit, fails, prev_bonus)
                ev = (-80.0 + conv * (gross - 200.0 - bonus - support_sign_cost - borrow))
                if ev <= 5:
                    continue
                cash_at_risk = 80.0 + 200.0 + bonus + support_sign_cost
                roi = ev / max(cash_at_risk, 1.0)
                score = ev + 8.0 * roi + min(q0, 60) * 0.05
                if best is None or score > best[0]:
                    best = (score, ev, bonus, sk, q0, qi, borrow, conv)
        return best

    def add_recruits(self):
        if self.t >= 12:
            return
        need_left = {}
        for key, z in self.metrics.items():
            n = float(z.get("need") or 0.0)
            n -= self.reactivated.get(key, 0.0)
            n -= self.support_stock_lift.get(key, 0.0)
            # Even with no measured stock gap, a small fraction of a good
            # merchant's volume can be incremental through better assortment,
            # repeat purchase and demand generation.
            need_left[key] = max(0.0, n)
        growth_left = {}
        qsum = {}
        for m in self.merchants:
            if bool(m.get("joined")) or m.get("status") not in ("prospect", "expired"):
                continue
            mid = int(m.get("id") or 0)
            key = self.cc.get(mid)
            if key is not None:
                qsum[key] = qsum.get(key, 0.0) + self.q.get(mid, 0.0)
        for key, val in qsum.items():
            # A small segment-level allowance for assortment-induced demand
            # and repeat creation.  It is shared by all candidates.
            growth_left[key] = 0.055 * val
        candidates = []
        for m in self.merchants:
            mid = int(m.get("id") or 0)
            if bool(m.get("joined")):
                continue
            if m.get("status") not in ("prospect", "expired"):
                continue
            cap = int(m.get("weekly_capacity") or 0)
            if cap <= 0 or self.q[mid] <= 0:
                continue
            if MEM["failures"].get(mid, 0) >= 8:
                continue
            candidates.append(m)

        # Initial greedy ordering.  Every offer is re-evaluated against the
        # residual cell need immediately before cash/hours are committed.
        initial = []
        for m in candidates:
            key = self.cc[m["id"]]
            need = need_left.get(key, 0.0) + growth_left.get(key, 0.0)
            best = self._evaluate_recruit(m, need)
            if best:
                initial.append((best[0], best[1], int(m["id"])))
        initial.sort(key=lambda x: (-x[0], -x[1], x[2]))
        for allow_borrow in (False, True):
          for _, _, mid in initial:
            if any(r["id"] == mid for r in self.recruits):
                continue
            m = self.by_id[mid]
            d = _district_index(m.get("district"))
            if not allow_borrow:
                vh = max(1, int(m.get("visit_hours") or 1))
                # Conservative upper bound; the actual support option may
                # be cheaper, and the second pass remains available.
                max_dh = vh + max(1, int(m.get("support_hours") or 1))
                if self.hours[d] + vh > self.staff[d]:
                    continue
            key = self.cc[mid]
            q0 = self.q[mid]
            residual = need_left.get(key, 0.0) + growth_left.get(key, 0.0)
            if residual < 0.75:
                continue
            best = self._evaluate_recruit(m, residual)
            if not best:
                continue
            score, ev, bonus, sk, q0, qi, borrow, conv = best
            if (not allow_borrow and
                    self.hours[d] + vh +
                    ((max(1, int(m.get("support_hours") or 1))) if sk is not False else 0)
                    > self.staff[d]):
                continue
            if self._add_recruit(m, bonus, 1, sk):
                self.recruits[-1]["qi"] = qi
                self.recruits[-1]["conv"] = conv
                amount = max(0.10, min(1.0, conv)) * max(0.0, float(qi))
                raw = need_left.get(key, 0.0)
                from_raw = min(raw, amount)
                need_left[key] = raw - from_raw
                growth_left[key] = max(0.0, growth_left.get(key, 0.0) - (amount - from_raw))
                MEM["offers"][mid] = [self.t, bonus, 1, False, conv, q0, str(m.get("category") or "")]

    def _target_staffing(self):
        if self.t >= 12:
            return None
        target = list(self.staff)
        additions = [0, 0, 0]
        for i in range(3):
            # Move only enough hours to cover observed overload plus a small
            # buffer.  Unused hours in other districts stay where they are to
            # minimize transfer fees and preserve local recruiting capacity.
            if self.hours[i] > self.staff[i] * 0.94 and self.hours[i] > 60:
                desired = int(math.ceil(self.hours[i] * 1.06 + 12))
                additions[i] = max(0, desired - self.staff[i])
        total_need = sum(additions)
        if total_need <= 0:
            return None
        sources = []
        for j in range(3):
            if additions[j] > 0:
                continue
            reserve = max(48, int(self.hours[j] * 1.15 + 16))
            spare = max(0, self.staff[j] - reserve)
            if spare:
                sources.append([j, spare])
        left = total_need
        moved = [0, 0, 0]
        for j, spare in sources:
            take = min(spare, left)
            moved[j] = take
            left -= take
            if left <= 0:
                break
        used = sum(moved)
        if used <= 0:
            return None
        # Scale requested additions to the hours actually available so that
        # the resulting three values still sum to 960 and no source district
        # is pushed below its reserve.
        scaled = [0, 0, 0]
        for i in range(3):
            scaled[i] = min(additions[i], int(used * additions[i] / max(1, total_need)))
        rem = used - sum(scaled)
        for i in sorted(range(3), key=lambda k: -additions[k]):
            take = min(rem, max(0, additions[i] - scaled[i]))
            scaled[i] += take
            rem -= take
            if rem <= 0:
                break
        if rem > 0:
            return None
        for i in range(3):
            target[i] += scaled[i]
        for j in range(3):
            target[j] -= moved[j]
        target = [max(0, int(x)) for x in target]
        diff = 960 - sum(target)
        if diff:
            j = max(range(3), key=lambda k: target[k])
            target[j] += diff
        if any(target[i] < 0 for i in range(3)) or sum(target) != 960:
            return None
        return target

    def finalize(self):
        action = {}
        if self.recruits:
            action["recruit"] = [
                {"merchant": int(r["id"]),
                 "bonus_yuan": int(r["bonus"]),
                 "per_order_yuan": int(r["per"])}
                for r in sorted(self.recruits, key=lambda x: x["id"])
            ]
            # Add support pairing fields through support/service arrays.
            ordinary = []
            special = []
            for r in self.recruits:
                sk = r["support"]
                if sk is False:
                    continue
                if sk in ("assortment", "picking"):
                    special.append({"merchant": int(r["id"]), "kind": sk})
                elif sk is None:
                    ordinary.append(int(r["id"]))
            for mid, kind in self.supports:
                if kind is None:
                    ordinary.append(int(mid))
                else:
                    special.append({"merchant": int(mid), "kind": str(kind)})
            if ordinary:
                action["support"] = sorted(set(ordinary))
            if special:
                seen = set()
                ss = []
                for x in sorted(special, key=lambda z: z["merchant"]):
                    if x["merchant"] not in seen:
                        seen.add(x["merchant"])
                        ss.append(x)
                action["service"] = ss
        else:
            ordinary = [mid for mid, kind in self.supports if kind is None]
            special = [{"merchant": mid, "kind": kind}
                       for mid, kind in self.supports if kind is not None]
            if ordinary:
                action["support"] = sorted(set(ordinary))
            if special:
                action["service"] = sorted(special, key=lambda z: z["merchant"])
        dispatch = []
        for (d, s), n in sorted(self.dispatch.items()):
            n = int(n)
            if n > 0:
                dispatch.append({"district": d, "slot": s, "shifts": n})
        if dispatch:
            action["dispatch"] = dispatch
        target = self._target_staffing()
        if target is not None and target != self.staff:
            moved = sum(max(0, target[i] - self.staff[i]) for i in range(3))
            move_cost = MOVE_FEN * moved
            if self._fixed_cost() + move_cost <= self.budget:
                action["staffing"] = target
        # Never emit empty optional arrays.
        return action


def _independent_cost_check(obs, action):
    """Conservative validator used as a final guard; returns (ok, hours)."""
    try:
        t = int(obs.get("round") or 1)
        merchants = {int(m["id"]): m for m in obs.get("merchants", [])}
        staff = [int(x) for x in obs.get("staffing", [320, 320, 320])]
        hours = [0, 0, 0]
        cash = 0
        seen = set()
        for r in action.get("recruit", []):
            mid = int(r["merchant"])
            if mid in seen:
                return False, hours
            seen.add(mid)
            m = merchants[mid]
            if not bool(m.get("joined")):
                d = _district_index(m.get("district"))
                hours[d] += max(1, int(m.get("visit_hours") or 1))
                cash += VISIT_FEN + SETUP_FEN
                cash += int(r.get("bonus_yuan", 0)) * 100
                k = 2 if t <= 10 else (1 if t == 11 else 0)
                cash += (int(r.get("per_order_yuan", 0)) * 100 *
                         int(m.get("weekly_capacity") or 0) * k)
        paired = set(seen)
        sup_seen = set()
        for mid in action.get("support", []):
            if mid in sup_seen:
                return False, hours
            sup_seen.add(mid)
            m = merchants[mid]
            executable = bool(m.get("joined")) or mid in paired
            if executable:
                d = _district_index(m.get("district"))
                hours[d] += max(1, int(m.get("support_hours") or 1))
                cash += SUPPORT_FEN
        for s in action.get("service", []):
            mid = int(s["merchant"])
            if mid in sup_seen:
                return False, hours
            sup_seen.add(mid)
            m = merchants[mid]
            executable = bool(m.get("joined")) or mid in paired
            if executable:
                d = _district_index(m.get("district"))
                hours[d] += max(1, int(m.get("support_hours") or 1))
                cash += SUPPORT_FEN
        borrow = sum(max(0, hours[i] - staff[i]) for i in range(3))
        cash += BORROW_FEN * borrow
        shifts = 0
        for x in action.get("dispatch", []):
            shifts += int(x["shifts"])
            cash += SHIFT_FEN * int(x["shifts"])
        if shifts > int(obs.get("dispatch_shifts") or 0) or shifts > 80:
            return False, hours
        if sum(hours) > min(960, int(obs.get("field_hours") or 0)):
            return False, hours
        st = action.get("staffing")
        if st is not None:
            if len(st) != 3 or sum(int(x) for x in st) != 960:
                return False, hours
            if t < 12:
                moved = sum(max(0, int(st[i]) - staff[i]) for i in range(3))
                cash += MOVE_FEN * moved
        return cash <= int(obs.get("available_cash_fen") or 0), hours
    except Exception:
        return False, [0, 0, 0]


def decide(observation):
    try:
        obs = observation or {}
        t = int(obs.get("round") or 1)
        if t == 1 or t <= int(MEM.get("last_round") or 0):
            MEM.update({"offers": {}, "failures": {}, "accepted": [],
                       "outcomes": [], "conversion_cal": 1.0,
                       "q_pending": {}, "q_obs": [],
                       "asked": [], "order_history": [], "last_dispatch": {}})
        MEM["last_round"] = t
        hist = MEM.setdefault("history", {})
        for m in (obs.get("merchants") or []):
            if not isinstance(m, dict):
                continue
            try:
                mid = int(m.get("id") or 0)
                rec = (t, int(m.get("last_orders") or 0),
                       int(m.get("last_listed_units") or 0),
                       int(m.get("last_own_profit_fen") or 0),
                       str(m.get("status") or ""),
                       int(m.get("consecutive_weeks") or 0))
                arr = hist.setdefault(mid, [])
                if not arr or arr[-1][0] != t:
                    arr.append(rec)
                if len(arr) > 14:
                    del arr[:-14]
            except Exception:
                pass
        _remember_outcomes(obs)
        _update_q_calibration(obs)
        rec = (obs.get("last_receipt") or {})
        if rec.get("orders") is not None:
            MEM["order_history"].append(int(rec.get("orders") or 0))
        metrics, cell_info = _build_metrics(obs)
        offer_snapshot = dict(MEM["offers"])
        p = Planner(obs, metrics, cell_info)
        # High-confidence existing-store interventions first, then capacity,
        # then new merchant supply.
        p.add_standalone_supports()
        p.add_dispatch()
        p.add_recruits()
        extra = {}
        for r in p.recruits:
            m = p.by_id.get(int(r["id"]))
            if m:
                key = (str(m.get("district")), str(m.get("slot")))
                conv = float(r.get("conv", 0.5) or 0.5)
                extra[key] = extra.get(key, 0.0) + conv * float(r.get("qi", p.q.get(int(r["id"]), 0)))
        for key, val in p.reactivated.items():
            d, slot, cat = key
            extra[(d, slot)] = extra.get((d, slot), 0.0) + 0.6 * val
        p.add_dispatch(extra)
        action = p.finalize()
        MEM["last_dispatch"] = {}
        for x in action.get("dispatch", []):
            MEM["last_dispatch"][str(x["district"]) + "|" + str(x["slot"])] = int(x["shifts"])
        ok, _ = _independent_cost_check(obs, action)
        if not ok:
            # The incremental planner should normally make this unreachable.
            # Falling back to no optional spending guarantees a valid action.
            action = {}
            MEM["last_dispatch"] = {}
            MEM["offers"] = offer_snapshot
            ok, _ = _independent_cost_check(obs, action)
            if not ok:
                return {}
        return action
    except Exception as exc:
        MEM["last_error"] = repr(exc)
        MEM["last_dispatch"] = {}
        if "offer_snapshot" in locals():
            MEM["offers"] = offer_snapshot
        # An empty action is always schema-valid and preserves the market.
        return {}
