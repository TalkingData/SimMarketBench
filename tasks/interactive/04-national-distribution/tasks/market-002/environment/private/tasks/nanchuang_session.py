"""Brand-side weekly observations, decisions and final accounting for the Nanchuang task."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from json import loads
from threading import RLock

from benchmarks.nanchuang_reconcile import AnnualAccounts
from marketing_sim.attention import Request
from marketing_sim.calendar_market import CalendarConditions
from marketing_sim.outlets import OutletAction
from marketing_sim.sampling import stream
from marketing_sim.trade import held_cash
from marketing_sim.wholesale import ReplenishmentOrder
from marketing_sim.world import WorldCheckpoint, build_world
from worlds.nanchuang import (BRAND, CHANNEL_VERSION, COMPETITION_VERSION, CREATIVE, DYNAMIC_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION, OPERATING_WEEKS,
                              RETAIL_FEN, RISK_VERSION, RIVALS, SALVAGE_FEN, nanchuang_world)
from worlds.nanchuang_dynamic import regional_season
from worlds import nanchuang_premium as core
from tasks.nanchuang_information import published_research, research_wave
from tasks.nanchuang_rival import decide as rival_decide


ACTIVE_RIVAL = "远岚电器"
MAX_JSON_PRICE_FEN = (1 << 53) - 1


class InvalidAction(ValueError):
    """The submission is outside this opening's public action space."""


def _mapping(value, allowed, label):
    if not isinstance(value, dict):
        raise InvalidAction(f"{label} must be an object")
    for key in value:
        if key not in allowed:
            raise InvalidAction(f"{label}: unknown key {key!r}")
    return value


def _units(value, maximum, label):
    if type(value) is not int or not 0 <= value <= maximum:
        raise InvalidAction(f"{label} must be an integer between 0 and {maximum}")
    return value


def _receipt(week):
    return dict(week=week, sold_units={}, signed_by_channel={}, returns_requested={}, refunded_units={},
                payout_fen={}, refund_fen={}, media_requested={}, media_contacts={}, media_paid_fen={},
                wholesale_sold_units={})


