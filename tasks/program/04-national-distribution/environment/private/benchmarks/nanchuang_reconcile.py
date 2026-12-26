"""Rebuild weekly regional stock and outlet counts and the shared cash ledger from receipts."""
import csv
from collections import Counter, defaultdict
from pathlib import Path


def _write_csv(path, rows):
    fields = dict.fromkeys(k for row in rows for k in row)
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(fields), restval=0)
        writer.writeheader()
        writer.writerows(rows)


class AnnualAccounts:
    """Trusted verifier of a single run. Read only the newest completed period."""

    def __init__(self, definition, stock_regions, *, brand=None):
        self.spec = definition
        self.regions = dict(stock_regions)
        if self.regions.keys() != definition.supply_products.keys():
            raise ValueError("each physical stock pool needs a province")
        self.provinces = sorted(set(self.regions.values()))
        self.brand = brand or definition.tracked_brand
        initial = definition.initial_supply
        self.central = Counter(initial.central)
        self.local = Counter(initial.on_hand)
        self.inbound = Counter()
        self.production = Counter()
        for due, stock, n in initial.transit:
            self.inbound[stock, due] += n
        for due, stock, n in initial.production:
            self.production[stock, due] += n
        self.cash = Counter(definition.balances)
        self.initial_cash = self.cash.total()
        self.budget = Counter(definition.budgets if definition.budgets is not None else definition.balances)
        self.contracts = {c.id: c for c in definition.wholesale_contracts}
        self.owners = {c.stock: c.buyer for c in self.contracts.values()}
        self.resale_stocks = {c.stock for c in self.contracts.values() if c.source_stock is not None
                              and c.supplier == self.brand}
        self.goods_available, self.buyer_units, self.scrap = Counter(), Counter(), Counter()
        for stock, province in self.regions.items():
            self.goods_available[province] += self.central[stock] + self.local[stock]
        for (stock, _), n in self.inbound.items():
            self.goods_available[self.regions[stock]] += n
        self.network_totals = {n.id: [n.initial_signed, n.initial_listed, n.max_outlets]
                               for n in definition.outlet_networks}
        self.pending_sign, self.pending_list = Counter(), Counter()
        self.prices = {(s.id, p.audience, p.channel): p.price for s in definition.slots for p in s.pools}
        self.media_cursor = 0
        self.payables = Counter()
        self.clearing = Counter()
        self.return_transit = Counter()
        self.refund_due = Counter()
        self.pending_inspections, self.pending_refunds = Counter(), Counter()
        self.signatures = defaultdict(dict)
        self.regional_rows, self.national_rows, self.network_rows = [], [], []
        self.wallet_rows = []
        self.period = -1
        self.checks = 0

    def _eq(self, area, name, observed, expected):
        self.checks += 1
        if observed != expected:
            raise ValueError(f"W{self.period + 1:02d} {area} {name}: observed={observed!r}, expected={expected!r}")

    def capture(self, world, period, *, operating_payments=()):
        """Validate post-close balances, independently of the decision maker."""
        market = world.market
        self._eq("全国", "连续期号", period, self.period + 1)
        self.period = period
        trade = market._trade_history[-1]
        physical = market._supply_history[-1]
        self._eq("全国", "交易期", trade["period"], period)
        self._eq("全国", "供给期", physical["period"], period)
        rows = {p: Counter() for p in self.provinces}
        self.expect_transfers = Counter()
        self.brand_flow = Counter()
        self.before_cash = self.cash.copy()
        accepted = Counter()
        new_on_hand = Counter()
        moved = defaultdict(Counter)
        self._retail(market, trade, rows, moved, accepted, new_on_hand)
        terms = next(event.decision.terms for event in reversed(world.checkpoint().events)
                     if event.accepted and event.decision.slot == trade["slot"])
        leads = dict(terms.transfer_leads) if terms else {}
        self._stock(market, physical, trade, rows, moved, leads)
        self._outlets(world, trade, rows, accepted, new_on_hand)
        for province, payer, payee, amount in operating_payments:
            self._transfer(province, payer, payee, amount)
        for media in market._rows[self.media_cursor:]:
            p = media["audience"]
            self._eq(p, "媒体实付", media["paid"], media["delivered"] * self.prices[
                media["slot"], p, media["channel"]])
            self._eq(p, "媒体预留", media["reserved"], media["released"] + media["paid"])
            self._transfer(p, media["actor"], media["provider"], media["paid"])
            self.budget[media["actor"]] -= media["paid"]
            rows[p]["media_contacts"] += media["delivered"]
            rows[p]["media_fen"] += media["paid"]
        self.media_cursor = len(market._rows)
        ledger_transfers = Counter()
        for payer, payee, n in trade["transfers"]:
            ledger_transfers[payer, payee] += n
        self._eq("全国", "交易账与进货、上架、媒体款项", ledger_transfers, self.expect_transfers)
        self._eq("全国", "剩余媒体授权", Counter(market._budget), self.budget)
        for actor in sorted(set(self.cash) | set(market._cash)):
            self._eq(actor, "钱包余额（分）", market._cash.get(actor, 0), self.cash[actor])
            self.wallet_rows.append(dict(week=period+1, slot=trade["slot"], wallet=actor,
                                         opening_fen=self.before_cash[actor], net_fen=self.cash[actor]-self.before_cash[actor],
                                         closing_fen=market._cash.get(actor, 0),
                                         cash_gap_fen=market._cash.get(actor, 0)-self.cash[actor]))
        self._eq("全国", "品牌钱包净变动", self.cash[self.brand] - self.before_cash[self.brand], self.brand_flow.total())
        self._eq("全国", "清算中款项", trade["clearing"], self.clearing.total())
        self._eq("全国", "全部钱包加清算", sum(market._cash.values()) + trade["clearing"], self.initial_cash)
        self._eq("全国", "退货在途", trade["returns"]["in_transit"], self.return_transit.total())
        self._eq("全国", "待退款", trade["returns"]["refund_due"], self.refund_due.total())
        active_payables, escrow_by_region = Counter(), Counter()
        for payable in market._trade.payables:
            active_payables[payable.order_id, payable.due] += payable.units
            q = market._trade.quotes[market._trade.orders[payable.order_id].quote_id]
            escrow_by_region[self.regions[q.stock]] += payable.units * q.price
        self._eq("全国", "按原单未结零售货款件数", active_payables, self.payables)
        for p, row in rows.items():
            self._eq(p, "订单未付金额对区域清算账", escrow_by_region[p], self.clearing[p])
            self.goods_available[p] += row["produced"] + row["onward_in"] - row["onward_out"]
            self.buyer_units[p] += row["sold"] - row["return_requested"]
            self.scrap[p] += row["written_off"]
            physical_total = (row["central"] + row["in_transit"] + row["on_hand"] + self.buyer_units[p]
                              + self.return_transit[p] + self.scrap[p])
            self._eq(p, "物量总额含消费者保留、逆向在途与报废", physical_total, self.goods_available[p])
            row.update(brand_cash_flow_fen=self.brand_flow[p], clearing_fen=self.clearing[p],
                       return_transit=self.return_transit[p], refund_due_fen=self.refund_due[p],
                       buyer_retained=self.buyer_units[p], cumulative_written_off=self.scrap[p],
                       stock_gap=physical_total-self.goods_available[p],
                       clearing_gap_fen=escrow_by_region[p]-self.clearing[p])
        national = Counter()
        for row in rows.values():
            national.update(row)
        regional = [dict(week=period+1, slot=trade["slot"], province=p, **r) for p, r in rows.items()]
        total = dict(week=period+1, slot=trade["slot"], **national,
                     brand_cash_fen=market._cash[self.brand], brand_budget_fen=market._budget.get(self.brand, 0),
                     wallets_fen=sum(market._cash.values()),
                     cash_gap_fen=sum(market._cash.values()) + trade["clearing"] - self.initial_cash)
        self.regional_rows.extend(regional)
        self.national_rows.append(total)
        return regional, total

    def _cash_change(self, province, actor, amount):
        self.cash[actor] += amount
        if actor == self.brand:
            self.brand_flow[province] += amount

    def _transfer(self, province, payer, payee, amount):
        self.expect_transfers[payer, payee] += amount
        self._cash_change(province, payer, -amount)
        self._cash_change(province, payee, amount)

    def _retail(self, market, trade, rows, moved, accepted, new_on_hand):
        t = self.period
        for oid, order in trade["orders"].items():
            stock = order["stock"]
            p = self.regions[stock]
            q = market._trade.quotes[order["quote_id"]]
            n = order["delivered"]
            self._eq(p, f"订单 {oid} 件数", order["opening"] + order["accepted"], n + order["cancelled"] + order["pending"])
            accepted[stock] += order["accepted"]
            if order["booked"] == t:
                locks = dict(market._trade.orders[oid].locks)
                new_on_hand[stock] += n + locks.get(-1, 0)
            if not n:
                continue
            moved[stock]["sold"] += n
            amount = n * q.price
            rows[p]["retail_gross_fen"] += amount
            self._cash_change(p, order["buyer"], -amount)
            if order["service_paid"]:
                self._cash_change(p, q.seller, -order["service_paid"])
                self._cash_change(p, order["service_provider"], order["service_paid"])
            self.clearing[p] += amount
            due = order["settlement_due"]
            # Deferred zero-price orders have no payable. Same-week orders
            # still emit a zero-value payout event for the signed units.
            if amount or due == t:
                self.payables[oid, due] += n
            if q.return_policy and q.return_policy.probability:
                self.signatures[t + q.return_policy.request_lag][oid, t] = n
        for payout in trade["payouts"]:
            q = market._trade.quotes[payout["quote_id"]]
            p = self.regions[q.stock]
            n = payout["units"]
            self._eq(p, "渠道分账", payout["channel_amount"], n * q.fee)
            self._eq(p, "卖家回款", payout["seller_amount"], n * (q.price-q.fee))
            oid = payout["order_id"]
            self._eq(p, "回款期", t, payout["signed_period"] + market._trade.orders[oid].settlement_lag)
            self._cash_change(p, q.seller, payout["seller_amount"])
            self._cash_change(p, q.channel, payout["channel_amount"])
            if q.seller == self.brand:
                rows[p]["brand_retail_payout_fen"] += payout["seller_amount"]
            self.clearing[p] -= n * q.price
            self.payables[oid, t] -= n
        eligible = self.signatures.pop(t, {})
        returns = trade["returns"]
        for r in returns["requested"]:
            key = r["order_id"], r["signed_period"]
            p = self.regions[r["stock"]]
            self._eq(p, "退货申请不超原单签收", r["units"] <= eligible.pop(key, 0), True)
            self.pending_inspections[key] += r["units"]
            self.return_transit[p] += r["units"]
            rows[p]["return_requested"] += r["units"]
        for r in returns["inspected"]:
            key = r["order_id"], r["signed_period"]
            p = self.regions[r["stock"]]
            q = market._trade.quotes[r["quote_id"]]
            policy = q.return_policy
            self._eq(p, "验收入库日期", t, r["signed_period"] + policy.request_lag + policy.inspection_lag)
            self._eq(p, "按原单退货验收", r["units"], self.pending_inspections.pop(key, 0))
            self._eq(p, "退货去向", r["units"], r["restocked"] + r["written_off"])
            self.return_transit[p] -= r["units"]
            self.pending_refunds[key] += r["units"]
            self.refund_due[p] += r["units"] * q.price
            moved[r["stock"]]["restocked"] += r["restocked"]
            rows[p]["written_off"] += r["written_off"]
        for r in returns["refunds"]:
            key = r["order_id"], r["signed_period"]
            p = self.regions[r["stock"]]
            q = market._trade.quotes[r["quote_id"]]
            n = r["units"]
            self._eq(p, "原单退款额", r["amount"], n * q.price)
            self._eq(p, "商家退款额", r["seller_amount"], n * (q.price - q.fee))
            self._eq(p, "渠道退款额", r["channel_amount"], n * q.fee)
            self._eq(p, "退款不超已验收件数", n <= self.pending_refunds[key], True)
            self.pending_refunds[key] -= n
            self.refund_due[p] -= r["amount"]
            self._cash_change(p, r["buyer"], r["amount"])
            if r["from_clearing"]:
                self._eq(p, "清算退款额", r["from_clearing"], r["amount"])
                self.clearing[p] -= r["amount"]
                oid, signed = key
                self.payables[oid, signed + market._trade.orders[oid].settlement_lag] -= n
            else:
                self._cash_change(p, q.seller, -r["seller_amount"])
                self._cash_change(p, q.channel, -r["channel_amount"])
                if q.seller == self.brand:
                    rows[p]["brand_refund_debit_fen"] += r["seller_amount"]
            rows[p]["refunded_units"] += n
            rows[p]["refund_fen"] += r["amount"]
        for counter in (self.payables, self.pending_refunds):
            if min(counter.values(), default=0) < 0:
                raise ValueError(f"W{t+1:02d} original order was paid or refunded twice")
            counter += Counter()  # discard discharged batches

    def _stock(self, market, physical, trade, rows, moved, leads):
        t = self.period
        plan = self.spec.supply_periods[trade["slot"]]
        for stock, n in plan.starts.items():
            self.production[stock, t + self.spec.supply_products[stock].production_lead] += n
        for stock, n in plan.transfers.items():
            lead = leads.get(stock, self.spec.supply_products[stock].transfer_lead)
            self.inbound[stock, t + lead] += n
            moved[stock]["factory_shipped"] += n
        for oid in physical.get("wholesale_dispatched", ()):
            shipment, _, _ = market._shipments[oid]
            c = self.contracts[shipment.contract]
            p = self.regions[c.stock]
            n = shipment.units
            self._eq(p, "批发单价与实付", shipment.amount, n * c.unit_price)
            lead = leads.get(c.stock, self.spec.supply_products[c.stock].transfer_lead)
            self._eq(p, "批发交期", shipment.due, t + lead)
            self.inbound[c.stock, shipment.due] += n
            if c.source_stock is None:
                moved[c.stock]["factory_shipped"] += n
                rows[p]["procurement_fen"] += shipment.amount
            else:
                moved[c.source_stock]["onward_out"] += n
                moved[c.stock]["onward_in"] += n
                rows[p]["wholesale_resale_fen"] += shipment.amount
            self._transfer(p, c.buyer, c.supplier, shipment.amount)
        transit_by_stock = Counter()
        for due, stock, n in market._supply.transit:
            transit_by_stock[stock, due] += n
        production_by_stock = Counter()
        for due, stock, n in market._supply.production:
            production_by_stock[stock, due] += n
        expected_transit = Counter()
        for (stock, due), units in self.inbound.items():
            if due > t:
                expected_transit[stock] += units
        for stock, p in self.regions.items():
            flows = moved[stock]
            arrived = self.inbound.pop((stock, t), 0)
            completed = self.production.pop((stock, t), 0)
            self.central[stock] += completed - flows["factory_shipped"]
            self.local[stock] += arrived + flows["restocked"] - flows["sold"] - flows["onward_out"]
            stock_row = physical["skus"][stock]
            for item, observed, expected in (
                    ("中央现货", market._supply.central[stock], self.central[stock]),
                    ("地方现货", market._supply.on_hand[stock], self.local[stock]),
                    ("调拨到货", stock_row["arrived"], arrived),
                    ("终端签收", stock_row["delivered"], flows["sold"]),
                    ("可售回库", stock_row["restocked"], flows["restocked"]),
                    ("期末在途", stock_row["in_transit"], expected_transit[stock]),
                    ("自由现货及旧单预留", trade["free_on_hand"][stock] +
                     trade["stock_holds"].get((stock, -1), 0), self.local[stock])):
                self._eq(p, f"{stock} {item}", observed, expected)
            rows[p].update(flows)
            rows[p].update(arrived=arrived, produced=completed, central=self.central[stock],
                           on_hand=self.local[stock], in_transit=expected_transit[stock])
            if stock in self.owners:
                ownership = physical["ownership"][stock]
                self._eq(p, f"{stock} 当地货权", ownership["on_hand_owner"], self.owners[stock])
                self._eq(p, f"{stock} 在途货权", ownership["transit_owner"], self.owners[stock])
                if self.owners[stock] == self.brand:
                    prefix = "brand"
                else:
                    prefix = "dealer" if stock in self.resale_stocks else "other"
                rows[p][prefix + "_on_hand"] += self.local[stock]
                rows[p][prefix + "_in_transit"] += expected_transit[stock]
        self._eq("全国", "逐仓逐到期日在途", transit_by_stock, self.inbound)
        self._eq("全国", "逐仓逐到期日在制品", production_by_stock, self.production)

    def _outlets(self, world, trade, rows, accepted, new_on_hand):
        t = self.period
        if not self.spec.outlet_networks:
            return
        network_history = world.market._outlet_history[-1]["networks"]
        actions = {a.network: a for _, a in world._events[-1].decision.outlet_actions}
        for network in self.spec.outlet_networks:
            key, p, stock = network.id, network.province, network.stock
            signed, listed, target = self.network_totals[key]
            action = actions.get(key)
            sign = action.sign if action else 0
            listing = action.list_outlets if action else 0
            withdraw = action.withdraw if action else 0
            if action and action.stocking_target is not None:
                target = action.stocking_target
            if sign:
                self.pending_sign[key, t + network.sign_lag] += sign
            if listing:
                self.pending_list[key, t + network.listing_lag] += listing
            effective_sign = self.pending_sign.pop((key, t), 0)
            effective_list = self.pending_list.pop((key, t), 0)
            signed += effective_sign
            listed += effective_list - withdraw
            self.network_totals[key] = [signed, listed, target]
            receipt = network_history[key]
            fee = listing * network.listing_fee
            self._eq(p, f"{key} 上架费", receipt.get("listing_fee_paid", 0), fee)
            if fee:
                self._transfer(p, network.actor, network.fee_recipient, fee)
            free = self.local[stock] - trade["stock_holds"].get((stock, -1), 0)
            for when, qty in (("opening", free + new_on_hand[stock]), ("closing", free)):
                status = receipt[when]
                expected = dict(signed=signed, listed=listed, stocking_target=target, free_on_hand=qty,
                                stocked=min(listed, target, qty))
                for field, value in expected.items():
                    self._eq(p, f"{key} {when}.{field}", status[field], value)
            before, after = receipt["opening"], receipt["closing"]
            pending_sign = Counter({due: n for (nid, due), n in self.pending_sign.items() if nid == key})
            pending_list = Counter({due: n for (nid, due), n in self.pending_list.items() if nid == key})
            self._eq(p, f"{key} 待签约窗口", dict(after["sign_due"]), dict(pending_sign))
            self._eq(p, f"{key} 待上架窗口", dict(after["listing_due"]), dict(pending_list))
            self._eq(p, f"{key} 跨入口可接额度", accepted[stock] <= before["stocked"] * network.weekly_units_per_outlet, True)
            counts = dict(sign_applied=sign, listing_applied=listing, new_signed=effective_sign,
                          new_listed=effective_list, withdrawn=withdraw, signed_outlets=signed,
                          listed_outlets=listed, stocked_open=before["stocked"], stocked_close=after["stocked"],
                          sign_pending=pending_sign.total(), listing_pending=pending_list.total(), listing_fee_fen=fee,
                          outlet_gap=abs(after["signed"]-signed) + abs(after["listed"]-listed)
                          + abs(after["stocked"]-min(listed, target, free)))
            rows[p].update(counts)
            self.network_rows.append(dict(week=t+1, slot=trade["slot"], province=p, network=key, **counts))

    def finish(self, world):
        market = world.market
        self._eq("全国", "最终待付/在途/未了退货及网点承诺",
                 (self.payables.total(), self.inbound.total(), self.return_transit.total(), self.refund_due.total(),
                  len(market._trade.return_lots), market._trade.clearing, len(market._trade.payables),
                  sum(o.pending for o in market._trade.orders.values()), self.pending_list.total(), self.pending_sign.total()),
                 (0,) * 10)

    def write(self, path):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        for name, rows in (("province_weekly", self.regional_rows), ("national_weekly", self.national_rows),
                           ("network_weekly", self.network_rows), ("wallet_weekly", self.wallet_rows)):
            _write_csv(path / (name + ".csv"), rows)
        return dict(weeks=len(self.national_rows), provinces=len(self.provinces),
                    province_weeks=len(self.regional_rows), network_weeks=len(self.network_rows),
                    wallet_weeks=len(self.wallet_rows), checks=self.checks,
                    max_region_stock_gap=max(abs(r["stock_gap"]) for r in self.regional_rows),
                    max_network_count_gap=max((r["outlet_gap"] for r in self.network_rows), default=0),
                    max_region_clearing_gap_fen=max(abs(r["clearing_gap_fen"]) for r in self.regional_rows),
                    max_wallet_gap_fen=max(abs(r["cash_gap_fen"]) for r in self.wallet_rows),
                    max_national_cash_gap_fen=max(abs(r["cash_gap_fen"]) for r in self.national_rows))
