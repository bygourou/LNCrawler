from django.http import HttpRequest


def get_client_ip(request: HttpRequest) -> str | None:
    """
    Get the client's IP address from the request
    """
    x_forwarded_for = request.headers.get("x-forwarded-for")
    ip: str | None
    if x_forwarded_for:
        ip = x_forwarded_for.split(",")[0]
    else:
        ip = request.META.get("REMOTE_ADDR")
    return ip if isinstance(ip, str) else None
