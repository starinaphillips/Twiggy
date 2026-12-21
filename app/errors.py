"""One error type for everything the user can cause. REST, MCP and the agent all
turn it into a message with a stable `code`, so the model can react to it."""


class TwiggyError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict:
        return {"error": self.code, "message": self.message}
