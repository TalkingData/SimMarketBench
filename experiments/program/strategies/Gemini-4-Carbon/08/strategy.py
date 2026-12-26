import json

class StrategyManager:
    def __init__(self):
        self.last_pub_day = {}
        self.produced_ids = set()
        self.research_done = False

    def decide(self, obs):
        action = {}
        day = obs['day']
        budget = obs['remaining_yuan']
        production_load = obs['production_load']
        assets = obs['assets']
        
        # 1. Research Strategy: Conduct early if budget allows
        if not self.research_done and not obs['research_pending'] and day <= 25 and budget >= 2200:
            # Research the most active scene
            best_scene = max(obs['market'], key=lambda s: obs['market'][s]['conversation_index'])
            action['research'] = best_scene
            self.research_done = True
            budget -= 2200

        # 2. Production Strategy
        # Prefer demo (cheap) or others based on needs. Max 2 shifts/day.
        if production_load < 2 and budget > 5000:
            # Choose scene with high shopping search index
            best_scene = max(obs['market'], key=lambda s: obs['market'][s]['shopping_search_index'])
            content_id = f"{best_scene}_{day}"
            if content_id not in assets:
                # Select evidence type based on capacity/budget
                action['produce'] = {
                    "id": content_id,
                    "scene": best_scene,
                    "evidence": "demo"
                }
                budget -= 4200

        # 3. Publish Strategy
        publish = []
        for aid, asset in assets.items():
            # Eligibility check
            if asset['ready_day'] <= day and asset['uses'] < 3:
                # Channel selection
                if asset['search_ready'] and aid in self.last_pub_day:
                    pub_gap = day - self.last_pub_day[aid]
                    if 1 <= pub_gap <= 10 and budget >= 1600 + 50:
                        publish.append({"id": aid, "channel": "search", "bid_yuan": 50})
                        budget -= 1650
                elif budget >= 4100:
                    publish.append({"id": aid, "channel": "notes", "bid_yuan": 0})
                    self.last_pub_day[aid] = day
                    budget -= 4100
        
        if publish:
            action['publish'] = publish
            
        return action

_manager = StrategyManager()

def decide(observation):
    return _manager.decide(observation)
