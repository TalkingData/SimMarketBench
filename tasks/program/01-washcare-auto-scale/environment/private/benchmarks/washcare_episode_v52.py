"""Washcare 5.2: purchase limited permission-based referral inventory in the same retail market."""
from collections import Counter,defaultdict
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from benchmarks import washcare_episode_v4 as v4
from benchmarks import washcare_episode_v51 as v51
from benchmarks import washcare_partner_v52 as partner
from marketing_sim.attention import Request

VERSION = "5.2.0"
ROUNDS,CLEARING_ROUNDS = v4.ROUNDS,v4.CLEARING_ROUNDS
TOTAL_BUDGET_FEN,DAILY_CAP_FEN = v4.TOTAL_BUDGET_FEN,v4.DAILY_CAP_FEN
InvalidAction = v4.InvalidAction
organic_action = v51.organic_action


class PartnerRival(v4.rival_module.Rival):
    def record(self, day, deliveries, own_sales_by_scene, own_matured_by_scene):
        # The legacy rival tracks source memory in two broad classes. Partner leads
        # are qualified active demand, and count as intent for that internal model.
        classified = [dict(row,channel="intent") if row["channel"]==partner.CHANNEL else row for row in deliveries]
        return super().record(day,classified,own_sales_by_scene,own_matured_by_scene)


