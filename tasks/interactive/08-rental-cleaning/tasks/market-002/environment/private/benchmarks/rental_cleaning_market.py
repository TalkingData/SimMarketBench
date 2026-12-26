"""08: match verifiable content to renters' purchase barriers under imitation."""
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

import numpy as np

from marketing_sim.sampling import stream


VERSION = "1.0.0"
ROUNDS = OPERATING_DAYS = 28
CLEARING_ROUNDS = 14
SALES_DAYS = 35
SCENES = ("storage", "quiet", "pet", "upkeep")
EVIDENCE = ("demo", "bench", "diary")
CHANNELS = ("notes", "video", "search")
# Scene rows and evidence columns. Fit and overpromising are separate effects.
FIT = np.array([[1.26, .65, 1.03], [.66, 1.36, .92], [1.18, 1.02, 1.05], [.73, .91, 1.35]])
MISMATCH = np.array([[.03, .04, .02], [.23, .02, .04], [.12, .06, .05], [.22, .12, .03]])
OVERLAP = np.array([[1, .32, .21, .37], [.29, 1, .18, .25], [.19, .16, 1, .31], [.42, .24, .29, 1]])
REACH = np.array([[1.0, .87, .81, 1.08], [.9, 1.04, 1.29, .77], [.74, 1.06, .92, .97]])
BUYING_INTENT = (.92, .65, 1.22)
PLACEMENT = (4100, 5200, 1600)
PRODUCTION = dict(demo=(2, 1, 4200), bench=(4, 2, 7900), diary=(5, 2, 7500))
STOCK = 2800
INBOUND = 1350
BUDGET = 220_000
UNIT_PRICE = 699
UNIT_COST = 365
FORWARD = 21
REVERSAL = 44  # Reverse freight, cleaning and loss of recoverable value.
AUDIT_COST = 2200
MAX_POOL = 1024


class InvalidAction(ValueError):
    pass


@dataclass
class PathState:
    stock: int = STOCK
    orders: int = 0
    returns: int = 0
    media: int = 0
    production: int = 0
    research: int = 0
    memory: np.ndarray = field(default_factory=lambda: np.zeros(4))
    mismatch: np.ndarray = field(default_factory=lambda: np.zeros(4))
    fatigue: np.ndarray = field(default_factory=lambda: np.zeros(4))
    copies: np.ndarray = field(default_factory=lambda: np.zeros(4))
    rival_media: np.ndarray = field(default_factory=lambda: np.zeros(3))
    rival_spend: int = 0
    substitute_orders: int = 0
    lost_stock: int = 0
    due: dict = field(default_factory=dict)
    copy_due: dict = field(default_factory=dict)

    @property
    def funds(self):
        return BUDGET - self.media - self.production - self.research

    def ledger(self):
        kept = self.orders - self.returns
        return dict(orders=self.orders, returns=self.returns, kept=kept, stock=self.stock,
                    gross_yuan=UNIT_PRICE*self.orders, refund_yuan=UNIT_PRICE*self.returns,
                    goods_yuan=UNIT_COST*kept, forward_yuan=FORWARD*self.orders,
                    reverse_yuan=REVERSAL*self.returns, media_yuan=self.media,
                    production_yuan=self.production, research_yuan=self.research,
                    substitute_orders=self.substitute_orders, rival_media_yuan=self.rival_spend,
                    stockout_orders=self.lost_stock,
                    contribution_yuan=(UNIT_PRICE-UNIT_COST)*kept - FORWARD*self.orders
                    - REVERSAL*self.returns - self.media - self.production - self.research)


