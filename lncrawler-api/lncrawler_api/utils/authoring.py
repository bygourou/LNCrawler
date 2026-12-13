from lncrawler_api.errors import DomainError


class InvalidAuthoring(DomainError):
    """Authoring input (author name / message) rejected by a business rule."""

    code = "invalid"


MAX_AUTHOR_NAME_LENGTH = 100
MAX_MESSAGE_LENGTH = 10000
