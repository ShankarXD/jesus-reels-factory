class FactoryError(Exception):
    """Base. `retryable` tells the recovery job whether trying again can help."""
    retryable = False


class TransientError(FactoryError):
    retryable = True


class QuotaError(FactoryError):
    """A daily or rate limit was reached. Stop politely and continue later; never counts as a failed attempt."""
    retryable = True


class AuthError(FactoryError):
    """Credentials missing, expired or lacking a permission. Needs the administrator."""


class PermanentError(FactoryError):
    pass


class ContentRejected(FactoryError):
    """Script or video failed quality control."""
    retryable = True


class PublishingBlocked(FactoryError):
    """Meta temporarily blocked the Page or app from posting. All publishing pauses."""
