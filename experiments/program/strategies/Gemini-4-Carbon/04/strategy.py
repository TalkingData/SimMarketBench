import json

class StrategyAgent:
    def __init__(self):
        self.history = []

    def decide(self, observation):
        self.history.append(observation)
        week = observation.get('week', 0)
        weeks = observation.get('weeks', 53)
        
        action = {}
        
        # 1. Inventory Strategy: Basic replenishment
        # Only buy if free_units + in_transit_units is low
        buy_actions = {}
        for sk, stock in observation.get('stocks', {}).items():
            free = stock.get('free_units', 0)
            transit = stock.get('in_transit_units', 0)
            max_buy = stock.get('max_buy_units', 0)
            
            # Simple thresholding: aim for at least 500 units
            if free + transit < 500 and max_buy > 0:
                buy_actions[sk] = min(max_buy, 1000)
        if buy_actions:
            action['buy'] = buy_actions

        # 2. Outlet Strategy: Sign/List if possible
        outlets_action = {}
        for ok, info in observation.get('outlets', {}).items():
            rem = info.get('remaining_candidates', 0)
            signed = info.get('signed', 0)
            listed = info.get('listed', 0)
            pending_list = info.get('pending_listing', 0)
            
            # Simple expansion: if we have candidates, sign 1 per week
            # If we have signed stores, list 1 per week until listed == signed
            ops = {}
            if rem > 0:
                ops['sign'] = 1
            if signed - listed - pending_list > 0:
                ops['list'] = 1
            
            if ops:
                outlets_action[ok] = ops
        if outlets_action:
            action['outlets'] = outlets_action
            
        # 3. Promotion Strategy: Set price to 299 if week < weeks
        # Note: Must omit promotion for week 53
        if week < weeks:
            promotion_action = {}
            for prov in observation.get('provinces', {}):
                promotion_action[prov] = 29900
            action['promotion'] = promotion_action
            
        return action

agent = StrategyAgent()

def decide(observation):
    return agent.decide(observation)
