"""Content contracts, release terms and competitive response in the rental appliance market."""
from collections.abc import Mapping

import numpy as np

from benchmarks import rental_cleaning_market as terms
from marketing_sim.adstock import Adstock
from marketing_sim.auction import clear_bid_pool
from marketing_sim.receivables import ReceivablesAccount
from marketing_sim.reservations import Interval, ReservationBook


class CrewLoad(Mapping):
    """Public shift counts from the production calendar."""

    def __init__(self, calendar):
        self.calendar = calendar

    def __iter__(self):
        return iter(self.calendar.occupied)

    def __len__(self):
        return len(self.calendar.occupied)

    def __getitem__(self, date):
        if date not in self.calendar.occupied:
            raise KeyError(date)
        return self.calendar.occupied[date].bit_count()


class OpeningReports(Mapping):
    """Reports are compiled at the preceding close and visible on the dated opening."""

    def __init__(self, pending, *, single=False):
        self.pending = pending
        self.single = single

    def __iter__(self):
        return (day + 1 for day in self.pending)

    def __len__(self):
        return len(self.pending)

    def __getitem__(self, opening):
        rows = self.pending[opening - 1]
        return rows[0] if self.single else rows


class CopyOffers(dict):
    """Keep discovery order. At purchase time, fund the strongest opportunities first."""

    def pop(self, day, default=()):
        return sorted(super().pop(day, default), key=lambda item: -item[2])


class Campaign:
    def __init__(self, path, rival_budget):
        self.path = path
        self.rival = ReceivablesAccount(rival_budget)
        self.copies = Adstock(path.copies, .75)
        self.rival_media = Adstock(path.rival_media, .73)
        self.recall = Adstock(path.memory, .78)
        self.mismatch = Adstock(path.mismatch, .74)
        self.fatigue = Adstock(path.fatigue, .82)
        path.copy_due = CopyOffers()

    def decay(self):
        for stock in (self.copies, self.rival_media, self.recall, self.mismatch, self.fatigue):
            stock.decay()

    def imitate(self, offer):
        scene, channel, intensity = offer
        if self.rival.spend(round(4000 + 6800 * intensity), "imitation"):
            self.copies.add(intensity, group=scene)
            self.rival_media.add(intensity, group=channel)
            self.path.rival_spend = self.rival.costs["imitation"]


