"""Signed, listed and stocked outlet counts for regional distribution networks."""
from dataclasses import KW_ONLY, dataclass

from .supply import _name, _quantity


@dataclass(frozen=True)
class OutletNetwork:
    id: str
    province: str
    actor: str  # controls this network's listings and local placement
    stock: str  # dedicated local inventory shared by the network's retail channels
    max_outlets: int
    _: KW_ONLY
    initial_signed: int = 0
    initial_listed: int = 0
    sign_lag: int = 1
    listing_lag: int = 1
    weekly_units_per_outlet: int = 1
    listing_fee: int = 0  # charged per listing application when accepted
    fee_recipient: str | None = None

    def __post_init__(self):
        for value in (self.id, self.province, self.actor, self.stock):
            _name(value, "outlet network identifier")
        for value in (self.max_outlets, self.initial_signed, self.initial_listed,
                      self.sign_lag, self.listing_lag):
            _quantity(value, "outlet count or period lag")
        _quantity(self.weekly_units_per_outlet, "weekly units per outlet", minimum=1)
        _quantity(self.listing_fee, "outlet listing fee")
        if self.listing_fee or self.fee_recipient is not None:
            _name(self.fee_recipient, "listing fee recipient")
            if self.fee_recipient == self.actor:
                raise ValueError("listing fees require a separate recipient")
        if not self.initial_listed <= self.initial_signed <= self.max_outlets:
            raise ValueError("initial listed and signed outlets must fit their network")


@dataclass(frozen=True)
class OutletAction:
    network: str
    sign: int = 0
    list_outlets: int = 0
    withdraw: int = 0  # remove listings but retain the signed relationship
    stocking_target: int | None = None  # desired breadth for this and subsequent periods

    def __post_init__(self):
        _name(self.network, "outlet network")
        for value in (self.sign, self.list_outlets, self.withdraw):
            _quantity(value, "outlet action quantity")
        if self.stocking_target is not None:
            _quantity(self.stocking_target, "outlet stocking target")


@dataclass(frozen=True)
class OutletState:
    signed: int
    listed: int
    stocking_target: int
    pending_sign: tuple = ()  # (effective shopping period, number of outlets)
    pending_listing: tuple = ()


def initial_outlets(networks):
    states, stocks = {}, set()
    for network in networks:
        if not isinstance(network, OutletNetwork):
            raise ValueError("expected an OutletNetwork")
        if network.id in states or network.stock in stocks:
            raise ValueError("each outlet network needs a distinct ID and local stock pool")
        states[network.id] = OutletState(network.initial_signed, network.initial_listed, network.max_outlets)
        stocks.add(network.stock)
    return states


def _due(pending, period):
    return (sum(n for due, n in pending if due <= period),
            tuple((due, n) for due, n in pending if due > period))


def _authorized_actions(networks, actions):
    controllers = {network.id: network.actor for network in networks}
    changes = {}
    for actor, action in actions:
        if not isinstance(action, OutletAction) or action.network not in controllers:
            raise ValueError("outlet action requires a configured network")
        if actor != controllers[action.network]:
            raise ValueError("outlet action requires the network controller's authority")
        if action.network in changes:
            raise ValueError("supply at most one outlet action per network in a decision")
        changes[action.network] = action
    return changes


def outlet_fees(networks, actions):
    """Wallet transfers to commit with accepted listing applications."""
    networks = tuple(networks)
    changes = _authorized_actions(networks, actions)
    return tuple((n.actor, n.fee_recipient, n.listing_fee * changes[n.id].list_outlets)
                 for n in networks if n.listing_fee and n.id in changes and changes[n.id].list_outlets)


def advance_outlets(networks, states, period, actions=()):
    """Project due commitments, then apply authorized decisions to a fresh snapshot."""
    _quantity(period, "outlet shopping period")
    networks = tuple(networks)
    changes = _authorized_actions(networks, actions)
    result = {}
    for network in networks:
        state = states[network.id]
        signed_due, pending_sign = _due(state.pending_sign, period)
        listed_due, pending_listing = _due(state.pending_listing, period)
        signed = state.signed + signed_due
        listed = state.listed + listed_due
        target = state.stocking_target
        if network.id in changes:
            action = changes[network.id]
            if signed + sum(n for _, n in pending_sign) + action.sign > network.max_outlets:
                raise ValueError("signing applications exceed remaining candidate outlets")
            if action.sign and network.sign_lag:
                pending_sign += ((period + network.sign_lag, action.sign),)
            else:
                signed += action.sign
            if action.withdraw > listed:
                raise ValueError("withdrawals exceed currently listed outlets")
            listed -= action.withdraw
            if listed + sum(n for _, n in pending_listing) + action.list_outlets > signed:
                raise ValueError("listing applications exceed signed unlisted outlets")
            if action.list_outlets and network.listing_lag:
                pending_listing += ((period + network.listing_lag, action.list_outlets),)
            else:
                listed += action.list_outlets
            if action.stocking_target is not None:
                if action.stocking_target > network.max_outlets:
                    raise ValueError("stocking target exceeds the candidate network")
                target = action.stocking_target
        result[network.id] = OutletState(signed, listed, target, pending_sign, pending_listing)
    return result


def outlet_status(network, state, free_on_hand):
    """Breadth-first placement within one local pool, with at least one free unit per live outlet."""
    _quantity(free_on_hand, "free on-hand outlet stock")
    stocked = min(state.listed, state.stocking_target, free_on_hand)
    pending_sign = sum(n for _, n in state.pending_sign)
    pending_listing = sum(n for _, n in state.pending_listing)
    return dict(province=network.province, stock=network.stock, signed=state.signed, listed=state.listed,
                stocked=stocked, stocking_target=state.stocking_target, free_on_hand=free_on_hand,
                pending_sign=pending_sign, sign_due=state.pending_sign, pending_listing=pending_listing,
                listing_due=state.pending_listing, remaining_candidates=network.max_outlets - state.signed - pending_sign,
                new_order_limit=stocked * network.weekly_units_per_outlet)
