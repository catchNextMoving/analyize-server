class ExternalIOError(RuntimeError):
    """Base class for expected provider and repository failures."""


class ProviderError(ExternalIOError):
    pass


class ProviderTimeout(ProviderError):
    pass


class ProviderUnavailable(ProviderError):
    pass


class ProviderInvalidResponse(ProviderError):
    pass


class RepositoryError(ExternalIOError):
    pass


class RepositoryTimeout(RepositoryError):
    pass


class RepositoryUnavailable(RepositoryError):
    pass


class RepositoryInvalidResponse(RepositoryError):
    pass


class RepositoryResultLimitExceeded(RepositoryError):
    pass