class ConsumerMarket(v51.ConsumerMarket):
    def __init__(self,seed):
        super().__init__(seed)
        sizes,self.partner_days = partner.calendar(seed)
        definition = partner.extend(v4.market_v4.definition(self.days,seed),sizes,self.partner_days)
        self.world = v4.build_world(definition,seed=seed)
        self.days = [replace(d,prices={**d.prices,partner.CHANNEL:{s:l.unit for s,l in lanes.items()}})
                     for d,lanes in zip(self.days,self.partner_days)]
        self.rival = PartnerRival(seed,definition.populations)
        self.partner_order_ids = set()
        self.partner_spend = Counter()
        h = sha256(bytes.fromhex(self.definition_hash)+self.world.checkpoint().definition_hash.encode())
        for f in (__file__,partner.__file__):
            h.update(sha256(Path(f).read_bytes()).digest())
        self.definition_hash=h.hexdigest()

    def observe(self):
        obs=super().observe()
        obs["partner_board"]=partner.board(self.seed,self.t,self.partner_days[self.t])
        return obs

    def _action(self,action):
        # Validate the whole submitted object through V4, including joint caps and
        # duplicate slot IDs. Only the new channel token differs from the old schema.
        marked=set()
        if isinstance(action,dict) and isinstance(action.get("campaigns"),list):
            plans=[]
            for p in action["campaigns"]:
                if isinstance(p,dict) and p.get("channel")==partner.CHANNEL:
                    if isinstance(p.get("id"),str):
                        marked.add(p["id"])
                    p=dict(p,channel="intent")
                plans.append(p)
            action=dict(action,campaigns=plans)
        result=super()._action(action)
        for p in result["campaigns"]:
            if p["id"] in marked:
                p["channel"]=partner.CHANNEL
        return result

    def _media_requests(self,plans,thresholds):
        base=super()._media_requests([p for p in plans if p["channel"]!=partner.CHANNEL],thresholds)
        grouped=defaultdict(list)
        for p in plans:
            if p["channel"]==partner.CHANNEL:
                grouped[p["sku"],p["asset_id"],p["objective"]].append(p)
        for (sku,aid,goal), group in sorted(grouped.items()):
            s=v4.v1.PRODUCT_SCENE[sku]
            lane=self.partner_days[self.t][s]
            margin=v4.PRODUCTS[sku][0]-v4.PRODUCTS[sku][1]-v4.PRODUCTS[sku][2]
            panel=partner.board(self.seed,self.t,self.partner_days[self.t])[sku]
            fit=(2+panel["need_fit"])/(4+panel["respondents"])
            # Aggregated reservation, with plan-level target and whole paid contacts.
            caps = {}
            for p in group:
                target = p["target_net_roas_bps"]
                share = v4._target_share(fit * margin / lane.unit, target)
                caps[p["id"]] = int((p["budget_fen"] // lane.unit) * share)
            qty=sum(caps.values())
            if not qty:
                continue
            band=min(3,int(self.fatigue[sku,aid,s]/v4.FATIGUE_CONTACTS))
            wire=v4.v1._wire(sku,f"{aid}~{goal}~opt_in",s,band)
            thresholds["wash",wire]=max(.01,.48+.17*band-self.asset_quality[aid,s])
            self._reservations[s,partner.CHANNEL,wire]=((sku,partner.CHANNEL,aid,goal),Counter(caps))
            base.append(Request("wash","wash",wire,s,partner.CHANNEL,self.world.next_slot,qty,qty*lane.unit))
        return base

    def _advance(self,requests,quotes,action,*,thresholds=None,shopping=None):
        t=self.t
        if t<ROUNDS:
            lanes=self.partner_days[t]
            rules={}
            for (scene,layer),rule in shopping.rules.items():
                if layer=="existing":
                    rules[scene,layer]=rule
                else:
                    brand,rival,comparing=self.entry_mix[t//7,scene]
                    recalls=dict(rule.shelf.brand_recall)
                    recalls["wash"]=float(brand)
                    recalls["rival"]+=(1-recalls["rival"])*float(rival)
                    rules[scene,layer]=replace(rule,recall=tuple(x*float(comparing/(1-brand)) for x in rule.recall),
                                               shelf=replace(rule.shelf,brand_recall=recalls))
            rivals=self.rival.recall()
            for s in lanes:
                rules[s,partner.LAYER]=partner.demand(lanes,s,rivals.get((s,partner.LAYER),0),ROUNDS-t)
            shopping=replace(shopping,rules=rules)
            quotes=partner.add_quotes(quotes,lanes)
            wallet=self.world.market.report("rival")
            remaining=max(0,min(wallet["budget_remaining"],wallet["balance"])-sum(r.budget for r in requests if r.actor=="rival"))
            for s,lane in sorted(lanes.items(),key=lambda p:-p[1].competing):
                qty=min(remaining//lane.unit,round(lane.capacity*lane.competing*(1.12 if self.rival.kind=="defend" else .86)))
                if qty:
                    requests.append(Request("rival","rival","value",s,partner.CHANNEL,self.world.next_slot,qty,qty*lane.unit))
                    remaining-=qty*lane.unit
        v4.Session._advance(self,requests,quotes,action,thresholds=thresholds,shopping=shopping)
        for b in self.world.market._demand_history[-1]["intent_batches"]:
            if b["layer"][1]==partner.LAYER and b["order_id"] in self.orders:
                self.partner_order_ids.add(b["order_id"])
        delivery={sku:dict(impressions=0,spend_fen=0) for sku in v4.PRODUCTS}
        for r in self.rows[-1]["campaign_delivery"]:
            if r["channel"]==partner.CHANNEL:
                delivery[r["sku"]]["impressions"]+=r["impressions"]
                delivery[r["sku"]]["spend_fen"]+=r["spend_fen"]
                self.partner_spend[r["sku"]]+=r["spend_fen"]
        self.rows[-1]["partner_delivery"]=delivery
        old=t-v4.v1.REFUND_AGE
        matured=None
        if 0<=old<ROUNDS:
            cohort=[(oid,self.orders[oid]) for oid in self.partner_order_ids if self.orders[oid].day==old]
            counts={}
            for sku in v4.PRODUCTS:
                book=v4.v1._account([(oid,o) for oid,o in cohort if o.sku==sku],self.refunds)
                counts[sku]={k:book[k] for k in ("signed_orders","kept_orders","refund_orders")}
            matured=dict(order_day=old+1,by_sku=counts)
        self.rows[-1]["partner_matured"]=matured

    def finish(self):
        result=super().finish()
        rows=[(oid,self.orders[oid]) for oid in self.partner_order_ids]
        account=v4.v1._account(rows,self.refunds)
        result["partner"]=dict(media_spend_fen=sum(self.partner_spend.values()),
                               spend_by_sku_fen={k:self.partner_spend[k] for k in v4.PRODUCTS},
                               new_customer_contribution_fen=account["contribution_fen"],
                               **{k:account[k] for k in ("signed_orders","kept_orders","refund_orders")})
        return result


class Session(ConsumerMarket):
    def __init__(self,seed,version=VERSION):
        if version!=VERSION:
            raise ValueError("unsupported washcare version")
        super().__init__(seed)
        self.paired_result=None

    def finish(self):
        if self.paired_result is None:
            actual=super().finish()
            reference=ConsumerMarket(self.seed)
            if reference.definition_hash!=self.definition_hash:
                raise RuntimeError("organic world mismatch")
            for _ in range(ROUNDS):
                reference.step(organic_action())
            organic=reference.finish()
            if organic["reconciliation"]["marketing_spend_fen"]:
                raise RuntimeError("organic world bought marketing")
            self.paired_result=dict(operating_rounds=ROUNDS,clearing_rounds=CLEARING_ROUNDS,closing_day=32,
                                    operating_gain_fen=actual["operating_gain_fen"]-organic["operating_gain_fen"],
                                    actual=actual,organic=organic)
        return deepcopy(self.paired_result)
