class Problem(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


def not_found() -> Problem:
    return Problem(404, "NOT_FOUND", "This resource is unavailable or you do not have access.")


def conflict(message: str) -> Problem:
    return Problem(409, "STALE_VERSION", message)
