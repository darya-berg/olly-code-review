from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ParsedQuery:
    raw_query: str = ""
    city: str | None = None
    city_options: list[str] = field(default_factory=list)
    district: str | None = None
    district_options: list[str] = field(default_factory=list)
    neighborhood: str | None = None
    neighborhood_options: list[str] = field(default_factory=list)
    location_city_id: str | None = None
    location_district_id: str | None = None
    location_neighborhood_id: str | None = None
    preferred_city_options: list[str] = field(default_factory=list)
    preferred_district_options: list[str] = field(default_factory=list)
    preferred_neighborhood_options: list[str] = field(default_factory=list)
    preferred_location_city_ids: list[str] = field(default_factory=list)
    preferred_location_district_ids: list[str] = field(default_factory=list)
    preferred_location_neighborhood_ids: list[str] = field(default_factory=list)
    min_price: int | None = None
    max_price: int | None = None
    rooms: float | None = None
    rooms_options: list[float] = field(default_factory=list)
    rooms_min: float | None = None
    rooms_max: float | None = None
    area_min_sqm: float | None = None
    housing_type: str = "apartment"
    lease_type: str = "long_term"
    no_broker: bool = False
    pets_allowed: bool = False
    balcony: bool = False
    furniture: bool = False
    elevator: bool = False
    parking: bool = False
    mamad: bool = False
    entry_date: str | None = None
    important_preferences: list[str] = field(default_factory=list)
    nice_to_have_preferences: list[str] = field(default_factory=list)
    free_text_preferences: str | None = None


@dataclass
class SearchPlan:
    raw_query: str = ""
    intent: str = "unknown"
    confidence: float | None = None
    region: str | None = None
    region_type: str | None = None
    region_label: str | None = None
    from_city: str | None = None
    to_city: str | None = None
    city_options: list[str] = field(default_factory=list)
    min_price: int | None = None
    max_price: int | None = None
    rooms: float | None = None
    rooms_options: list[float] = field(default_factory=list)
    rooms_min: float | None = None
    rooms_max: float | None = None
    area_min_sqm: float | None = None
    property_type: str | None = None
    lease_type: str = "long_term"
    excluded_property_types: list[str] = field(default_factory=list)
    entry_date_min: str | None = None
    feedback_type: str | None = None
    strategy: str | None = None
    limit_per_city: int | None = None
    needs_confirmation: bool = False
    free_text_preferences: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class UserProfile:
    telegram_user_id: int
    chat_id: int
    username: str | None
    first_name: str | None
    language: str
    notifications_enabled: bool


@dataclass
class SearchFilter:
    id: int
    user_id: int
    raw_query: str
    city: str | None
    district: str | None
    min_price: int | None
    max_price: int | None
    rooms: float | None
    no_broker: bool
    is_active: bool
    city_options: list[str] = field(default_factory=list)
    district_options: list[str] = field(default_factory=list)
    neighborhood: str | None = None
    neighborhood_options: list[str] = field(default_factory=list)
    location_city_id: str | None = None
    location_district_id: str | None = None
    location_neighborhood_id: str | None = None
    preferred_city_options: list[str] = field(default_factory=list)
    preferred_district_options: list[str] = field(default_factory=list)
    preferred_neighborhood_options: list[str] = field(default_factory=list)
    preferred_location_city_ids: list[str] = field(default_factory=list)
    preferred_location_district_ids: list[str] = field(default_factory=list)
    preferred_location_neighborhood_ids: list[str] = field(default_factory=list)
    rooms_options: list[float] = field(default_factory=list)
    rooms_min: float | None = None
    rooms_max: float | None = None
    area_min_sqm: float | None = None
    housing_type: str = "apartment"
    lease_type: str = "long_term"
    pets_allowed: bool = False
    balcony: bool = False
    furniture: bool = False
    elevator: bool = False
    parking: bool = False
    mamad: bool = False
    entry_date: str | None = None
    important_preferences: list[str] = field(default_factory=list)
    nice_to_have_preferences: list[str] = field(default_factory=list)
    free_text_preferences: str | None = None


@dataclass
class PendingSearch:
    user_id: int
    raw_query: str
    city: str | None
    district: str | None
    min_price: int | None
    max_price: int | None
    rooms: float | None
    no_broker: bool
    missing_field: str | None = None
    mode: str = "collecting"
    editing_search_id: int | None = None
    city_options: list[str] = field(default_factory=list)
    district_options: list[str] = field(default_factory=list)
    neighborhood: str | None = None
    neighborhood_options: list[str] = field(default_factory=list)
    location_city_id: str | None = None
    location_district_id: str | None = None
    location_neighborhood_id: str | None = None
    preferred_city_options: list[str] = field(default_factory=list)
    preferred_district_options: list[str] = field(default_factory=list)
    preferred_neighborhood_options: list[str] = field(default_factory=list)
    preferred_location_city_ids: list[str] = field(default_factory=list)
    preferred_location_district_ids: list[str] = field(default_factory=list)
    preferred_location_neighborhood_ids: list[str] = field(default_factory=list)
    rooms_options: list[float] = field(default_factory=list)
    rooms_min: float | None = None
    rooms_max: float | None = None
    area_min_sqm: float | None = None
    housing_type: str = "apartment"
    lease_type: str = "long_term"
    pets_allowed: bool = False
    balcony: bool = False
    furniture: bool = False
    elevator: bool = False
    parking: bool = False
    mamad: bool = False
    entry_date: str | None = None
    important_preferences: list[str] = field(default_factory=list)
    nice_to_have_preferences: list[str] = field(default_factory=list)
    free_text_preferences: str | None = None


@dataclass
class Listing:
    source: str
    external_id: str
    url: str
    photo_url: str | None
    title: str
    location: str | None
    city: str | None
    district: str | None
    price: int | None
    rooms: float | None
    is_broker: bool
    summary: str
    raw_text: str
    neighborhood: str | None = None
    location_city_id: str | None = None
    location_district_id: str | None = None
    location_neighborhood_id: str | None = None
    photo_count: int = 0
    photo_urls: list[str] = field(default_factory=list)
    street: str | None = None
    area_sqm: float | None = None
    floor: int | None = None
    total_floors: int | None = None
    entry_date: str | None = None
    source_posted_at: str | None = None
    bedrooms: float | None = None
    features: list[str] = field(default_factory=list)


@dataclass
class LikedApartment:
    user_id: int
    listing_id: int
