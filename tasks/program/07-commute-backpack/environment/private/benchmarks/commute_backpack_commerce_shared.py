"""Regular retail and commissioned presales for one path of the backpack market."""
from collections.abc import Mapping

import numpy as np

from benchmarks import commute_backpack_market as base
from benchmarks import commute_backpack_v31_market as presale
from marketing_sim.materials import MaterialIssues
from marketing_sim.retail_orders import RetailSales
from marketing_sim.supply import SupplyPeriod, SupplySKU, SupplyState, prepare_supply
from marketing_sim.unit_checkout import UnitCheckout


REGULAR = "regular"
RIVAL = tuple(f"rival/{brief}" for brief in base.BRIEFS)
FREE = "custom/free"


def event_stock(key):
    creator, slot = key
    return f"event/{base.CREATORS[creator]}/{slot}"


class DueReturns(Mapping):
    """Legacy receipt counts projected from the individual dispatch terms."""
    def __init__(self, sales, *, custom=False):
        self.sales = sales
        self.custom = custom

    def __iter__(self):
        return iter(self.sales.due)

    def __len__(self):
        return len(self.sales.due)

    def __getitem__(self, day):
        if day not in self.sales.due:
            raise KeyError(day)
        units = returned = 0
        for ref in self.sales.due[day]:
            if ref is not None:
                lot = self.sales.pending[ref]
                units += len(lot.buyers)
                returned += int(lot.returned.sum())
        counts = (units - returned, returned)
        return [counts] if self.custom else counts


