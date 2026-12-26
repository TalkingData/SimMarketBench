"""Connect one goods-clearing period to physical supply and the joint consumer population."""
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import partial
from math import log

from . import channel_demand, repeat_purchase as replenishment_demand
from .outlets import outlet_status
from .supply import settle_trade_supply
from .trade import Quote, clear_trade


@dataclass(frozen=True)
class TradePeriod:
    quotes: tuple = ()
    planned: dict = field(default_factory=dict)  # (fulfillment resource, promise period) -> units
    cancelled: dict = field(default_factory=dict)  # old order ID -> units cancelled before dispatch

    def __post_init__(self):
        quotes = tuple(self.quotes)
        if any(not isinstance(quote, Quote) for quote in quotes):
            raise ValueError("the published goods menu must contain Quote instances")
        object.__setattr__(self, "quotes", quotes)


def check_quote_resources(quotes, resources):
    for q in quotes:
        if q.stock not in resources or q.resource != resources[q.stock]:
            raise ValueError("quote must name the physical stock's fulfillment resource")


def clear_slot(state, period, config, supply, capacity, cash, seed, *,
               quotes=(), intents=(), other_holds=None, transfers=(), rights=None,
               settlement_terms=None, retry_orders=None, outlet_limits=None):
    check_quote_resources(quotes, supply.resources)
    return clear_trade(state, period=period, quotes=quotes, intents=intents,
                       on_hand=supply.on_hand, transit=supply.transit, capacity=capacity,
                       planned=config.planned, cash=cash, cancelled=config.cancelled,
                       other_holds=other_holds, transfers=transfers, seed=seed, rights=rights,
                       settlement_terms=settlement_terms, on_hand_dispatches=supply.on_hand_dispatches,
                       retry_orders=retry_orders, outlet_limits=outlet_limits)


def _visible_stock(quotes, supply, period, opening):
    # Disclosure concerns goods confirmed by the promised date, including free inbound units.
    free_lots = Counter()
    for due, stock, units in supply.transit:
        free_lots[stock, due] += units
    for (stock, due), units in opening["stock_holds"].items():
        if due > period:
            free_lots[stock, due] -= units
    return tuple(q for q in quotes if opening["free_on_hand"][q.stock] or any(
        stock == q.stock and due <= q.due and units > 0 for (stock, due), units in free_lots.items()))


def _outlet_listings(quotes, networks, statuses, accounts, disclose_stockouts):
    """Only shopping sees regional availability and the network's convenience adjustment."""
    menu = []
    for quote in quotes:
        network = networks.get(quote.stock)
        if network is None:
            menu.append(quote)
            continue
        status = statuses[network.id]
        breadth = status["stocked"] if disclose_stockouts else min(status["listed"], status["stocking_target"])
        if not breadth:
            continue
        layers = frozenset(layer for layer in accounts if layer[0] == network.province
                           and (quote.layers is None or layer in quote.layers))
        if layers:
            # A second purchase entrance over the same footprint gets the same reach adjustment.
            menu.append(replace(quote, layers=layers,
                                convenience=quote.convenience + log(breadth / network.max_outlets)))
    return menu


def trade_slot(state, *, joint, period, config, supply, supply_plan, quotes, rules,
               accounts, tracked_brand, seed, cash, other_holds, transfers, rights,
               settlement_terms=None, repeat_purchase=None, outlet_networks=None, outlet_states=None):
    capacity = supply_plan.delivery_limits
    shopping = quotes
    opening_returns = ()
    outlet_limits, statuses = {}, {}
    if outlet_networks or supply_plan.disclose_stockouts or (repeat_purchase is not None and state.return_lots):
        _, _, opening = clear_slot(state, period, config, supply, capacity, cash, seed,
                                   quotes=quotes, rights=rights)
        if supply_plan.disclose_stockouts:
            shopping = _visible_stock(quotes, supply, period, opening)
        opening_returns = opening["returns"]["requested"]
        if outlet_networks:
            for stock, network in outlet_networks.items():
                status = outlet_status(network, outlet_states[network.id], opening["free_on_hand"][stock])
                statuses[network.id] = status
                outlet_limits[stock] = status["new_order_limit"]
            shopping = _outlet_listings(shopping, outlet_networks, statuses, accounts, supply_plan.disclose_stockouts)
    shopping_args = dict(seed=seed, period=period, tracked_brand=tracked_brand, quotes=shopping,
                         rules=rules, accounts=accounts)
    if repeat_purchase is None:
        choices = channel_demand.prepare_channel_demand(joint, **shopping_args)
    else:
        joint, choices = replenishment_demand.prepare(
            joint, config=repeat_purchase, requested_returns=opening_returns, **shopping_args)
    state, cash, trade = clear_slot(state, period, config, supply, capacity, cash, seed,
                                    quotes=quotes, intents=choices.intents,
                                    other_holds=other_holds, transfers=transfers, rights=rights,
                                    settlement_terms=settlement_terms, outlet_limits=outlet_limits,
                                    retry_orders=(partial(channel_demand.retry_channel_orders, choices)
                                                  if choices.alternatives else None))
    if repeat_purchase is None:
        joint, demand = channel_demand.settle_channel_demand(joint, choices, trade["orders"])
    else:
        joint, demand = replenishment_demand.settle(joint, choices, trade, repeat_purchase)
    physical, supply_report = settle_trade_supply(
        supply, delivered=trade["delivered_by_stock"], restocked=trade["returns"]["restocked_by_stock"])
    for stock, ending in physical.on_hand.items():
        if trade["free_on_hand"][stock] + trade["stock_holds"].get((stock, -1), 0) != ending:
            raise ValueError("goods ledger and physical inventory do not reconcile")
    if outlet_networks:
        trade["outlets"] = {
            n.id: dict(opening=statuses[n.id],
                       closing=outlet_status(n, outlet_states[n.id], trade["free_on_hand"][stock]))
            for stock, n in outlet_networks.items()}
    return state, cash, joint, demand, physical, supply_report, trade
