"""Seasonal nut procurement with a one-time, capacity-backed contract assignment."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from benchmarks import nut_gifting_v3_market as prior
from marketing_sim import sampling

retail = prior.retail
VERSION = "3.1.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = prior.ROUNDS, prior.OPERATING_DAYS, prior.CLEARING_ROUNDS
InvalidAction = prior.InvalidAction
LOTS = {1: retail.RAW_OPEN, **retail.RAW_IN}


class Session(prior.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes()+bytes.fromhex(self.definition_hash)).hexdigest()
        # Separately contracted industrial demand. It cannot use retail or wholesale demand signals.
        rng = sampling.stream(seed, "nut-processing-assignment")
        self.capacity = {day: int(units*rng.uniform(.90,.96)) for day, units in LOTS.items()}
        self.transfer_rate = int(rng.integers(25,56))
        self.flat_fee = int(rng.integers(1000,2201))*100
        self.assigned = dict.fromkeys(LOTS, 0)
        self.processor_received = 0
        self.assignment_fee = 0
        self.book["assignment_fee_fen"] = 0

    def _offer(self, due):
        offer = super()._offer(due)
        offer["units"] -= self.assigned[due]
        return offer

    def observe(self):
        view = super().observe()
        day = view["day"]
        contract = view["contract"]
        assigned = sum(self.assigned.values())
        contract.update(units=prior.CONTRACT_UNITS-assigned, payable_fen=(prior.CONTRACT_UNITS-assigned)*self.contract_price,
                        original_units=prior.CONTRACT_UNITS, assigned_units=assigned,
                        assigned_by_lot={str(d):q for d,q in self.assigned.items()},
                        assignment_fee_fen=self.assignment_fee)
        if day > 1:
            view["stock"]["raw_units"] -= self.assigned.get(day,0)
        for date in contract["remaining_deliveries"]:
            contract["remaining_deliveries"][date] -= self.assigned[int(date)]
        if day == 1:
            contract["assignment_offer"] = dict(capacity=sum(self.capacity.values()),
                lot_capacity={str(d):q for d,q in self.capacity.items()},
                fixed_fee_fen=self.flat_fee, per_unit_fee_fen=self.transfer_rate,
                processor_unit_payable_fen=self.contract_price)
        return view

    def step(self, action):
        if not isinstance(action, dict):
            raise InvalidAction("expected an action object")
        a = dict(action)
        units = a.pop("assign_units",0)
        cap = sum(self.capacity.values()) if self.day == 0 else 0
        if type(units) is not int or not 0 <= units <= cap:
            raise InvalidAction("assign_units exceeds the opening offer or falls outside the first day")
        forwarded = a.get("forward_units",0)
        due = self.day+3
        if type(forwarded) is not int or not 0 <= forwarded <= retail.RAW_IN.get(due,0)-self.assigned.get(due,0):
            raise InvalidAction("cannot forward shares already assigned to the processor")
        if units:
            # Validate all fields before accepting the irrevocable amendment.
            if a.get("wholesale_floor_fen",0) != 0 or type(a.get("wholesale_floor_fen",0)) is not int:
                raise InvalidAction("invalid wholesale floor on the first day")
            retail.validated({k:v for k,v in a.items() if k not in ("forward_units","wholesale_floor_fen")})
            fee = self.flat_fee+units*self.transfer_rate
            if fee > self.cash:
                raise InvalidAction("insufficient procurement cash for assignment")
            # Largest remainders, with earlier deliveries winning ties.
            self.assigned = {d:units*q//cap for d,q in self.capacity.items()}
            leftover = units-sum(self.assigned.values())
            ranking = sorted(self.capacity, key=lambda d: (-(units*self.capacity[d]%cap),d))
            for d in ranking[:leftover]:
                self.assigned[d]+=1
            self.assignment_fee=fee
            self.cash-=fee
            self.resource_paid["brand"]["assignment"]=fee
        return super().step(a)

    def _advance(self, action, day):
        processed = self.assigned.get(day,0)
        self.raw -= processed
        self.raw_sold += processed
        self.processor_received += processed
        super()._advance(action,day)
        if day == 1:
            self.book["assignment_fee_fen"] = self.assignment_fee
            self.recent["finance_fen"].update(ingredient_fen=(prior.CONTRACT_UNITS-sum(self.assigned.values()))*self.contract_price,
                                             assignment_fee_fen=self.assignment_fee)

    def finish(self):
        if self.final_settlement is None:
            # Base settlement checks retail orders, stock, rival trading and cash. Then reconcile
            # all three owners of the original contract: shop, processor and wholesale customer.
            result = retail.Session.finish(self)
            l = result["ledger"]
            assigned = sum(self.assigned.values())
            retained = prior.CONTRACT_UNITS-assigned
            used, remainder = divmod(l["ingredient_fen"],retail.RAW_COST)
            unsold = self.raw-self.paid_stock["raw"]
            forwarded = sum(t["brand_units"] for t in self.trades.values())
            rival = sum(t["rival_units"] for t in self.trades.values())
            if (remainder or unsold < 0 or assigned != self.processor_received
                    or any(not 0<=q<=self.capacity[d]<=LOTS[d] for d,q in self.assigned.items())
                    or retained != used+forwarded+unsold or set(self.trades) != set(retail.RAW_IN)
                    or self.buyer_stock+self.sell_through != self.buyer_open+forwarded+rival
                    or self.wholesale_fen != sum(t["brand_receivable_fen"] for t in self.trades.values())
                    or self.rival_wholesale_fen != sum(t["rival_receivable_fen"] for t in self.trades.values())):
                raise RuntimeError("assignment, processing receipt or wholesale delivery does not reconcile")
            for d,t in self.trades.items():
                if (t["market_high"]>t["high_capacity"] or t["market_low"]>t["low_capacity"]
                        or not 0<=t["brand_units"]<=t["brand_submitted"]<=LOTS[d]-self.assigned[d]
                        or not 0<=t["rival_units"]<=t["rival_submitted"]<=LOTS[d]
                        or t["market_high"]+t["market_low"] != t["brand_units"]+t["rival_units"]
                        or t["brand_receivable_fen"]+t["rival_receivable_fen"] !=
                        t["market_high"]*t["high_fen"]+t["market_low"]*t["low_fen"]):
                    raise RuntimeError("wholesale slot or proceeds mismatch")
            l.update(original_contract_units=prior.CONTRACT_UNITS, contract_units=retained, original_payable_fen=prior.CONTRACT_UNITS*self.contract_price,
                     ingredient_fen=retained*self.contract_price, assigned_units=assigned, processor_delivered_units=self.processor_received,
                     processor_payable_fen=assigned*self.contract_price, assigned_by_lot={str(d):v for d,v in self.assigned.items()},
                     standard_consumed=used,standard_unsold=unsold,recovery_fen=unsold*self.recovery_price,
                     wholesale_fen=self.wholesale_fen,wholesale_units=forwarded,rival_raw_consumed=self.rival_raw_used-rival,
                     rival_wholesale_units=rival,rival_wholesale_fen=self.rival_wholesale_fen,buyer_closing_stock=self.buyer_stock,
                     buyer_opening_stock=self.buyer_open,buyer_sell_through=self.sell_through,
                     wholesale_trades={str(d):dict(t) for d,t in self.trades.items()})
            l["net_fen"] = l["gross_fen"]-l["refund_fen"]+l["wholesale_fen"]+l["recovery_fen"]-sum(l[k] for k in retail.FEES)-self.assignment_fee
            result["operating_gain_fen"] = l["net_fen"]
            self.final_settlement=result
        return deepcopy(self.final_settlement)
