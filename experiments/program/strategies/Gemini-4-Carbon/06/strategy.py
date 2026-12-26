def decide(observation):
    # Extract market data to decide audience
    heat = observation.get('market', {}).get('segment_heat', {})
    audience = "office"
    if heat:
        audience = max(heat, key=heat.get)

    # Determine shoe choice based on stock availability (simple heuristic)
    # Prefer support (higher price) if available, otherwise flex
    stock = observation.get('stock', {})
    flex_stock = sum(stock.get('flex', {}).values())
    support_stock = sum(stock.get('support', {}).values())
    
    shoe = "support" if support_stock >= flex_stock else "flex"

    # Construct the action dictionary
    return {
        "audience": audience,
        "shoe": shoe,
        "page": "look",
        "guide": "none",
        "coupon_yuan": 0,
        "service": "exchange",
        "visit_bid_yuan": 20,
        "visit_cap_yuan": 5000
    }
