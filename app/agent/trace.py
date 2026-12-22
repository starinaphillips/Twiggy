"""Short, human-readable lines for the tool trace the user sees ("Searching Pune for biryani under ₹300")."""


def describe_call(name: str, a: dict) -> str:
    a = a if isinstance(a, dict) else {}
    if name == "search_restaurants":
        bits = []
        if a.get("query"):
            bits.append(f"“{a['query']}”")
        if a.get("cuisine"):
            bits.append(str(a["cuisine"]))
        if a.get("max_price"):
            bits.append(f"under ₹{a['max_price']}")
        if a.get("min_spice"):
            bits.append("spicy" if a["min_spice"] >= 4 else f"spice {a['min_spice']}+")
        if a.get("max_spice") is not None and a.get("max_spice") <= 1:
            bits.append("mild")
        if a.get("max_eta_minutes"):
            bits.append(f"within {a['max_eta_minutes']} min")
        where = f" in {a['city']}" if a.get("city") else ""
        return "Searching" + (" " + ", ".join(bits) if bits else " restaurants") + where
    if name == "get_menu":
        return f"Opening the menu of {a.get('restaurant_id', '?')}"
    if name == "add_to_cart":
        return f"Adding {a.get('quantity', 1)} × {a.get('dish_id', '?')} to the cart"
    if name == "remove_from_cart":
        return f"Removing {a.get('dish_id', '?')} from the cart"
    if name == "clear_cart":
        return "Emptying the cart"
    if name == "view_cart":
        return "Checking the cart"
    if name == "preview_order":
        return "Preparing the order preview"
    if name == "place_order":
        return "Placing the order"
    if name == "track_order":
        return f"Checking order {a.get('order_id', '?')}"
    if name == "cancel_order":
        return f"Cancelling order {a.get('order_id', '?')}"
    if name == "get_profile":
        return "Reading the saved profile"
    if name == "get_usual_order":
        return "Looking at past orders"
    return f"Using {name}"


def describe_result(name: str, ok: bool, data: dict | None, error_code: str, text: str) -> str:
    if not ok:
        return text if len(text) <= 160 else text[:157] + "..."
    d = data or {}
    if name == "search_restaurants":
        n = d.get("count", 0)
        return f"{n} restaurant{'s' if n != 1 else ''} found" + (" (nothing matches exactly)" if d.get("no_exact_match") else "")
    if name == "get_menu":
        return f"{len(d.get('dishes', []))} safe dishes" + (f", {d['hidden_by_your_profile']} hidden for your profile"
                                                            if d.get("hidden_by_your_profile") else "")
    if name in ("add_to_cart", "remove_from_cart", "clear_cart", "view_cart"):
        return f"Cart: {d.get('item_count', 0)} item(s), ₹{d.get('total', 0)}"
    if name == "preview_order":
        return f"Preview ready: ₹{d.get('total', 0)}, about {d.get('eta_minutes', '?')} min. Waiting for your yes"
    if name == "place_order":
        return f"Order {d.get('order_id', '')} placed: ₹{d.get('total', 0)}"
    if name in ("track_order", "cancel_order"):
        return f"{d.get('order_id', '')}: {d.get('status', '?')}"
    if name == "get_usual_order":
        return f"{len(d.get('usual', []))} repeat order(s) found"
    if name == "get_profile":
        return "Profile read"
    return "Done"
