import json

def decide(observation):
    # Basic strategy: cycle store, meal, and content type
    day = observation.get('round', 1) - 1
    stores = ['office', 'mall', 'street']
    meals = ['lunch', 'dinner', 'party']
    contents = ['menu', 'visit', 'occasion']
    
    # Select based on day cycle
    store = stores[day % 3]
    meal = meals[day % 3]
    content = contents[day % 3]
    
    # Default prices
    prices = {'lunch': 49, 'dinner': 109, 'party': 189}
    price = prices.get(meal, 49)
    
    # Spend 10% of cash_fen on marketing, capped at 500 Yuan
    cash = observation.get('cash_fen', 0)
    media_yuan = min(max(50, cash // 100 // 10), 500)
    
    return {
        'store': store,
        'meal': meal,
        'content': content,
        'price_yuan': price,
        'media_yuan': media_yuan,
        'limit': 50,
        'network': True
    }
