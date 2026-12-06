"""Business category catalog.

Each category maps to one or more OpenStreetMap tag filters. The catalog is the
single source of truth for which categories StudioAgent can discover, and it is
also used by the dashboard for human readable labels.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    osm_filters: tuple[tuple[str, str], ...]


def _cat(key: str, label: str, osm_key: str, osm_value: str) -> Category:
    return Category(key=key, label=label, osm_filters=((osm_key, osm_value),))


CATEGORIES: dict[str, Category] = {
    c.key: c
    for c in (
        _cat("restaurants", "Restaurants", "amenity", "restaurant"),
        _cat("cafes", "Cafés", "amenity", "cafe"),
        _cat("bars", "Bars & pubs", "amenity", "bar"),
        _cat("hotels", "Hotels", "tourism", "hotel"),
        _cat("guest_houses", "Guest houses", "tourism", "guest_house"),
        _cat("dentists", "Dentists", "amenity", "dentist"),
        _cat("doctors", "Doctors & clinics", "amenity", "doctors"),
        _cat("veterinary", "Veterinary clinics", "amenity", "veterinary"),
        _cat("lawyers", "Lawyers", "office", "lawyer"),
        _cat("accountants", "Accountants", "office", "accountant"),
        _cat("real_estate_agents", "Real estate agents", "office", "estate_agent"),
        _cat("architects", "Architects", "office", "architect"),
        _cat("gyms", "Gyms & fitness", "leisure", "fitness_centre"),
        _cat("hair_salons", "Hair salons", "shop", "hairdresser"),
        _cat("beauty_salons", "Beauty salons", "shop", "beauty"),
        _cat("bakeries", "Bakeries", "shop", "bakery"),
        _cat("florists", "Florists", "shop", "florist"),
        _cat("clothing_stores", "Clothing stores", "shop", "clothes"),
        _cat("electronics_stores", "Electronics stores", "shop", "electronics"),
        _cat("furniture_stores", "Furniture stores", "shop", "furniture"),
        _cat("car_repairs", "Car repair shops", "shop", "car_repair"),
        _cat("plumbers", "Plumbers", "craft", "plumber"),
        _cat("electricians", "Electricians", "craft", "electrician"),
        _cat("photographers", "Photographers", "craft", "photographer"),
        _cat("travel_agencies", "Travel agencies", "shop", "travel_agency"),
        _cat("laundry", "Laundry & dry cleaning", "shop", "laundry"),
        _cat("childcare", "Childcare", "amenity", "childcare"),
        _cat("jewelry", "Jewellery stores", "shop", "jewelry"),
    )
}

ALL_CATEGORY_KEYS: tuple[str, ...] = tuple(CATEGORIES)

DEFAULT_CATEGORY_KEYS: tuple[str, ...] = (
    "restaurants",
    "cafes",
    "hotels",
    "dentists",
    "lawyers",
    "accountants",
    "real_estate_agents",
    "gyms",
    "hair_salons",
    "bakeries",
    "car_repairs",
    "plumbers",
)


def category_label(key: str | None) -> str:
    """Return a human readable label for a category key."""
    if not key:
        return "Unknown"
    category = CATEGORIES.get(key)
    return category.label if category else key.replace("_", " ").title()