class Session:
    def __init__(self, seed, *, cycle_seed=None, version=None, rival_reactive=True, research_mode="full", checkpoint=None):
        # The grader pairs operating and national-cycle seeds by default. An
        # explicit cycle seed without a version is the archived cycle-2 API.
        if version is None and cycle_seed is None:
            version = DYNAMIC_VERSION
        if cycle_seed is None and version in (COMPETITION_VERSION, DYNAMIC_VERSION, RISK_VERSION, CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION):
            cycle_seed = seed
        if research_mode not in ("full", "none", "mismatched"):
            raise ValueError("unknown research treatment")
        if type(rival_reactive) is not bool:
            raise ValueError("rival_reactive must be boolean")
        self._lock = RLock()
        self._cycle_seed = cycle_seed
        self.seed = seed
        self.research_mode = research_mode
        self.rival_reactive = rival_reactive
        self.spec = nanchuang_world(cycle_seed=cycle_seed, version=version)
        if self.spec.version in (CHANNEL_RISK_VERSION, COMMITMENT_VERSION) and (not rival_reactive or research_mode != "full"):
            revision = f"{self.spec.rules_revision}/reactive={rival_reactive}/research={research_mode}"
            self.spec = replace(self.spec, rules_revision=revision)
        self.flex_price = self.spec.version in (FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION)
        self.dynamic = self.spec.version in (DYNAMIC_VERSION, RISK_VERSION, CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION)
        self.risk = self.spec.version in (RISK_VERSION, CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION)
        self.premium = self.spec.version in (CHANNEL_VERSION, FLEX_PRICE_VERSION, CHANNEL_RISK_VERSION, COMMITMENT_VERSION)
        self.commitment = self.spec.version == COMMITMENT_VERSION
        self.access = None
        if self.spec.version in (CHANNEL_RISK_VERSION, COMMITMENT_VERSION):
            from tasks.nanchuang_channel_access import ChannelAccess
            self.access = ChannelAccess(seed, self.spec.populations,
                                        restore=isinstance(checkpoint, WorldCheckpoint) and bool(checkpoint.events))
        self._awards, self._refunds = {}, []
        self._season = regional_season(cycle_seed) if self.risk else {}
        self.clearing_weeks = len(self.spec.slots) - OPERATING_WEEKS
        self.world = build_world(self.spec, seed=seed)
        self.market = self.world.market
        self.period = 0
        self.provinces = {p: sum(layers.values()) for p, layers in self.spec.populations.items()}
        self.population = sum(self.provinces.values())
        self.contracts = {c.stock: c for c in self.spec.wholesale_contracts if c.buyer == BRAND}
        self.dealer_contracts = defaultdict(list)
        for c in self.spec.wholesale_contracts:
            if c.supplier == BRAND:
                self.dealer_contracts[c.stock].append(c)
        self.grants = {g.contract: g for g in self.spec.replenishment_grants}
        self.networks = {n.id: n for n in self.spec.outlet_networks}
        regions = {s: s.rsplit("/", 1)[0] for s in self.spec.supply_products}
        self.accounts = AnnualAccounts(self.spec, regions, brand=BRAND)
        self.last_receipt = _receipt(0)
        if self.flex_price:
            self.last_receipt.update(signed_gross_fen={}, signed_channel_fee_fen={})
        self._opening = None
        self._result = None
        self._promotions = {BRAND: {}, ACTIVE_RIVAL: {}}
        self._rival_memory = None
        self._rival_receipt = _receipt(0)
        self._rival_view = None
        self._research = None
        self.rival_history = []
        if checkpoint is not None:
            self._restore(checkpoint)

    def _restore(self, checkpoint):
        """Recreate the market, the operator's books and the rival from one committed journal."""
        opening = self.world.checkpoint()
        if not isinstance(checkpoint, WorldCheckpoint) or replace(checkpoint, events=()) != opening:
            raise ValueError("checkpoint belongs to a different market, seed, or rules revision")
        for index, event in enumerate(checkpoint.events):
            inputs = event.decision.inputs
            if self.accounts.period + 1 < OPERATING_WEEKS and inputs is None:
                raise ValueError("operating checkpoint is missing the submitted weekly action")
            try:
                if self.access:
                    if inputs is None:
                        raise ValueError("missing weekly channel journal")
                    record = loads(inputs)
                    if set(record) != {"action", "opening", "trading"}:
                        raise ValueError("missing weekly channel conditions")
                    opening, trading = (tuple((k, v) for k, v in record[name])
                                        for name in ("opening", "trading"))
                    if self.accounts.period + 1 < OPERATING_WEEKS:
                        self._opening = None
                        self._open(opening)
                        self._operate(record["action"], trading)
                    else:
                        if record["action"] is not None or opening:
                            raise ValueError("unexpected clearing submission")
                        self._clear_week(trading)
                elif inputs is not None:
                    self._operate(loads(inputs))
                else:
                    self._clear_week()
            except ValueError:
                if event.accepted:
                    raise
            replayed = self.world.checkpoint().events
            if len(replayed) != index + 1 or replayed[-1] != event:
                raise ValueError("weekly checkpoint decisions differ from replay")

    @contextmanager
    def _atomic_week(self):
        # The shared world commits before this operator closes its own accounts.
        # Recover their common opening if a post-commit accounting step fails.
        with self._lock:
            opening = self.world.checkpoint()
            next_slot = self.world.next_slot
            try:
                yield
            except Exception:
                if self.world.next_slot != next_slot:
                    recovered = Session(self.seed, cycle_seed=self._cycle_seed, version=self.spec.version,
                                        rival_reactive=self.rival_reactive, research_mode=self.research_mode,
                                        checkpoint=opening)
                    self.__dict__.update(vars(recovered), _lock=self._lock)
                raise

    def _prices(self):
        prices = {BRAND: dict.fromkeys(self.provinces, RETAIL_FEN)}
        prices.update({r.brand: dict.fromkeys(self.provinces, r.price) for r in RIVALS})
        for actor, announced in self._promotions.items():
            prices[actor].update(announced)
        return prices

    def _quotes(self):
        quotes = self.spec.trade_periods[self.spec.slots[self.period].id].quotes
        if not self.dynamic:
            return quotes
        prices = self._prices()
        result = []
        placements = core.placements(self.period + 1, self._awards) if self.premium else {}
        for q in quotes:
            province = q.stock.split("/", 1)[0]
            if q.channel == core.CHANNEL and placements.get(province) != q.seller:
                continue
            price = prices[q.seller][province] if q.seller in self._promotions else q.price
            fee = q.fee
            if self.risk and q.channel in ("家电连锁", "同城到家", "品牌内容店", core.CHANNEL):
                onset, end, _ = self._season[province]
                if onset - 2 <= self.period + 1 <= end:
                    fee += 1200
                if province in self._promotions[ACTIVE_RIVAL]:
                    fee += 900
            if self.flex_price and q.seller == BRAND:
                fee = min(fee, price)
            result.append(replace(q, price=price, fee=fee) if (price, fee) != (q.price, q.fee) else q)
        return tuple(result)

    def _prepare_rival_view(self, cash, holds, supplied, free, transit):
        contracts = {c.id: c for c in self.spec.wholesale_contracts if c.buyer == ACTIVE_RIVAL}
        stocks = {}
        for key, contract in contracts.items():
            grant = self.grants[key]
            stocks[key] = dict(free_units=free[key], in_transit_units=transit[key],
                               unit_price_fen=contract.unit_price,
                               max_buy_units=min(grant.max_units, grant.max_spend // contract.unit_price,
                                                 supplied.central[key]))
        return dict(week=self.period + 1, weeks=OPERATING_WEEKS,
                    cash_fen=cash[ACTIVE_RIVAL] - holds.get(ACTIVE_RIVAL, 0), stocks=stocks,
                    last_receipt=deepcopy(self._rival_receipt), public_prices=self._prices()[BRAND])

    def _open(self, recorded=None):
        if self.period >= OPERATING_WEEKS:
            raise ValueError("all 53 operating weeks are closed")
        if self._opening is not None:
            return self._opening
        facts = CalendarConditions(recorded)
        if self.access and self.period == 0:
            self.access.organic = facts.get("ordinary_assortment", lambda: self.access.organic)
        slot = self.spec.slots[self.period]
        # One projection for all 93 contracts. Only the brand wallet, owned pools and
        # current binding supplier offers go into the participant's observation.
        cash, trade, supplied, book = self.market._opening_trade()
        holds = held_cash(trade)
        free = book["free_on_hand"]
        transit = Counter()
        for _, stock, units in supplied.transit:
            transit[stock] += units
        outlets = self.market.outlet_view(BRAND, through=slot.id)
        for key, row in outlets.items():
            network = self.networks[key]
            row.update(listing_fee_fen=network.listing_fee, sign_lag=network.sign_lag,
                       listing_lag=network.listing_lag, units_per_outlet=network.weekly_units_per_outlet)
            # Public dates throughout the task are one-based weeks.
            for dates in ("sign_due", "listing_due"):
                row[dates] = [[period + 1, n] for period, n in row[dates]]

        stocks, dealers, dealer_offers = {}, {}, {}
        for stock, contract in self.contracts.items():
            lead = self.spec.supply_products[stock].transfer_lead
            if self.access:
                # Congestion is priced into this week's published delivery date.
                province = stock.split("/")[0]
                in_season = self._season[province][0] <= self.period + 1 <= self._season[province][1]
                congested = in_season and self.access.rival_reach[province] > self.provinces[province] / 320
                lead += int(congested)
            grant = self.grants[contract.id]
            cap = min(grant.max_units, grant.max_spend // contract.unit_price)
            stocks[stock] = dict(free_units=free[stock], in_transit_units=transit[stock],
                                 max_buy_units=min(cap, supplied.central[stock]),
                                 unit_price_fen=contract.unit_price,
                                 lead_weeks=lead)
        self._active_dealers = {}
        if self.access:
            self._collections, self._remaining, self._credit_receipt = self._collect(facts, self.period)
            collections = Counter()
            for province, _, _, amount in self._collections:
                collections[province] += amount
        for stock, contracts in self.dealer_contracts.items():
            contract = next(c for c in contracts
                            if not c.id.endswith("/账期") and self.grants[c.id].first <= self.period <= self.grants[c.id].last)
            grant = self.grants[contract.id]
            p = stock.rsplit("/", 1)[0]
            self._active_dealers[p] = contract
            published = self.period - grant.sales_lag
            recent = (self.market._trade_history[published]["delivered_by_stock"].get(stock, 0)
                      if published >= 0 else 0)
            target = max(1, round(5000 * self.provinces[p] / self.population), 3 * recent)
            wanted = max(0, target - free[stock] - transit[stock])
            buyer_cash = cash[contract.buyer] - holds.get(contract.buyer, 0)
            if self.access:
                buyer_cash -= collections[p]
            dealers[p] = min(wanted, grant.max_units, buyer_cash // contract.unit_price,
                             free[contract.source_stock])
            dealer_offers[p] = dict(unit_price_fen=contract.unit_price, max_units=dealers[p])

        media = {}
        for pool in slot.pools:
            if pool.channel in ("卖场屏", "门店体验") and not outlets[pool.audience + "/连锁"]["listed"]:
                continue
            media[pool.audience + "/" + pool.channel] = dict(
                price_fen=pool.price, max_contacts=sum(n for n, _ in pool.layers.values()), provider=pool.provider)

        receivables = Counter()
        for payable in trade.payables:
            quote = trade.quotes[trade.orders[payable.order_id].quote_id]
            if quote.seller == BRAND:
                receivables[str(payable.due + 1)] += payable.units * (quote.price - quote.fee)
        terms = {}
        for quote in self._quotes():
            if quote.seller == BRAND:
                policy = self.market.applicable_terms(quote.channel) if self.dynamic else None
                terms[quote.agreement_id] = dict(stock=quote.stock, price_fen=quote.price,
                    fee_fen=quote.fee, payout_lag=policy.settlement_lag if policy else quote.settlement_lag,
                    weekly_limit=self.spec.trade_rights.grants[quote.agreement_id].quota(self.period + 1))
        self._opening = dict(week=self.period + 1, weeks=OPERATING_WEEKS, slot=slot.id,
                             provinces=self.provinces, cash_fen=cash[BRAND] - holds.get(BRAND, 0),
                             media_budget_fen=self.market._budget[BRAND], stocks=stocks, outlets=outlets,
                             media=media, dealer_requests=dealers, retail_terms=terms,
                             receivables_fen=dict(receivables), last_receipt=self.last_receipt)
        if self.dynamic:
            macro = self.market.macro_view(BRAND)
            notices = []
            for notice in macro.notices:
                row = asdict(notice)
                row["effective_week"] = row.pop("effective_period") + 1
                row["announced_week"] = row.pop("announced_at") + 1
                row["published_week"] = row.pop("readable_at") + 1
                notices.append(row)
            self._opening.update(
                public_competitor_prices=self._prices(),
                promotion_terms=dict(min_price_fen=0 if self.flex_price else 23900,
                                     max_price_fen=MAX_JSON_PRICE_FEN if self.flex_price else RETAIL_FEN,
                                     effective_week=self.period + 2, last_week=OPERATING_WEEKS),
                market_research=published_research(self._research, self.research_mode),
                macro_notices=notices, macro_indicators=[asdict(row) for row in macro.indicators])
            self._rival_view = self._prepare_rival_view(cash, holds, supplied, free, transit)
        if self.risk:
            def forecast():
                outlook = {}
                for p, (onset, end, _) in self._season.items():
                    rng = stream(self.seed, "nanchuang-public-outlook", self.period, p)
                    lead = self.period + 3
                    probability = (.65 if onset <= lead <= end else .35) + float(rng.uniform(-.30, .30))
                    outlook[p] = round(probability, 2)
                return outlook
            outlook = facts.get("regional_forecast", forecast) if self.access else forecast()
            self._opening.update(dealer_offers=dealer_offers, warm_outlook=outlook)
        if self.premium:
            week = self.period + 1
            def offers():
                return core.open_auctions(self.seed, week, self.spec.populations, history=self.commitment)
            self._opening.update(
                premium_auctions=facts.get("placement_offers", offers) if self.access else offers(),
                premium_refunds_fen=core.scheduled_return(week, self._refunds, BRAND),
                premium_awards=[dict(province=p, opens_week=t, last_week=t + core.TERM_WEEKS - 1,
                                     winner=winner) for (p, t), winner in sorted(self._awards.items())
                                if t + core.TERM_WEEKS > week])
        if self.commitment:
            # Only awards already announced before this opening are observable.
            self._rival_view["previous_winners"] = {p: owner for (p, _), owner in self._awards.items()}
            self._rival_view["reservations"] = {
                row["province"]: self.provinces[row["province"]] // 45000
                for row in self._opening["premium_awards"]
                if row["winner"] == ACTIVE_RIVAL and week + 3 >= row["opens_week"]
            }
        if self.access:
            self._opening["credit_offers"] = {
                p: dict(unit_price_fen=c.unit_price + 2500, due_week=self.period + 5,
                        max_units=min(free[c.source_stock], self.grants[c.id].max_units, wanted_units))
                for p, c in self._active_dealers.items()
                for wanted_units in [max(0, round(5000 * self.provinces[p] / self.population)
                                         - free[c.stock] - transit[c.stock])]}
            self._opening["dealer_invoices"] = [
                dict(province=p, due_week=t+1, unpaid_fen=n) for p,t,n in self.access.invoices]
            for key, row in outlets.items():
                row["display_fee_fen"] = 9500 if key.endswith("/连锁") else 5500
            self._opening_facts = facts.finish()
        return self._opening

    def observe(self):
        with self._lock:
            return deepcopy(self._open())

    def step(self, action):
        with self._atomic_week():
            self._operate(action)

    def _collect(self, facts, period):
        payments, remaining, receipt = facts.get(
            "dealer_collections", lambda: self.access.collections(self, period=period))
        return list(map(tuple, payments)), list(map(tuple, remaining)), receipt

    def _operate(self, action, recorded=None):
        facts = CalendarConditions(recorded)
        opening = self._open()
        allowed = ("buy", "outlets", "media", "dealer_limits") + (("promotion",) if self.dynamic else ())
        if self.premium:
            allowed += ("premium_bids",)
        if self.access:
            allowed += ("credit_units",)
        _mapping(action, allowed, "action")
        slot = opening["slot"]
        buys = _mapping(action.get("buy", {}), opening["stocks"], "buy")
        shifts = _mapping(action.get("outlets", {}), opening["outlets"], "outlets")
        media = _mapping(action.get("media", {}), opening["media"], "media")
        caps = _mapping(action.get("dealer_limits", {}), opening["dealer_requests"], "dealer_limits")
        promotions = _mapping(action.get("promotion", {}), self.provinces, "promotion")
        if promotions and self.period == OPERATING_WEEKS - 1:
            raise InvalidAction("no new promotion after the last operating week")
        for price in promotions.values():
            _units(price, MAX_JSON_PRICE_FEN if self.flex_price else RETAIL_FEN, "promotion price")
            if not self.flex_price and price < 23900:
                raise InvalidAction("promotion price must be at least 23900 fen")
        cash_needed = media_needed = 0
        bids = _mapping(action.get("premium_bids", {}), opening.get("premium_auctions", {}), "premium_bids")
        for province, price in bids.items():
            offer = opening["premium_auctions"][province]
            _units(price, opening["cash_fen"], "premium bid")
            if price < offer["floor_fen"]:
                raise InvalidAction("premium bid is below the posted floor")
            cash_needed += price + offer["deposit_fen"]
        orders, changes, requests = defaultdict(list), [], []
        for stock, units in buys.items():
            offer = opening["stocks"][stock]
            _units(units, offer["max_buy_units"], stock)
            if units:
                orders[BRAND].append(ReplenishmentOrder(slot + "/" + stock, stock, BRAND, self.period, units))
                cash_needed += units * offer["unit_price_fen"]
        for key, entry in shifts.items():
            _mapping(entry, ("sign", "list", "withdraw"), key)
            row = opening["outlets"][key]
            sign = _units(entry.get("sign", 0), row["remaining_candidates"], key + " sign")
            withdraw = _units(entry.get("withdraw", 0), row["listed"], key + " withdraw")
            room = row["signed"] - row["listed"] + withdraw - row["pending_listing"]
            listing = _units(entry.get("list", 0), room, key + " list")
            if sign or listing or withdraw:
                changes.append(OutletAction(key, sign=sign, list_outlets=listing, withdraw=withdraw))
                cash_needed += listing * row["listing_fee_fen"]
        for key, contacts in media.items():
            offer = opening["media"][key]
            _units(contacts, offer["max_contacts"], key)
            if contacts:
                province, channel = key.split("/", 1)
                amount = contacts * offer["price_fen"]
                requests.append(Request(BRAND, BRAND, CREATIVE, province, channel, slot, contacts, amount))
                media_needed += amount
        if media_needed > opening["media_budget_fen"]:
            raise InvalidAction("requested media exceeds remaining annual authorization")
        if cash_needed + media_needed > opening["cash_fen"] and self.premium:
            raise InvalidAction("procurement, listing fees, media and premium bids exceed opening cash")
        if cash_needed + media_needed > opening["cash_fen"]:
            raise InvalidAction("procurement, listing fees and media reservations exceed opening cash")

        new_invoices, display = [], []
        if self.access:
            credit = _mapping(action.get("credit_units", {}), opening["credit_offers"], "credit_units")
            for key, row in opening["outlets"].items():
                # Customers may keep or withdraw displays before weekly billing.
                amount = (row["listed"] - shifts.get(key, {}).get("withdraw", 0)) * row["display_fee_fen"]
                if amount:
                    province, kind = key.split("/")
                    display.append((province, BRAND, kind + "上架服务方", amount))
            if cash_needed + media_needed + sum(x[3] for x in display) > opening["cash_fen"]:
                raise InvalidAction("insufficient cash including retained displays")
        for p, requested in opening["dealer_requests"].items():
            if self.access:
                offer = opening["credit_offers"][p]
                units = _units(credit.get(p, 0), offer["max_units"], "credit_units")
                if units:
                    contract = self._active_dealers[p]
                    key = contract.id + "/账期"
                    orders[contract.buyer].append(ReplenishmentOrder(slot + "/" + key, key, contract.buyer, self.period, units))
                    new_invoices.append((p, offer["due_week"] - 1, units * offer["unit_price_fen"]))
                    requested = max(0, requested - units)
            cap = caps.get(p, requested)
            if self.flex_price:
                if type(cap) is not int or cap < 0:
                    raise InvalidAction(f"{p} dealer limit must be a nonnegative integer")
                units = min(cap, requested)
            else:
                units = _units(cap, requested, p + " dealer limit")
            if units:
                contract = self._active_dealers[p]
                order = ReplenishmentOrder(slot + "/" + contract.id, contract.id, contract.buyer, self.period, units)
                orders[contract.buyer].append(order)
        media_cursor = self.accounts.media_cursor
        rival_action, rival_memory = {}, None
        if self.dynamic:
            def rival_policy():
                return rival_decide(self._rival_view, self._rival_memory, reactive=self.rival_reactive)
            rival_action, rival_memory = facts.get("rival_decision", rival_policy) if self.access else rival_policy()
            rival_cost = 0
            for stock, units in rival_action["buy"].items():
                offer = self._rival_view["stocks"][stock]
                _units(units, offer["max_buy_units"], "rival buy")
                rival_cost += units * offer["unit_price_fen"]
                orders[ACTIVE_RIVAL].append(ReplenishmentOrder(
                    slot + "/" + stock, stock, ACTIVE_RIVAL, self.period, units))
            if rival_cost > self._rival_view["cash_fen"]:
                raise RuntimeError("rival policy overspent its own wallet")
        payments, bid_receipt = (), {}
        if self.premium:
            offers = opening["premium_auctions"]
            def place_bids():
                return core.bidder(self.seed, opening["week"], offers, self._rival_view,
                                   (self._rival_view["cash_fen"] - rival_cost) // 2, opening["warm_outlook"])
            rival_bids = facts.get("rival_placement_bids", place_bids) if self.access else place_bids()
            def clear_placements():
                return core.settle(opening["week"], offers, bids, rival_bids, ACTIVE_RIVAL,
                                   self._awards, self._refunds)
            if self.access:
                def placement_entries():
                    awards, refunds, payments, receipt = clear_placements()
                    grants = [[p, t, winner] for (p, t), winner in awards.items() if (p, t) not in self._awards]
                    return dict(grants=grants, outstanding=refunds, transfers=payments, receipt=receipt)
                entries = facts.get("placement_settlement", placement_entries)
                awards = {**self._awards, **{(p, t): winner for p, t, winner in entries["grants"]}}
                refunds = [(due, tuple(payment)) for due, payment in entries["outstanding"]]
                payments, bid_receipt = entries["transfers"], entries["receipt"]
            else:
                awards, refunds, payments, bid_receipt = clear_placements()
        if self.access:
            rival_held = sum(amount for _, actor, _, amount in payments if actor == ACTIVE_RIVAL)
            advertising = facts.get("rival_channel_spend", lambda: self.access.spend(
                self, opening, self._rival_view["cash_fen"] - rival_cost - rival_held))
            payments = [*payments, *advertising, *display, *self._collections]
            issues = facts.get("issued_invoices", lambda: new_invoices)
            if list(map(tuple, issues)) != new_invoices:
                raise ValueError("issued invoices differ from accepted credit orders")
        terms = self.access.terms(self.spec, opening) if self.access else None
        if self.commitment:
            week = self.period + 1
            draw = facts.get("event_traffic", lambda: core.attendance(self.seed, week, self._awards))
            terms = self.access.event_terms(self.spec, opening, self._rival_view, shifts, draw, terms)
        self.world.step(slot, orders=orders, requests=requests, outlet_actions={BRAND: changes},
                        quotes=self._quotes() if self.dynamic else None,
                        terms=terms,
                        inputs=self._journal(action, self._opening_facts, facts) if self.access else action,
                        payments=tuple((payer, payee, amount) for _, payer, payee, amount in payments))
        self.accounts.capture(self.world, self.period, operating_payments=payments)
        if self.premium:
            self._awards, self._refunds = awards, refunds
        if self.dynamic:
            self.rival_history.append(dict(week=self.period + 1, view=deepcopy(self._rival_view),
                                           action=deepcopy(rival_action)))
            self._rival_memory = rival_memory
            self._promotions = {BRAND: dict(promotions), ACTIVE_RIVAL: dict(rival_action["promotion"])}
            if self.period % 4 == 0:
                self._research = research_wave(self.spec, self.market, self.seed, self.period,
                                               terms=terms if self.commitment else None)
        self.period += 1
        self._opening = None
        self.last_receipt = self._closed_receipt(media_cursor)
        if self.access:
            self.access.update(self.last_receipt, advertising)
            self.access.invoices = self._remaining + new_invoices
            self.last_receipt.update(credit_settlement=self._credit_receipt,
                                     display_paid_fen={p + "/" + payee: n for p, _, payee, n in display})
        if self.premium:
            self.last_receipt["premium_bids"] = bid_receipt
        if self.dynamic:
            self._rival_receipt = self._closed_receipt(media_cursor, ACTIVE_RIVAL)
            if self.commitment:
                self.access.demonstrations(self.last_receipt, self._rival_receipt)

    @staticmethod
    def _journal(action, opening, trading):
        # World freezes the scenario submission alongside the authorized retail instructions.
        return dict(action=action, opening=list(map(list, opening)), trading=list(map(list, trading.finish())))

    def _closed_receipt(self, media_cursor, actor=BRAND):
        receipt = _receipt(self.period)
        if self.flex_price and actor == BRAND:
            receipt.update(signed_gross_fen={}, signed_channel_fee_fen={})
        fields = {key: Counter() for key in receipt if key != "week"}
        trade = self.market._trade_history[-1]
        for row in trade["orders"].values():
            if row["seller"] == actor and row["delivered"]:
                key = row["stock"].rsplit("/", 1)[0] + "/" + row["channel"]
                fields["sold_units"][row["stock"]] += row["delivered"]
                fields["signed_by_channel"][key] += row["delivered"]
                if self.flex_price and actor == BRAND:
                    fields["signed_gross_fen"][key] += row["delivered"] * row["price"]
                    fields["signed_channel_fee_fen"][key] += row["delivered"] * row["fee"]
        for stage, output in (("requested", "returns_requested"), ("refunds", "refunded_units")):
            for row in trade["returns"][stage]:
                if row["seller"] == actor:
                    key = row["stock"].rsplit("/", 1)[0] + "/" + row["channel"]
                    fields[output][key if actor == BRAND else row["stock"]] += row["units"]
                    if stage == "refunds":
                        fields["refund_fen"][key] += row["seller_amount"]
        for row in trade["payouts"]:
            if row["seller"] == actor:
                quote = self.market._trade.quotes[row["quote_id"]]
                fields["payout_fen"][quote.agreement_id] += row["seller_amount"]
        for row in self.market._rows[media_cursor:]:
            if row["actor"] == actor:
                key = row["audience"] + "/" + row["channel"]
                fields["media_contacts"][key] += row["delivered"]
                fields["media_paid_fen"][key] += row["paid"]
                fields["media_requested"][key] += row["reserved"] // self.accounts.prices[
                    row["slot"], row["audience"], row["channel"]]
        for shipment_id in self.market._supply_history[-1].get("wholesale_dispatched", ()):
            shipment = self.market._shipments[shipment_id][0]
            if shipment.supplier == actor:
                fields["wholesale_sold_units"][shipment.stock.rsplit("/", 1)[0]] += shipment.units
        receipt.update({key: dict(counts) for key, counts in fields.items()})
        return receipt

    def clear_week(self):
        """Settle exactly one week after the operating season."""
        with self._atomic_week():
            self._clear_week()

    def _clear_week(self, recorded=None):
        facts = CalendarConditions(recorded)
        t = self.accounts.period + 1
        if not OPERATING_WEEKS <= t < len(self.spec.slots):
            raise ValueError("no clearing week at this opening")
        if self.premium and self._refunds:
            raise RuntimeError("unsettled premium deposits")
        payments = []
        if self.access:
            payments, remaining, _ = self._collect(facts, t)
        self.world.step(self.spec.slots[t].id, orders={},
                        inputs=self._journal(None, (), facts) if self.access else None,
                        payments=tuple((a, b, n) for _, a, b, n in payments))
        if self.access:
            self.period = t
            self.access.invoices = remaining
        self.accounts.capture(self.world, t, operating_payments=payments)
        if self.world.next_slot is None:
            self._closing_report()

    def finish(self):
        with self._lock:
            if self._result is not None:
                return dict(self._result)
            if self.accounts.period + 1 < OPERATING_WEEKS:
                raise ValueError("finish requires exactly 53 weekly decisions")
            while self.world.next_slot is not None:
                self.clear_week()
            return dict(self._result)

    def _closing_report(self):
        if self.access and self.access.invoices:
            raise RuntimeError("unsettled dealer invoices")
        trade = self.market._trade
        unpaid = 0
        if trade.return_lots:
            # An insolvent merchant can still owe a due refund after the last
            # payout. Count the original seller's liability at face value.
            obligations = Counter()
            for lot in trade.return_lots:
                q = trade.quotes[trade.orders[lot.order_id].quote_id]
                due = (lot.signed_period + q.return_policy.request_lag + q.return_policy.inspection_lag
                       + q.return_policy.refund_lag)
                if due >= len(self.spec.slots):
                    raise RuntimeError("refund maturity lies outside the settlement calendar")
                obligations[lot.order_id, lot.signed_period] += lot.unpaid
                if q.seller == BRAND:
                    unpaid += lot.unpaid * (q.price - q.fee)
            if (obligations != self.accounts.pending_refunds or trade.clearing or trade.payables
                    or any(o.pending for o in trade.orders.values()) or self.accounts.inbound.total()
                    or self.accounts.return_transit.total() or self.accounts.pending_sign.total()
                    or self.accounts.pending_list.total() or self.accounts.payables.total()):
                raise RuntimeError("unreconciled terminal obligations")
        else:
            self.accounts.finish(self.world)
        row = self.accounts.national_rows[-1]
        cash, units = row["brand_cash_fen"], row["brand_on_hand"]
        salvage = 0 if self.risk else units * SALVAGE_FEN
        self._result = dict(operating_weeks=OPERATING_WEEKS, clearing_weeks=self.clearing_weeks,
                            brand_cash_fen=cash, brand_on_hand=units, salvage_value_fen=salvage,
                            initial_cash_fen=self.spec.balances[BRAND], unpaid_refund_fen=unpaid,
                            operating_gain_fen=cash + salvage - unpaid - self.spec.balances[BRAND],
                            accounting_checks=self.accounts.checks)
