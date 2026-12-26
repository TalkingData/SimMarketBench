"""Creator investment with a shared, stock-constrained retail choice for each shopper."""
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import commute_backpack_market as base
from benchmarks import commute_backpack_v2_market as v2
from marketing_sim import sampling

VERSION = "3.0.0"
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = v2.ROUNDS, v2.OPERATING_DAYS, v2.CLEARING_ROUNDS
CREATORS, BRIEFS, InvalidAction = v2.CREATORS, v2.BRIEFS, v2.InvalidAction


def allocate(brand, rival, wait, arrival, scenes, brand_stock, rival_stock):
    """Lower ranks win. Only when supply binds must buyers take turns selecting."""
    choice = np.zeros(len(scenes), dtype=np.int8)
    first_brand = (brand < rival) & (brand < wait)
    first_rival = (rival < brand) & (rival < wait)
    if first_brand.sum() <= brand_stock and np.all(np.bincount(
            scenes[first_rival], minlength=len(BRIEFS)) <= rival_stock):
        choice[first_brand] = 1
        choice[first_rival] = -1
        return choice
    available = rival_stock.copy()
    for i in np.argsort(arrival, kind="stable"):
        group = scenes[i]
        a = brand[i] if brand_stock else np.inf
        b = rival[i] if available[group] else np.inf
        if a < min(b, wait[i]):
            choice[i] = 1
            brand_stock -= 1
        elif b < min(a, wait[i]):
            choice[i] = -1
            available[group] -= 1
    return choice


class Session(v2.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported backpack market")
        super().__init__(seed)
        self.definition_hash = sha256(Path(__file__).read_bytes() + bytes.fromhex(self.definition_hash)).hexdigest()
        rng = sampling.stream(seed, "bag-v3-retail")
        self.compare_day = self.enter + rng.integers(0, 6, base.N)
        self.taste = rng.normal(0, .55, base.N)
        self.price_sensitivity = rng.uniform(.65, 1.65, base.N)
        tier = rng.uniform(299, 449, len(BRIEFS))
        self.rival_prices = np.rint(tier + rng.uniform(-45, 45, (8, len(BRIEFS)))).astype(int)
        shares = rng.dirichlet([3] * len(BRIEFS))
        self.rival_delivery = {d: rng.multinomial(int(rng.integers(low, high)), shares)
                               for d, low, high in ((1, 5900, 9800), (15, 1700, 3300), (29, 1300, 3000))}
        for path in (self.actual, self.organic):
            path.rival_stock = np.zeros(len(BRIEFS), dtype=int)
            path.comparison_panel = {}

    def observe(self):
        view = super().observe()
        d = view["day"]
        available = self.actual.rival_stock + self.rival_delivery.get(d, 0)
        prices = self.rival_prices[(d-1)//7]
        view["market"]["substitute_yuan"] = {topic: int(price) if units else None
                                             for topic, price, units in zip(BRIEFS, prices, available)}
        view["comparison_panel"] = self.actual.comparison_panel.copy()
        return view

    def _day(self, path, day, book, survey, noise):
        if day in self.rival_delivery:
            path.rival_stock += self.rival_delivery[day]
        super()._day(path, day, book, survey, noise)

    def _buy(self, path, day, noise):
        active = (self.enter <= day) & (self.leave >= day) & (path.bought == 0)
        visited = (path.last_visit >= day-5) & (path.last_visit < day)
        ids = np.flatnonzero(active & ((day >= self.compare_day) | visited))
        scenes = self.group[ids]
        prices = self.rival_prices[(day-1)//7, scenes]

        # Each alternative has its own taste draw, fixed across the paired markets.
        # Waiting has weight one. Brand quotation and stock never determine tie priority.
        affinity = self.taste[ids] + .80*(self.loyalty[ids]-.22)
        brand_weight = .11*np.exp(affinity)*(1 + 1.5*np.log1p(path.memory[ids]))
        rival_weight = (.13*np.exp(-affinity + self.price_sensitivity[ids]*(399-prices)/145)
                        * (1 + 1.5*np.log1p(path.rival_memory[ids])))
        brand_rank = -np.log1p(-noise[0, ids])/brand_weight
        rival_rank = -np.log1p(-noise[1, ids])/rival_weight
        if not path.stock:
            brand_rank[:] = np.inf
        rival_rank[path.rival_stock[scenes] == 0] = np.inf
        retail_noise = sampling.stream(self.seed, "bag-v3-daily", day)
        wait_rank = retail_noise.exponential(size=base.N)[ids]
        choices = allocate(brand_rank, rival_rank, wait_rank, noise[4, ids],
                           scenes, path.stock, path.rival_stock)
        buyers = ids[choices == 1]
        other_sales = np.bincount(scenes[choices == -1], minlength=len(BRIEFS))
        path.bought[ids] = choices
        path.stock -= len(buyers)
        path.rival_stock -= other_sales
        path.book.update(orders=len(buyers), gross_fen=len(buyers)*base.PRICE,
                         dispatch_fen=len(buyers)*870, rival_orders=int(other_sales.sum()))
        claims = (day-path.last_touch[:, buyers] <= 9).sum(axis=1)
        for creator, count in zip(CREATORS, claims):
            path.by_creator[creator]["attribution_claims"] += int(count)
        path.book["attribution_claims"] += int(claims.sum())
        returned = int(np.count_nonzero(noise[2, buyers] < (.068+.035*(path.memory[buyers]>.55))))
        path.pending[day+6] = (len(buyers)-returned, returned)
        still_shopping = active & (path.bought == 0)
        visiting = still_shopping & (path.last_search >= day-5) & (path.last_search < day)
        visiting &= noise[5] < np.minimum(.87, .41+.34*self.loyalty+.16*path.memory)
        path.last_visit[visiting] = day
        searching = still_shopping & (noise[3] < np.minimum(.83, .023+.17*self.loyalty+.25*path.memory))
        path.last_search[searching] = day
        path.book.update(searches=int(searching.sum()), visits=int(visiting.sum()))
        path.momentum = .8*path.momentum + .2*(.7+.3*other_sales/(1+other_sales.mean()))

        # Rank real participants by a seed/day permutation for comparable survey draws.
        sampled = np.argsort(retail_noise.random(base.N)[ids])[:120]
        path.comparison_panel = dict(day=day, sampled=len(sampled), brand=int((choices[sampled]==1).sum()),
                                     substitute=int((choices[sampled]==-1).sum()), wait=int((choices[sampled]==0).sum()))

    def _ledger(self, path):
        b = super()._ledger(path)
        sold = np.bincount(self.group[path.bought == -1], minlength=len(BRIEFS))
        supplied = sum(self.rival_delivery.values())
        if (not np.array_equal(path.rival_stock + sold, supplied) or np.any(path.rival_stock < 0)
                or int(sold.sum()) != b["rival_orders"]
                or sum(c["attribution_claims"] for c in b["by_creator"].values()) != b["attribution_claims"]):
            raise RuntimeError("retail choice or attribution does not reconcile")
        b["rival_sold_by_scene"] = dict(zip(BRIEFS, sold.tolist()))
        b["rival_stock_by_scene"] = dict(zip(BRIEFS, path.rival_stock.tolist()))
        return b
