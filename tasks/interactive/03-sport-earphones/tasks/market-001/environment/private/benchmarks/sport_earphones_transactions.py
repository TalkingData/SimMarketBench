"""The earphone market's product terms, household choices and sales receipts."""
from collections.abc import Mapping

import numpy as np

from benchmarks import sport_earphones_market_v21 as rules
from marketing_sim import retail_orders, supply


OWN = "brand"
BANDS = ("entry", "standard", "premium")
PRODUCTS = {key: supply.SupplySKU("finished_goods") for key in (OWN, *BANDS)}


class _PendingOrders(Mapping):
    """Legacy daily lot view over the calendar's authoritative unsettled sales."""
    def __init__(self, sales):
        self.sales = sales

    def __iter__(self):
        return iter(self.sales.due)

    def __len__(self):
        return len(self.sales.due)

    def __getitem__(self, day):
        if day not in self.sales.due:
            raise KeyError(day)
        reference, = self.sales.due[day]
        lot = self.sales.pending[reference]
        return lot.buyers, lot.returned, lot.unit_price


class EarphoneTransactions:
    def __init__(self, session, brand):
        self.session, self.brand = session, brand
        self.sales = retail_orders.RetailSales()
        self.orders_due = self.sales.due
        brand.after = _PendingOrders(self.sales)
        on_hand = {OWN: brand.stock, **dict(zip(BANDS, brand.industry.supply.tolist(), strict=True))}
        transit = [(day, OWN, units) for day, units in rules.INBOUND.items()]
        for day in range(8, rules.OPERATING_DAYS + 8, 7):
            for key, units in zip(BANDS, session.shipments[(day - 1) // 7], strict=True):
                if units:
                    transit.append((day, key, int(units)))
        self.configure_supply(on_hand, transit)
        self.prepared = None

    def configure_supply(self, on_hand, transit):
        self.stock = supply.SupplyState(
            {"finished_goods": 0}, dict.fromkeys(PRODUCTS, 0), on_hand,
            transit=tuple(transit), next_period=1)
        # A sale requires stock on hand. The contract has no separate delivery quota.
        limits = on_hand.copy()
        for _, key, count in transit:
            limits[key] += count
        self.plan = supply.SupplyPeriod(limits)

    def open_shelf(self, day):
        b = self.brand
        # The public shelf preview already includes this opening's announced shipments.
        preview, availability, prices, fit = self.session._shelf(b, day)
        self.prepared = supply.prepare_supply(self.stock, PRODUCTS, self.plan, period=day)
        on_hand = self.prepared.on_hand
        opened = np.array([on_hand[key] for key in BANDS])
        if not np.array_equal(preview, opened):
            raise RuntimeError("shelf preview disagrees with physical inventory receipts")
        b.industry.received += opened - b.industry.supply
        b.industry.supply = opened
        b.stock = on_hand[OWN]
        return availability, prices, fit

    def process_order(self, day, reference):
        sale = self.sales
        self.brand.kept[sale.settle(day, reference)] = True
        self.brand.book["returns"] = sale.returns
        self.brand.book["kept_new"] = sale.retained
        self.brand.book["revenue_fen"] = sale.revenue
        self.brand.book["commission_fen"] = sale.fees
        self.brand.book["reverse_fen"] = sale.reverse_cost

    def publish_study(self, day):
        b, study = self.brand, self.brand.study
        if study is None or study["published_day"] != day + 1:
            raise RuntimeError("study must publish at its scheduled close")
        row = {key: value for key, value in study.items() if key != "arm"}
        converted = b.kept & (b.order_day >= study["start_day"]) & (b.order_day <= study["end_day"])
        for i, arm in enumerate(("control", "treatment")):
            row[arm + "_kept"] = int(np.count_nonzero(converted & (study["arm"] == i)))
        b.studies.append(row)
        b.study = None

    def pricing(self, day, idx, coupon, shelf):
        s = self.session
        wait, _ = s._coupon_effects(coupon)
        return wait, coupon * .00145 * s.price_sensitive[idx]

    def response(self, week, buyers, segment):
        return self.session.response[week][:, segment]

    def sell(self, act, day, idx, noise, availability, prices, fit):
        s, b = self.session, self.brand
        week = (day - 1) // 7
        _, coupon_return_risk = s._coupon_effects(act["coupon_yuan"])
        wait_sensitivity, lift = self.pricing(day, idx, act["coupon_yuan"], (availability, prices, fit))
        check = (s.checkout[idx] == day) | (b.deferred[idx] == day)
        for start in s.deal_days:
            if 1 <= start - day <= 3:
                wait = check & (s.price_sensitive[idx] > wait_sensitivity)
                b.deferred[idx[wait]] = start
                check &= ~wait
        loc = np.flatnonzero(check & (b.order_day[idx] == 0))
        h = idx[loc]
        segment = s.segment[h]
        heat = s.heat[week, segment]
        price = (699 - act["coupon_yuan"]) * 100
        strength = np.maximum(0., 1 - (day - b.last_mature_review[h]) / 12)
        video = np.maximum(0., 1 - (day - b.last_touch[1, h]) / 6)
        search = np.maximum(0., 1 - (day - b.last_touch[2, h]) / 3)
        exposed = (strength + video + search) > 0
        response = self.response(week, h, segment)
        persuasion = response[0] * (.13 + .14 * (segment == 0)) * strength
        persuasion += response[1] * (.08 + .21 * (segment == 2)) * video
        persuasion += (response[2] * (.035 + .13 * (segment == 1)) * search
                       + .12 * strength * np.maximum(video, search))
        tailored = ((act["landing"] == "fit") & (segment == 0) | (act["landing"] == "proof") & (segment == 2)
                    | (act["landing"] == "deal") & (segment == 1))
        own = (.048 + .33 * s.loyalty[h] ** 1.6 + persuasion + .045 * exposed * tailored
               + lift[loc])
        festival = any(start <= day < start + 3 for start in s.deal_days)
        own *= (.70 + .30 * heat / 100) * (1.12 if festival else 1)
        if not b.stock:
            own *= 0
        substitute = (.10 + .22 * s.band_taste[:, h].T) * fit[segment] * availability
        relative_price = (699 - prices) / 300
        substitute *= np.exp(relative_price * (.23 + .82 * s.price_sensitive[h, None]))
        choices = retail_orders.matched_unit_choices(
            own, substitute, outside_weight=1, draws=noise[6, loc])
        intents = dict(zip(PRODUCTS, choices, strict=True))

        self.stock, report, filled = retail_orders.fulfill_unit_orders(
            self.prepared, intents, noise[7, loc])
        self.prepared = None
        other_segments = np.zeros(3)
        for band, key in enumerate(BANDS):
            other = filled[key]
            b.order_day[h[other]] = -day
            b.industry.sold[band] += report["skus"][key]["delivered"]
            b.industry.supply[band] = self.stock.on_hand[key]
            other_segments += np.bincount(segment[other], minlength=3)
        pick = filled[OWN]
        bought = h[pick]
        b.stock = self.stock.on_hand[OWN]
        b.order_day[bought] = day
        for i, channel in enumerate(rules.CHANNELS):
            b.by_channel[channel]["attributed_orders"] += int(
                np.sum(day - b.last_touch[i, bought] < rules.ATTRIBUTION_DAYS[i]))
        return_rate = .055 + .055 * video[pick] + coupon_return_risk - .025 * strength[pick]
        self.sales.dispatch(bought, noise[8, loc[pick]] < return_rate, due=day + 5,
                            unit_price=price, unit_cost=31200, unit_fee=price // 20, return_cost=1800)
        b.book["orders"] = self.sales.units
        b.book["fulfillment_fen"] = self.sales.fulfillment_cost
        return np.bincount(segment[pick], minlength=3) + other_segments