class RentalContent:
    def __init__(self, session):
        self.s = session
        self.brand = ReceivablesAccount(terms.BUDGET)
        self.crew = ReservationBook(2, {})
        self.delivered = set()
        self.paths = {name: Campaign(getattr(session, name), session.rival_budget) for name in ("actual", "organic")}
        self.accounts = (self.brand, self.paths["actual"].rival, self.paths["organic"].rival)
        self.queues = {"production": self.crew.pending, "research": {}, "reports": {},
                       **{f"{name}.copy": campaign.path.copy_due for name, campaign in self.paths.items()}}
        session.planned = CrewLoad(self.crew)
        session.report_due = OpeningReports(self.queues["reports"])
        session.audit_due = OpeningReports(self.queues["research"], single=True)

    def _produce(self, day, request):
        s = self.s
        name, form = request["id"], request["evidence"]
        lead, slots, fee = terms.PRODUCTION[form]
        # Today's available capacity was checked at the opening; this job also
        # books the stated number of shifts on the following day's crew calendar.
        if not self.crew.reserve(name, name, day + lead - 1, Interval(day + 1, 0, slots), name,
                                 authorize=lambda: self.brand.spend(fee, "production")):
            raise RuntimeError("confirmed production contract exceeds its cash or crew allocation")
        s.assets[name] = dict(scene=terms.SCENES.index(request["scene"]), evidence=terms.EVIDENCE.index(form),
                              ready=day + lead, uses=0)
        s.actual.production = self.brand.costs["production"]

    def _research(self, day, scene):
        s, i = self.s, terms.SCENES.index(scene)
        if not self.brand.spend(terms.AUDIT_COST, "research"):
            raise RuntimeError("confirmed study exceeds the campaign budget")
        s.actual.research = self.brand.costs["research"]
        self.queues["research"][day + 2] = [s.condition("research/panel", lambda: self.panel(day, scene, i))]

    def panel(self, day, scene, i):
        s = self.s
        noise = s.proof_noise[day, i]
        return dict(scene=scene, field_day=day, sample=120,
                 near_term_intent=round(np.clip(28*s.demand[day, i]+5*noise, 3, 95)),
                 wants_verifiable_proof=round(np.clip(41*s.fit[day, i]-7*noise, 5, 108)))

    def delivery_terms(self, day, asset, channel, bid, won):
        s = self.s
        own = self.paths["actual"]
        i, e = asset["scene"], asset["evidence"]
        delivery = s.delivery[day, channel] * (1.0 + .99*won + won*s._distribution_bonus(bid))
        unique = delivery * terms.REACH[channel, i] / (
            1 + 1.08*asset["uses"] + .45*asset["uses"]**2 + .44*own.fatigue.values[i]
            + .45*own.copies.values[i] + .22*own.rival_media.values[channel])
        lift = unique * s._evidence_fit(day, i, e) * s.fit[day, i] * terms.BUYING_INTENT[channel]
        views = round(7600*unique*(1.32 if channel == 1 else .85 if channel == 2 else 1.))
        return dict(unique=unique, lift=lift, views=views,
                    comments=max(0, round(views*(.026 if channel == 1 else .012) + 12*s.feedback[day, i])),
                    search_visits=max(0, round(70*lift + 55*s.demand[day, i] + 16*s.feedback[day, i])))

    def _deliver(self, day, index, asset, channel, bid, won):
        own = self.paths["actual"]
        i, e = asset["scene"], asset["evidence"]
        row = self.s.condition(f"delivery/{index}", lambda: self.delivery_terms(day, asset, channel, bid, won))
        unique, views = row.pop("unique"), row["views"]
        matched = row.pop("lift") * terms.OVERLAP[i]
        own.recall.add(matched)
        own.mismatch.add(matched * terms.MISMATCH[i, e])
        own.fatigue.add(unique * terms.OVERLAP[i])
        asset["uses"] += 1
        if channel != 2:
            asset["editorial_day"] = day
        if views >= 6500:
            own.path.copy_due.setdefault(day + 3, []).append((i, channel, min(.90, views/18000)))
        return row

    def commit(self, day, validated):
        s = self.s
        create, posts, research = validated
        if create is not None:
            self._produce(day, create)
        if research is not None:
            self._research(day, research)
        reference = s.condition("auction/floors", lambda: s._clearing_price().tolist())
        receipts, delivered, lost = [], [], []
        for index, post in enumerate(posts):
            name, place, bid = post["id"], post["channel"], post["bid_yuan"]
            if name not in self.delivered:
                raise RuntimeError("publication precedes asset delivery")
            asset, channel = s.assets[name], terms.CHANNELS.index(place)
            fee = terms.PLACEMENT[channel]
            (units, charge), = clear_bid_pool(1, int(reference[channel]), [(bid, self.brand.available - fee)])
            paid = fee + charge
            if not self.brand.spend(paid, "media"):
                raise RuntimeError("confirmed publication exceeds the campaign budget")
            receipt = dict(id=name, channel=place, won=bool(units), paid_yuan=paid)
            receipts.append(receipt)
            row = dict(**receipt, post_day=day, scene=terms.SCENES[asset["scene"]])
            if channel == 2 and not units:
                lost.append(dict(**row, views=0, comments=0, search_visits=0))
            else:
                delivered.append(dict(**row, **self._deliver(day, index, asset, channel, bid, bool(units))))
        if receipts:
            s.actual.media = self.brand.costs["media"]
            # The platform sends delivery reports first, followed by undelivered search applications.
            self.queues["reports"][day + 1] = delivered + lost
        return receipts

    def decay(self, path):
        if path is self.s.actual:
            self.paths["actual"].decay()
        elif path is self.s.organic:
            self.paths["organic"].decay()
        else:
            raise ValueError("unknown campaign path")

    def open_reports(self):
        self.s.latest_posts = []

    def resolve(self, queue, item, day):
        s = self.s
        if queue == "production":
            if item in self.delivered or s.assets[item]["ready"] != day + 1:
                raise RuntimeError("unexpected production delivery")
            self.delivered.add(item)
        elif queue == "research":
            s.last_audit = item
        elif queue == "reports":
            scene = item["scene"]
            audience_orders = sum(r["scene_orders"][scene] for r in s.retail[-2:])
            hit_rate = min(.92, item["search_visits"] / (180 if item["channel"] == "search" else 420))
            s.latest_posts.append(dict(**item, attributed_orders=round(audience_orders*hit_rate)))
        else:
            name, stage = queue.split(".")
            if stage != "copy":
                raise RuntimeError("unexpected content obligation")
            self.paths[name].imitate(item)

    def reconcile(self):
        s = self.s
        if (any(self.queues.values()) or self.delivered != set(s.assets) or self.delivered != self.crew.claims
                or self.brand.available != s.actual.funds
                or s.actual.production != self.brand.costs["production"] or s.actual.media != self.brand.costs["media"]
                or s.actual.research != self.brand.costs["research"]
                or any(c.rival.available + c.path.rival_spend != s.rival_budget for c in self.paths.values())):
            raise RuntimeError("content rights, cash or dated deliveries did not settle")
