"""Error boundary for calendar operations on already accepted market decisions."""
from functools import wraps


def after_validation(operation):
    """A failed internal posting must roll back without recording a rejected decision."""
    @wraps(operation)
    def execute(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except ValueError as error:
            raise RuntimeError(f"market execution failed: {error}") from error
    return execute
