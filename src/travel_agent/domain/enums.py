"""Core domain enumerations for the travel planning agent."""

from enum import StrEnum


class WorkflowStatus(StrEnum):
    """Lifecycle state of the parent planning graph."""

    CLARIFYING = "clarifying"
    PLANNING = "planning"
    RESEARCHING = "researching"
    SCHEDULING = "scheduling"
    VALIDATING = "validating"
    REPAIRING = "repairing"
    AWAITING_APPROVAL = "awaiting_approval"
    SAVING = "saving"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    FAILED = "failed"


class EvidenceStatus(StrEnum):
    """Freshness and reliability of a single piece of evidence."""

    LIVE = "live"
    CACHED = "cached"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"
    CONFLICTING = "conflicting"


class InformationStatus(StrEnum):
    """User-facing information status for itinerary items and candidates."""

    LIVE_VERIFIED = "live_verified"
    CACHED_FRESH = "cached_fresh"
    ESTIMATED = "estimated"
    USER_PROVIDED = "user_provided"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    CONFLICTING = "conflicting"


class BookingStatus(StrEnum):
    """Booking state. Queries never imply a confirmed booking."""

    NOT_BOOKED = "not_booked"
    REQUIRES_EXTERNAL_BOOKING = "requires_external_booking"
    UNAVAILABLE = "unavailable"


class ErrorLayer(StrEnum):
    """Unified error classification across agents, tools and evaluation."""

    PARSING = "parsing"
    ROUTING = "routing"
    PARAMETER = "parameter"
    SEMANTIC = "semantic"
    EXECUTION = "execution"
    RESULT = "result"


class ValidationStatus(StrEnum):
    """Top-level status of a validation report."""

    PASS = "pass"
    NEEDS_REPAIR = "needs_repair"
    BLOCKED = "blocked"


class ResearchStatus(StrEnum):
    """Completion status of a research task."""

    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"


class ApprovalStatus(StrEnum):
    """Lifecycle status of the save-itinerary approval."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class ApprovalDecision(StrEnum):
    """Decision submitted by the user for an approval request."""

    APPROVE = "approve"
    REJECT = "reject"
    CANCEL = "cancel"


class Capability(StrEnum):
    """External data capabilities exposed by the research tools."""

    TRAIN = "train"
    ROUTE = "route"
    WEATHER = "weather"
    POI = "poi"
    HOTEL = "hotel"
    TICKET = "ticket"
    WEB = "web"
    GEOCODE = "geocode"
    REVERSE_GEOCODE = "reverse_geocode"
    POI_DETAIL = "poi_detail"
    NEARBY = "nearby"
    DISTANCE = "distance"
    NAV_LINK = "nav_link"
    TAXI_LINK = "taxi_link"
    PERSONAL_MAP = "personal_map"


class CandidateType(StrEnum):
    """Category of a normalized research candidate."""

    ATTRACTION = "attraction"
    INTERCITY_TRANSPORT = "intercity_transport"
    LOCAL_TRANSPORT = "local_transport"
    HOTEL = "hotel"
    TICKET = "ticket"
    OTHER = "other"


class ItineraryItemType(StrEnum):
    """Category of an item in a daily itinerary timeline."""

    TRANSPORT = "transport"
    ATTRACTION = "attraction"
    HOTEL = "hotel"
    TICKET = "ticket"
    MEAL = "meal"
    FREE_TIME = "free_time"
    OTHER = "other"


class BudgetCategory(StrEnum):
    """Budget line categories."""

    TRANSPORTATION = "transportation"
    ACCOMMODATION = "accommodation"
    TICKETS = "tickets"
    LOCAL_TRANSPORT = "local_transport"
    FOOD = "food"
    OTHER = "other"


class LinkType(StrEnum):
    """Classification of an evidence or candidate URL."""

    OFFICIAL = "official"
    BOOKING = "booking"
    MAP = "map"
    GUIDE = "guide"
    REFERENCE = "reference"
    NONE = "none"


class OverwritePolicy(StrEnum):
    """Overwrite policy for the save-itinerary write tool."""

    REJECT_IF_EXISTS = "reject_if_exists"
    REPLACE_SAME_REVISION = "replace_same_revision"


class Pace(StrEnum):
    """Preferred travel pace."""

    RELAXED = "relaxed"
    BALANCED = "balanced"
    PACKED = "packed"


class IntercityTransportPreference(StrEnum):
    """Preferred transport mode between cities."""

    TRAIN = "train"
    FLIGHT = "flight"
    CAR = "car"
    BUS = "bus"
    FLEXIBLE = "flexible"


class LocalTransportPreference(StrEnum):
    """Preferred transport mode within a city."""

    PUBLIC_TRANSIT = "public_transit"
    WALKING = "walking"
    CYCLING = "cycling"
    DRIVING = "driving"
    FLEXIBLE = "flexible"


class AgentRole(StrEnum):
    """Roles participating in the structured agent protocol."""

    PLANNER = "planner"
    RESEARCH = "research"
    VALIDATOR = "validator"
    SYSTEM = "system"


class AgentStatus(StrEnum):
    """Execution outcome returned by an agent."""

    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    NEEDS_INPUT = "needs_input"
    BLOCKED = "blocked"


class PriceBasis(StrEnum):
    """Semantics of a provider-supplied price value."""

    LOWEST_ROOM_TYPE = "lowest_room_type_price"


class ToolSource(StrEnum):
    """Origin of a registered tool specification."""

    CANONICAL = "canonical"
    MCP_NATIVE = "mcp_native"


class CircuitState(StrEnum):
    """Lifecycle state of a per-key circuit breaker."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class RepairOperationType(StrEnum):
    """Supported deterministic operations in a ReAct repair proposal."""

    SHIFT_TIME = "shift_time"
    REPLACE_ITEM = "replace_item"
    ADD_ITEM = "add_item"
    REMOVE_ITEM = "remove_item"
    ADD_WEATHER_BACKUP = "add_weather_backup"
    ADD_NOTE = "add_note"


class RunKind(StrEnum):
    """Kinds of background trip execution runs."""

    CREATE = "create"
    RESUME = "resume"
    REPLAN = "replan"


class RunStatus(StrEnum):
    """Lifecycle states of a persisted trip execution run."""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_CLARIFICATION = "waiting_clarification"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
