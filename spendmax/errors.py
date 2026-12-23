class UserError(ValueError):
    """Bad input from the user; shown to them as-is (HTTP 400)."""


class NotFound(LookupError):
    """A referenced row doesn't exist (HTTP 404)."""
