"""Distance and delivery time. Plain maths, no database."""
import math

from . import config


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line distance between two points on Earth, in km."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def travel_minutes(km: float) -> int:
    return math.ceil(km * config.ROAD_FACTOR / config.AVG_SPEED_KMPH * 60)


def eta_minutes(prep_minutes: int, km: float) -> int:
    """ETA = kitchen prep time + distance-based travel time."""
    return int(prep_minutes) + travel_minutes(km)
