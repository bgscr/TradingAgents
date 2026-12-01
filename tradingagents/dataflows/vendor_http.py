"""Bound request failures before they reach routing diagnostics or analyst tools."""

from requests import HTTPError, RequestException


class VendorHTTPError(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"vendor_http_{status_code}")


def checked_get(get, url, *, params, timeout):
    try:
        response = get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response
    except HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else None
    except RequestException:
        code = None

    # Raise outside the handler so the original request/response is not chained.
    if type(code) is int and 400 <= code <= 599:
        raise VendorHTTPError(code)
    raise RuntimeError("vendor_transport_error")