class BackpackCommerce:
    def __init__(self, session, path, contracts):
        self.session, self.path, self.contracts = session, path, contracts
        self.regular_sales = RetailSales()
        self.custom_sales = RetailSales()
        self.regular_due = self.regular_sales.due
        self.custom_due = self.custom_sales.due
        self.commissions = {}
        path.pending = DueReturns(self.regular_sales)
        path.custom_due = DueReturns(self.custom_sales, custom=True)

        self.opening_supply()

    def opening_supply(self):
        session, path = self.session, self.path
        events = [event_stock((i, slot)) for i, dates in enumerate(session.dates) for slot in dates]
        keys = (REGULAR, *RIVAL, FREE, *events)
        self.products = {key: SupplySKU("warehouse") for key in keys}
        opening = dict.fromkeys(keys, 0)
        opening.update({REGULAR: int(path.stock), FREE: int(path.available_capacity)})
        transit = [(2 * 22 - 1, REGULAR, 3000)]
        for day, amounts in session.rival_delivery.items():
            transit.extend((2 * day - 1, stock, int(n)) for stock, n in zip(RIVAL, amounts) if n)
        self.state = SupplyState({"warehouse": 0}, dict.fromkeys(keys, 0), opening,
                                 next_period=1, transit=tuple(sorted(transit)))

    def _prepare(self, period):
        limits = self.state.on_hand.copy()
        for due, stock, units in self.state.transit:
            if due == period:
                limits[stock] += units
        return MaterialIssues(prepare_supply(self.state, self.products, SupplyPeriod(limits), period=period))

    def _display(self, state):
        p = self.path
        p.stock = state.on_hand[REGULAR]
        p.rival_stock[:] = [state.on_hand[key] for key in RIVAL]
        p.available_capacity = state.on_hand[FREE]

    def open_day(self, day):
        self.issues = self._prepare(2 * day - 1)
        self._display(self.issues.state)

    def reserve_event(self, key, units):
        self.issues.issue({FREE: units})
        # A new commission cannot sell before its future publication. Post the
        # dedicated units to its own stock at today's close.
        self.issues.schedule(self.issues.state.next_period, event_stock(key), units)
        self.path.available_capacity = self.issues.state.on_hand[FREE]

    def release_event(self, key):
        sku = event_stock(key)
        left = self.issues.state.on_hand[sku]
        self.issues.issue({sku: left})
        self.issues.schedule(self.issues.state.next_period, FREE, left)
        self.contracts.release_commission(key)

    def _allocate(self, own, peer, wait, ranks, scene, arrival, keys):
        """Resolve known first choices together, and scarce alternatives in arrival order."""
        checkout = UnitCheckout(self.issues)
        own = np.where(checkout.available(REGULAR), own, np.inf)
        peer_stock = np.array([checkout.available(key) for key in RIVAL])
        peer = np.where(peer_stock[scene] > 0, peer, np.inf)
        scores = np.column_stack((own, peer, wait, *ranks))
        if keys:
            chosen = scores.argmin(axis=1)
        else:
            # The regular shelf only accepts a strictly preferred purchase.
            chosen = np.full(len(scene), 2, dtype=int)
            chosen[(own < peer) & (own < wait)] = 0
            chosen[(peer < own) & (peer < wait)] = 1
        requests = {REGULAR: int((chosen == 0).sum())}
        requests.update(zip(RIVAL, np.bincount(scene[chosen == 1], minlength=len(RIVAL)).tolist()))
        event_keys = tuple(map(event_stock, keys))
        requests.update((key, int((chosen == idx).sum())) for idx, key in enumerate(event_keys, 3))
        if all(n <= checkout.available(key) for key, n in requests.items()):
            self.issues.issue(requests)
            return chosen

        if not keys:
            scores[own == wait, 0] = np.inf
            scores[peer == wait, 1] = np.inf
        priority = np.argsort(scores, axis=1, kind="stable")
        indexes = {REGULAR: 0, **dict.fromkeys(RIVAL, 1), None: 2,
                   **{stock: i for i, stock in enumerate(event_keys, 3)}}
        for n in np.argsort(arrival, kind="stable"):
            alternative = RIVAL[scene[n]]
            if (not keys and own[n] == peer[n] < wait[n] and checkout.available(REGULAR)
                    and checkout.available(alternative)):
                chosen[n] = 2
                continue
            options = (REGULAR, alternative, None, *event_keys)
            chosen[n] = indexes[checkout.take(options[i] for i in priority[n])]
        checkout.post()
        return chosen

    def purchase_offers(self, day, noise, events, active):
        s, p = self.session, self.path
        content = s.content_for(p)
        comparing = (day >= s.compare_day) | content.journey.recent_visits(day, lookback=5)
        for e in events.values():
            comparing |= e["viewers"]
        ids = np.flatnonzero(active & comparing)
        scenes = s.group[ids]
        prices = s.rival_prices[(day - 1) // 7, scenes]
        affinity = s.taste[ids] + .8 * (s.loyalty[ids] - .22)
        brand = .11 * np.exp(affinity) * (1 + 1.5 * np.log1p(p.memory[ids]))
        other = (.13 * np.exp(-affinity + s.price_sensitivity[ids] * (399 - prices) / 145)
                 * (1 + 1.5 * np.log1p(p.rival_memory[ids])))
        own = -np.log1p(-noise[0, ids]) / brand
        peer = -np.log1p(-noise[1, ids]) / other
        ranks = []
        for e in events.values():
            matches = .60 + .88 * (scenes == e["angle"]) + .30 * (s.second_interest[ids] == e["angle"])
            fit = matches * s.custom_fit[ids]
            ranks.append(np.divide(own, fit, out=np.full(len(ids), np.inf), where=e["viewers"][ids]))
        return dict(buyers=ids, scenes=scenes, regular=own, peer=peer,
                    custom=np.asarray(ranks, dtype=float).reshape(len(events), len(ids)))

    def buy(self, day, noise):
        s, p = self.session, self.path
        content = s.content_for(p)
        events = {key: e for key, e in p.events.items()
                  if e["viewers"] is not None and self.issues.state.on_hand[event_stock(key)]}
        active = (s.enter <= day) & (s.leave >= day) & (p.bought == 0)
        offers = s.array_conditions(p, "purchase_offers", lambda: self.purchase_offers(day, noise, events, active))
        ids, scenes = offers["buyers"], offers["scenes"]
        own, peer, ranks = offers["regular"], offers["peer"], offers["custom"]
        wait = noise[6, ids]
        chosen = self._allocate(own, peer, wait, ranks, scenes, noise[4, ids], list(events))
        self._display(self.issues.state)
        regular = chosen == 0
        rival = chosen == 1
        custom = chosen >= 3
        ours = regular | custom
        p.bought[ids] = ours.astype(np.int8) - rival.astype(np.int8)
        buyers = ids[ours]
        rival_sales = np.bincount(scenes[rival], minlength=len(RIVAL))
        p.book.update(orders=len(buyers), gross_fen=len(buyers) * base.PRICE,
                      presale_orders=int(custom.sum()), rival_orders=int(rival.sum()),
                      high_recall_orders=int(np.count_nonzero(p.memory[buyers] > .55)),
                      presale_high_recall_orders=int(np.count_nonzero(p.memory[ids[custom]] > .55)))
        claims = content.brand.claims(day, buyers, lookback=9)
        for creator, count in zip(base.CREATORS, claims):
            p.by_creator[creator]["attribution_claims"] += int(count)
        p.book["attribution_claims"] += int(np.sum(claims))

        returned = noise[2, ids] < (.068 + .035 * (p.memory[ids] > .55))
        if regular.any():
            self._dispatch(self.regular_sales, ids[regular], returned[regular], day + 6)
        else:
            # Even an empty ordinary order day had a dated zero-volume receipt.
            self.regular_due[day + 6].append(None)
        for i, (key, event) in enumerate(events.items(), 3):
            ordered = chosen == i
            units = int(ordered.sum())
            if units:
                self.contracts.allocate_commission(key, day, units)
                ref = self.custom_sales.next_reference
                self.commissions[ref] = key
                self._dispatch(self.custom_sales, ids[ordered], returned[ordered], day + 9)
                event["left"] = self.issues.state.on_hand[event_stock(key)]
                if p is s.actual:
                    creator, slot = key
                    s._presale_orders.append(dict(creator=base.CREATORS[creator], slot_day=slot, units=units))
        p.book["dispatch_fen"] = self.regular_sales.fulfillment_cost + self.custom_sales.fulfillment_cost

        shopping = active & (p.bought == 0)
        searches, visits = content.journey.advance(
            day, shopping, noise[3] < np.minimum(.83, .023 + .17 * s.loyalty + .25 * p.memory),
            noise[5] < np.minimum(.87, .41 + .34 * s.loyalty + .16 * p.memory), lookback=5)
        p.book.update(searches=searches, visits=visits)
        p.momentum = .8 * p.momentum + .2 * (.7 + .3 * rival_sales / (1 + rival_sales.mean()))
        sampled = np.argsort(noise[7, ids])[:120]
        p.comparison_panel = dict(day=day, sampled=len(sampled), brand=int(ours[sampled].sum()),
                                  substitute=int(rival[sampled].sum()), wait=int((chosen[sampled] == 2).sum()))

    @staticmethod
    def _dispatch(sales, buyers, returned, due):
        sales.dispatch(buyers, returned, due=due, unit_price=base.PRICE, unit_cost=870,
                       unit_fee=base.PRICE // 20, return_cost=900)

    def _post_sales(self):
        regular, custom = self.regular_sales, self.custom_sales
        kept = regular.retained + custom.retained
        refunded = regular.returns + custom.returns
        custom_cost = (custom.retained + custom.returns) * presale.CUSTOM_COST
        self.path.book["kept"] = kept
        self.path.book["returns"] = refunded
        self.path.book["refund_fen"] = refunded * base.PRICE
        self.path.book["commission_fen"] = regular.fees + custom.fees
        self.path.book["reverse_fen"] = regular.reverse_cost + custom.reverse_cost
        self.path.book["goods_fen"] = (kept + refunded) * 17800 + custom_cost
        self.path.book["presale_custom_fen"] = custom_cost
        self.path.book["presale_kept"] = custom.retained
        self.path.book["presale_returns"] = custom.returns

    def mature_regular(self, day, reference):
        if reference is not None:
            self.regular_sales.settle(day, reference)
            self._post_sales()

    def mature_custom(self, day, reference):
        sales = self.custom_sales
        lot = sales.pending[reference]
        kept = len(sales.settle(day, reference))
        returned = len(lot.buyers) - kept
        self._post_sales()
        self.path.recent["returns"] += returned
        self.contracts.settle_commission(self.commissions.pop(reference), day - 9, kept, returned)

    def close_day(self, day):
        self.state = self.issues.close()
        self.state = self._prepare(2 * day).close()
        self._display(self.state)

    def check_closed(self):
        r, c = self.regular_sales, self.custom_sales
        b = self.path.book
        if (r.pending or c.pending or r.due or c.due or self.commissions or self.state.transit
                or r.units + c.units != b["orders"] or c.units != b["presale_orders"]
                or r.revenue + c.revenue != b["gross_fen"] - b["refund_fen"]
                or self.state.on_hand[FREE] + c.units != presale.CAPACITY
                or any(n for key, n in self.state.on_hand.items() if key.startswith("event/"))):
            raise RuntimeError("open obligations or unmatched goods at market close")
