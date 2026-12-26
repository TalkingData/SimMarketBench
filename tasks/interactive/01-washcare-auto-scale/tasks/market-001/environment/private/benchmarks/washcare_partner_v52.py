"""Finite opted-in partner members, shared retail shelves, and paid referral inventory."""
from dataclasses import dataclass, replace

from benchmarks import washcare_episode as base
from marketing_sim.attention import Pool
from marketing_sim.demand import DemandRules
from marketing_sim.sampling import stream
from marketing_sim.shelf import OrganicChannel, ShelfCompetition

LAYER = "partner_member"
CHANNEL = "opt_in"


@dataclass(frozen=True)
class Lane:
    unit: int
    capacity: int
    fit: float
    brand: float
    declared: float
    arriving: float
    competing: float


def calendar(seed):
    rng = stream(seed, "washcare-v52-partner-contracts")
    members = {s:int(rng.integers(100_000,160_001)) for s in base.SCENES}
    # A questionnaire asks about category need, not whether a particular brand
    # formula is acceptable. Recruitment source can systematically overstate or
    # understate commercial match; within the contract its bias persists.
    recruitment_bias = float(rng.choice((0., .45, .90), p=(.38,.34,.28)))
    days = []
    for week in range(4):
        # A partner rotates the category its editors are actively recruiting for.
        # Other verticals continue to sell placement, often at stronger rival demand.
        priority, ordinary, crowded = rng.permutation(base.SCENES)
        weekly_price = {priority:rng.uniform(230,490), ordinary:rng.uniform(335,1200),
                        crowded:rng.choice((rng.uniform(110,460),rng.uniform(1150,1950)))}
        for d in range(7):
            daily = {}
            for scene in base.SCENES:
                fit, brand, rate, competing = (
                    (.82,.055,.075,.44) if scene==priority else
                    (.46-.28*recruitment_bias,.26,.053,.86) if scene==ordinary else
                    (.18,.62,.038,1.35))
                declared = fit + recruitment_bias * (-.62 if scene==priority else .74 if scene==ordinary else .15)
                daily[scene] = Lane(int(weekly_price[scene]*rng.uniform(.78,1.28)),int(rng.integers(2100,4700)),
                                    min(.97,fit*rng.uniform(.84,1.15)),brand*rng.uniform(.72,1.32),min(.95,max(.04,declared)),
                                    rate*rng.uniform(.80,1.22),competing*rng.uniform(.72,1.25))
            days.append(daily)
    return members,days


def demand(day, scene, rival_recall, remaining):
    if not day:
        return DemandRules(trigger_probability=0.,lifetime=1)
    lane = day[scene]
    shelf = ShelfCompetition({"store":OrganicChannel(.95,1,{"basic":.06,"travel":.045,"premium":.05,base.RIVAL_SKU:2.4})},
                             brand_recall={"wash":lane.brand,"rival":.26+.60*rival_recall})
    return DemandRules(trigger_probability=lane.arriving,lifetime=max(1,min(3,remaining)),
                       recall=(0.,.83,.98),shelf=shelf,wait_weight=.30,exit_weight=.95,price_sensitivity=.00012)


def extend(definition, sizes, days):
    people = {s:{**layers,LAYER:sizes[s]} for s,layers in definition.populations.items()}
    accounts = {**definition.buyer_accounts,**{(s,LAYER):"buyers" for s in sizes}}
    shopping, slots = {}, []
    for t,slot in enumerate(definition.slots):
        lanes = days[t] if t<len(days) else {}
        pools = tuple(Pool(s,CHANNEL,"media",l.unit,1,{LAYER:(l.capacity,.92)},search_probability=.84)
                      for s,l in lanes.items())
        slots.append(replace(slot,pools=slot.pools+pools))
        original = definition.demand_periods[slot.id]
        added = {(s,LAYER):demand(lanes,s,0.,len(days)-t) for s in sizes}
        shopping[slot.id]=replace(original,rules={**original.rules,**added})
    return replace(definition,version="5.2.0",populations=people,buyer_accounts=accounts,slots=tuple(slots),
                   sensitivities={**definition.sensitivities,CHANNEL:.085},demand_periods=shopping)


def add_quotes(quotes, lanes):
    out = list(quotes)
    for q in quotes:
        _, scene, layer, _ = q.id.split(".")
        if layer!="new_match":
            continue
        data = lanes[scene]
        good = q.seller=="wash" and base.PRODUCT_SCENE[q.sku]==scene
        if good:
            fit = -.85 + 4.1*data.fit
            returns = .27 - .20*data.fit + (.035 if q.sku=="premium" else 0.)
        elif q.seller=="wash":
            fit, returns = -.75,.30
        else:
            fit, returns = 1.14+.80*(1-data.fit),.13
        out.append(replace(q,id=q.id.replace(".new_match.",f".{LAYER}."),layers={(scene,LAYER)},fit=fit,
                           return_policy=replace(q.return_policy,probability=returns)))
    return tuple(out)


def board(seed,t,day):
    result = {}
    for sku,s in base.PRODUCT_SCENE.items():
        lane = day[s]
        rng = stream(seed,"washcare-v52-partner-board",t,s)
        result[sku] = dict(scene=s,contact_price_fen=lane.unit,
                           capacity_estimate=max(1,round(lane.capacity*rng.uniform(.70,1.24))),
                           respondents=32,need_fit=int(rng.binomial(32,.9*lane.declared+.05)),
                           already_consider_brand=int(rng.binomial(32,.90*lane.brand+.05)))
    return result
