"""Parameter alias tables mapping canonical keys to provider field names."""

from __future__ import annotations

from travel_agent.domain.enums import Capability

PARAM_ALIASES: dict[Capability, dict[str, tuple[str, ...]]] = {
    Capability.TRAIN: {
        "origin": (
            "origin",
            "from",
            "from_city",
            "fromCity",
            "from_station",
            "fromStation",
            "departure",
            "start",
            "departure_station",
            "出发站",
        ),
        "destination": (
            "destination",
            "to",
            "to_city",
            "toCity",
            "to_station",
            "toStation",
            "arrival",
            "end",
            "arrival_station",
            "到达站",
        ),
        "date": (
            "date",
            "dep_date",
            "depart_date",
            "departDate",
            "travel_date",
            "departure_date",
            "出发日期",
        ),
        "seat_type": (
            "seat_type",
            "seatType",
            "seat",
            "type",
            "seat_class_name",
            "座位类型",
        ),
    },
    Capability.ROUTE: {
        "origin": ("origin", "from", "start", "source", "origin_location"),
        "destination": ("destination", "to", "end", "target", "destination_location"),
        "origin_city": ("origin_city", "city", "from_city"),
        "destination_city": ("destination_city", "cityd", "to_city"),
        "mode": ("mode", "type", "travel_mode", "route_type"),
    },
    Capability.WEATHER: {
        "city": ("city", "location", "address", "city_name", "城市"),
        "start_date": ("start_date", "startDate", "date", "begin_date", "start", "forecast_date"),
        "days": ("days", "day_count", "dayCount", "count", "extend_days", "duration"),
    },
    Capability.POI: {
        "city": ("city", "location", "city_name", "cityName", "region", "城市"),
        "keyword": ("keyword", "keywords", "query", "q", "search", "keyword_text", "关键词"),
        "radius": ("radius", "distance", "around_radius", "radius_meters"),
    },
    Capability.HOTEL: {
        "city": (
            "city",
            "location",
            "destination",
            "dest_name",
            "city_name",
            "cityName",
            "城市",
        ),
        "check_in": ("check_in", "checkIn", "checkin", "check_in_date", "arrival_date", "入住日期"),
        "check_out": (
            "check_out",
            "checkOut",
            "checkout",
            "check_out_date",
            "departure_date",
            "离店日期",
        ),
        "guests": ("guests", "guest_count", "guestCount", "adults", "people", "persons", "人数"),
        "key_words": (
            "key_words",
            "keyWords",
            "keyword",
            "keywords",
            "query",
            "关键词",
        ),
        "poi_name": ("poi_name", "poiName", "nearby_poi", "nearbyPoi", "附近景点"),
        "hotel_types": ("hotel_types", "hotelTypes", "type", "酒店类型"),
        "hotel_bed_types": (
            "hotel_bed_types",
            "hotelBedTypes",
            "bed_types",
            "bedTypes",
            "床型",
        ),
        "hotel_stars": ("hotel_stars", "hotelStars", "star", "stars", "星级"),
        "sort": ("sort", "sort_by", "sortBy", "order", "排序"),
        "max_price": ("max_price", "maxPrice", "price_max", "priceMax", "最高价"),
    },
    Capability.WEB: {
        "query": ("query", "q", "search_query", "keyword", "search"),
        "max_results": (
            "max_results",
            "maxResults",
            "limit",
            "top_k",
            "topK",
            "num_results",
            "count",
        ),
    },
    Capability.GEOCODE: {
        "address": ("address", "addr", "address_text", "location_text", "地址"),
        "city": ("city", "city_name", "cityName", "region", "城市"),
    },
    Capability.REVERSE_GEOCODE: {
        "location": ("location", "coords", "coordinate", "lnglat", "lng_lat"),
    },
    Capability.POI_DETAIL: {
        "poi_id": ("poi_id", "poiId", "id", "poiID", "POI ID"),
    },
    Capability.NEARBY: {
        "keyword": ("keyword", "keywords", "query", "q", "keyword_text", "关键词"),
        "location": ("location", "center", "coords", "lnglat", "lng_lat"),
        "radius": ("radius", "distance", "around_radius", "radius_meters"),
        "strategy": ("strategy", "strategy_type", "strategyType"),
    },
    Capability.DISTANCE: {
        "origin": ("origin", "origins", "from", "start", "source"),
        "destination": ("destination", "dest", "to", "end", "target"),
        "mode": ("mode", "type", "travel_mode", "travelMode"),
    },
    Capability.NAV_LINK: {
        "lon": ("lon", "lng", "longitude", "经度"),
        "lat": ("lat", "latitude", "纬度"),
    },
    Capability.TAXI_LINK: {
        "slon": ("slon", "start_lon", "source_lon", "start_lng"),
        "slat": ("slat", "start_lat", "source_lat"),
        "sname": ("sname", "start_name", "source_name"),
        "dlon": ("dlon", "dest_lon", "destination_lon", "dest_lng"),
        "dlat": ("dlat", "dest_lat", "destination_lat"),
        "dname": ("dname", "dest_name", "destination_name"),
    },
    Capability.PERSONAL_MAP: {
        "org_name": ("org_name", "orgName", "organization", "organization_name"),
        "line_list": ("line_list", "lineList", "lines"),
    },
}
