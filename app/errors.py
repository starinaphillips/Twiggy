"""One error type for everything the user can cause. REST, MCP and the agent all
turn it into a message with a stable `code`, so the model can react to it."""


# Which HTTP status each error code gets. Anything not listed is 400 (or 422 for invalid_* codes).
_STATUS = {
    "unauthorized": 401, "invalid_credentials": 401,
    "user_not_found": 404, "restaurant_not_found": 404, "dish_not_found": 404,
    "order_not_found": 404, "not_in_cart": 404,
    "email_taken": 409, "different_restaurant": 409, "cart_changed": 409, "confirmation_used": 409,
    "confirmation_superseded": 409, "already_cancelled": 409, "cannot_cancel": 409,
    "confirmation_expired": 410,
    "rate_limited": 429,
    "conversation_not_found": 404, "turn_in_progress": 409,
    "llm_not_configured": 503, "llm_error": 502,
    "allergen_conflict": 422, "diet_conflict": 422, "restaurant_closed": 422, "too_far": 422, "cart_empty": 422,
    "quantity_too_large": 422, "high_value_ack_required": 422, "not_confirmed": 422,
    "invalid_confirmation": 422, "unknown_diet": 422,
}


def http_status(code: str) -> int:
    if code in _STATUS:
        return _STATUS[code]
    return 422 if code.startswith("invalid_") else 400


class TwiggyError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after: int | None = None   # seconds; set by the rate limiter

    def to_dict(self) -> dict:
        return {"error": self.code, "message": self.message}