class Session:
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported rental cleaning market")
        self.seed = seed
        self.definition_hash = sha256(Path(__file__).read_bytes() + str(seed).encode()).hexdigest()
        self.day = 1
        self.actual, self.organic = PathState(), PathState()
        self.assets = {}
        self.report_due = {}
        self.audit_due = {}
        self.last_audit = None
        self.latest_posts = []
        self.retail = []
        self.planned = {}
        self.finished = None
        rnd = stream(seed, "rental-cleaning", "market")
        n = SALES_DAYS + 1
        weeks = (np.arange(n).clip(1)-1)//7
        base = rnd.uniform(.50, 1.40, (1, 4))
        shift = rnd.uniform(.52, 1.53, (5, 4))
        shift[:, (seed % 4)] *= 1.07
        self.demand = np.clip(base * shift[weeks] * rnd.uniform(.90, 1.12, (n, 4)), .26, 2.15)
        self.fit = rnd.uniform(.42, 1.62, (5, 4))[weeks] * rnd.uniform(.63, 1.45, (1, 4))
        self.delivery = rnd.uniform(.57, 1.44, (5, 3))[weeks] * rnd.uniform(.82, 1.18, (n, 3))
        self.auction = rnd.integers(800, 4400, (5, 3))[weeks] + rnd.integers(0, 950, (n, 3))
        self.price = rnd.integers(485, 804, (5, 4))[weeks].copy()
        self.price[15:19] -= rnd.integers(25, 85)
        self.price[24:28] -= rnd.integers(20, 65)
        self.cohorts = np.minimum(MAX_POOL, (470*self.demand).astype(int))
        self.feedback = rnd.normal(0, 1, (n, 4))
        self.auction_noise = rnd.normal(0, 460, (n, 3))
        self.proof_noise = rnd.normal(0, 1, (n, 4))
        self.rival_budget = int(rnd.integers(85000, 156000))
        self.buyers = stream(seed, "rental-cleaning", "buyers").random((n, 4, 3, MAX_POOL))

    def _clearing_price(self):
        return self.auction[self.day] + np.rint(1080*self.actual.rival_media).astype(int)

    def observe(self):
        d = self.day
        price = self._clearing_price()
        return dict(round=d, rounds=ROUNDS, day=d, remaining_yuan=self.actual.funds, stock_units=self.actual.stock,
                    competitor={scene: dict(substitute_price_yuan=int(self.price[d, i]),
                                             repeated_claims=round(100*self.actual.copies[i]))
                                for i, scene in enumerate(SCENES)},
                    market={scene: dict(conversation_index=round(max(0, 72*self.demand[d, i]
                                                                    + 24*self.feedback[d, i]
                                                                    + 25*self.actual.copies[i])),
                                        shopping_search_index=round(max(0, 63*self.demand[d, i]
                                                                        + 16*self.feedback[max(1, d-1), i])))
                            for i, scene in enumerate(SCENES)},
                    media={name: dict(reference_yuan=round(max(400, price[i]+self.auction_noise[d, i])),
                                      delivery_index=round(100*self.delivery[d, i]))
                           for i, name in enumerate(CHANNELS)},
                    assets={name: dict(scene=SCENES[a["scene"]], evidence=EVIDENCE[a["evidence"]],
                                       ready_day=a["ready"], uses=a["uses"],
                                       search_ready=self._search_ready(a))
                            for name, a in sorted(self.assets.items())},
                    production_load=self.planned.get(d, 0), retail=self.retail[-4:],
                    post_reports=self.latest_posts, research=self.last_audit,
                    research_pending=bool(self.audit_due))

    def _search_ready(self, asset):
        editorial = asset.get("editorial_day")
        return editorial is not None and 1 <= self.day-editorial <= 10

    open_terms = False

    def _distribution_bonus(self, bid):
        return .26 * (bid == 6500)

    def _evidence_fit(self, day, scene, evidence):
        return FIT[scene, evidence]

    def _validate(self, action):
        if type(action) is not dict or action.keys() - {"produce", "publish", "research"}:
            raise InvalidAction("allowed fields: produce, publish, research")
        create = action.get("produce")
        posts = action.get("publish", [])
        research = action.get("research")
        cost = 0
        if "produce" in action:
            if type(create) is not dict or create.keys() != {"id", "scene", "evidence"}:
                raise InvalidAction("produce requires id, scene, evidence")
            name = create["id"]
            if (type(name) is not str or not 1 <= len(name) <= 24 or not name.isascii()
                    or not name.replace("_", "").isalnum() or name in self.assets):
                raise InvalidAction("invalid or duplicate asset id")
            if create["scene"] not in SCENES or create["evidence"] not in EVIDENCE:
                raise InvalidAction("unknown scene or evidence")
            lead, slots, fee = PRODUCTION[create["evidence"]]
            if self.day + lead > ROUNDS or self.planned.get(self.day, 0)+slots > 2:
                raise InvalidAction("insufficient crew today or asset would miss launch window")
            cost += fee
        if type(posts) is not list or (not self.open_terms and len(posts) > 2):
            raise InvalidAction("publish may contain at most two entries")
        used = set()
        for post in posts:
            if type(post) is not dict or post.keys() != {"id", "channel", "bid_yuan"}:
                raise InvalidAction("publish entries require id, channel, bid_yuan")
            name, channel, bid = post["id"], post["channel"], post["bid_yuan"]
            if (type(name) is not str or name not in self.assets or name in used or
                    self.assets[name]["ready"] > self.day):
                raise InvalidAction(f"publish[{len(used)}].id 必须指向已就绪的素材，同一素材当天只能发布一次")
            if channel not in CHANNELS or type(bid) is not int or bid < 0 or (not self.open_terms and bid not in (0, 2500, 4500, 6500)):
                raise InvalidAction("unknown channel or bid tier")
            if channel == "search" and (bid == 0 or not self._search_ready(self.assets[name])):
                raise InvalidAction("search requires a bid and a notes or video release in the past ten days")
            cost += PLACEMENT[CHANNELS.index(channel)] + bid
            used.add(name)
        if "research" in action:
            if research not in SCENES or self.audit_due or self.day > ROUNDS-3:
                raise InvalidAction("research requires one scene, no pending study and three days to report")
            cost += AUDIT_COST
        if cost > self.actual.funds:
            raise InvalidAction("maximum payment exceeds remaining budget")
        return create, posts, research

    def step(self, action):
        if self.day > ROUNDS:
            raise InvalidAction("operating period ended")
        create, posts, research = self._validate(action)
        d = self.day
        p = self.actual
        if create is not None:
            lead, slots, fee = PRODUCTION[create["evidence"]]
            p.production += fee
            self.planned[d+1] = slots
            self.assets[create["id"]] = dict(scene=SCENES.index(create["scene"]),
                                             evidence=EVIDENCE.index(create["evidence"]),
                                             ready=d+lead, uses=0)
        if research is not None:
            p.research += AUDIT_COST
            i = SCENES.index(research)
            noise = self.proof_noise[d, i]
            self.audit_due[d+3] = dict(scene=research, field_day=d, sample=120,
                near_term_intent=round(np.clip(28*self.demand[d, i]+5*noise, 3, 95)),
                wants_verifiable_proof=round(np.clip(41*self.fit[d, i]-7*noise, 5, 108)))
        reference = self._clearing_price()
        posts_today = []
        for post in posts:
            a = self.assets[post["id"]]
            i, e, c = a["scene"], a["evidence"], CHANNELS.index(post["channel"])
            won = post["bid_yuan"] >= int(reference[c])
            charged = int(reference[c]) if won else 0
            paid = PLACEMENT[c] + charged
            p.media += paid
            if c == 2 and not won:
                posts_today.append(dict(id=post["id"], channel=post["channel"], won=False, paid_yuan=paid))
                continue
            delivery = self.delivery[d, c] * (1.0 + .99*won + won*self._distribution_bonus(post["bid_yuan"]))
            # Reusing the same proof and repeating similar angles both exhaust fresh exposure.
            unique = delivery * REACH[c, i] / (1+1.08*a["uses"]+.45*a["uses"]**2+.44*p.fatigue[i]+.45*p.copies[i]
                                              +.22*p.rival_media[c])
            lift = unique * self._evidence_fit(d, i, e) * self.fit[d, i] * BUYING_INTENT[c]
            matched = lift*OVERLAP[i]
            p.memory += matched
            p.mismatch += matched * MISMATCH[i, e]
            p.fatigue += unique*OVERLAP[i]
            a["uses"] += 1
            if c != 2:
                a["editorial_day"] = d
            views = round(7600*unique*(1.32 if c == 1 else .85 if c == 2 else 1.))
            if views >= 6500:
                p.copy_due.setdefault(d+3, []).append((i, c, min(.90, views/18000)))
            row = dict(id=post["id"], channel=post["channel"], won=bool(won), paid_yuan=paid)
            posts_today.append(row)
            self.report_due.setdefault(d+2, []).append(dict(**row, post_day=d, scene=SCENES[i], views=views,
                comments=max(0, round(views*(.026 if c == 1 else .012)+12*self.feedback[d, i])),
                search_visits=max(0, round(70*lift+55*self.demand[d, i]+16*self.feedback[d, i]))))
        self._advance()
        return dict(day=d, posts=posts_today, remaining_yuan=p.funds)

    def _trade(self, p, d):
        p.returns += p.due.pop(d, 0)
        if d == 15:
            p.stock += INBOUND
        p.copies *= .75
        p.rival_media *= .73
        p.memory *= .78
        p.mismatch *= .74
        p.fatigue *= .82
        # Competitor reacts to visible successful formats after three days. Cumulative bids
        # consume its finite budget, including attempts generated by other scenes.
        for i, c, intensity in sorted(p.copy_due.pop(d, []), key=lambda x: -x[2]):
            fee = round(4000+6800*intensity)
            if p.rival_spend+fee <= self.rival_budget:
                p.copies[i] += intensity
                p.rival_media[c] += intensity
                p.rival_spend += fee
        if d > SALES_DAYS:
            return
        rival_value = np.clip(1+(699-self.price[d])/180, .48, 2.7) + .48*p.copies
        own_value = .51 + .034*np.log1p(3.9*p.memory) + .014*np.minimum(p.memory, 2.7)
        denominator = 11 + own_value + rival_value
        own_prob = own_value/denominator
        rival_prob = rival_value/denominator
        candidates = []
        for i in range(len(SCENES)):
            n = self.cohorts[d, i]
            choice, allocate, returns = self.buyers[d, i, :, :n]
            interested = choice < own_prob[i]
            p.substitute_orders += int(((choice >= own_prob[i]) &
                                        (choice < own_prob[i]+rival_prob[i])).sum())
            return_risk = .09 + min(.38, .24*p.mismatch[i]) + .035*(i == 1)
            candidates.extend((priority, i, refund) for priority, refund in
                              zip(allocate[interested], returns[interested] < return_risk))
        candidates.sort()
        sold = min(len(candidates), p.stock)
        p.stock -= sold
        p.orders += sold
        p.lost_stock += len(candidates)-sold
        p.due[d+7] = sum(bool(flag) for _, _, flag in candidates[:sold])
        scene_orders = [0]*len(SCENES)
        for _, i, _ in candidates[:sold]:
            scene_orders[i] += 1
        return scene_orders

    def _advance(self):
        d = self.day
        before = self.actual.orders, self.actual.returns
        scene_orders = self._trade(self.actual, d)
        self._trade(self.organic, d)
        self.retail.append(dict(day=d, orders=self.actual.orders-before[0], refunds=self.actual.returns-before[1],
                                scene_orders=dict(zip(SCENES, scene_orders or [0]*len(SCENES)))))
        self.day += 1
        self.latest_posts = self.report_due.pop(self.day, [])
        for row in self.latest_posts:
            audience_orders = sum(r["scene_orders"][row["scene"]] for r in self.retail[-2:])
            hit_rate = min(.92, row["search_visits"]/(180 if row["channel"] == "search" else 420))
            row["attributed_orders"] = round(audience_orders*hit_rate)
        if self.day in self.audit_due:
            self.last_audit = self.audit_due.pop(self.day)

    def finish(self):
        if self.day <= ROUNDS:
            raise RuntimeError("operating rounds incomplete")
        if self.finished is None:
            while self.day <= ROUNDS+CLEARING_ROUNDS:
                self._advance()
            actual, organic = self.actual.ledger(), self.organic.ledger()
            self.finished = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                                 operating_gain_fen=100*(actual["contribution_yuan"]-organic["contribution_yuan"]),
                                 actual=actual, organic=organic, closing_day=42)
        return self.finished
