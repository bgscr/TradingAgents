import json
import os
from datetime import datetime
from io import StringIO

import pandas as pd
import requests

from .errors import VendorNotConfiguredError, VendorRateLimitError
from .vendor_http import checked_get

API_BASE_URL = "https://www.alphavantage.co/query"

# Network timeout (seconds) so a stalled Alpha Vantage request can't hang the
# CLI/agents indefinitely (#990).
REQUEST_TIMEOUT = 30


class AlphaVantageNotConfiguredError(VendorNotConfiguredError):
    """Raised when Alpha Vantage is selected but no API key is configured.

    A VendorNotConfiguredError (and thus still a ValueError), so the routing
    layer's "vendor unavailable" handling and existing ValueError callers both
    keep working.
    """
    pass


def get_api_key() -> str:
    """Retrieve the API key for Alpha Vantage from environment variables."""
    api_key = os.getenv("ALPHA_VANTAGE_API_KEY")
    if not api_key:
        raise AlphaVantageNotConfiguredError(
            "ALPHA_VANTAGE_API_KEY environment variable is not set."
        )
    return api_key

def format_datetime_for_api(date_input) -> str:
    """Convert various date formats to YYYYMMDDTHHMM format required by Alpha Vantage API."""
    if isinstance(date_input, str):
        # If already in correct format, return as-is
        if len(date_input) == 13 and 'T' in date_input:
            return date_input
        # Try to parse common date formats
        try:
            dt = datetime.strptime(date_input, "%Y-%m-%d")
            return dt.strftime("%Y%m%dT0000")
        except ValueError:
            try:
                dt = datetime.strptime(date_input, "%Y-%m-%d %H:%M")
                return dt.strftime("%Y%m%dT%H%M")
            except ValueError:
                raise ValueError(f"Unsupported date format: {date_input}") from None
    elif isinstance(date_input, datetime):
        return date_input.strftime("%Y%m%dT%H%M")
    else:
        raise ValueError(f"Date must be string or datetime object, got {type(date_input)}")

class AlphaVantageRateLimitError(VendorRateLimitError):
    """Raised when the Alpha Vantage API rate limit is exceeded."""
    pass

class AlphaVantageEntitlementError(AlphaVantageRateLimitError):
    """Remote subscription denial; retains the legacy routing exception family."""


def _make_api_request(function_name: str, params: dict) -> dict | str:
    """Helper function to make API requests and handle responses.

    Raises:
        AlphaVantageRateLimitError: When API rate limit is exceeded
    """
    # Create a copy of params to avoid modifying the original
    api_params = params.copy()
    api_params.update({
        "function": function_name,
        "apikey": get_api_key(),
        "source": "trading_agents",
    })

    # Handle entitlement parameter if present in params or global variable
    current_entitlement = globals().get('_current_entitlement')
    entitlement = api_params.get("entitlement") or current_entitlement

    if entitlement:
        api_params["entitlement"] = entitlement
    elif "entitlement" in api_params:
        # Remove entitlement if it's None or empty
        api_params.pop("entitlement", None)

    response = checked_get(requests.get, API_BASE_URL, params=api_params, timeout=REQUEST_TIMEOUT)

    response_text = response.text

    try:
        payload = json.loads(response_text)
    except json.JSONDecodeError:
        payload = None

    if not isinstance(payload, dict):
        # Stock and technical endpoints return CSV. A plain-text error page is
        # not data, even when the HTTP status is 200.
        header = response_text.lstrip().partition("\n")[0].split(",")
        if (api_params.get("datatype") == "csv" or function_name.startswith("TIME_SERIES_")) and (
            len(header) > 1 and header[0].strip().lower() in {"timestamp", "time", "date"}
        ):
            return response_text
        raise ValueError("Alpha Vantage: invalid_response")

    if any(key in payload for key in ("Error Message", "error", "error_message")):
        raise ValueError("Alpha Vantage: provider_error")
    if "Information" in payload or "Note" in payload:
        notice = payload.get("Information") or payload.get("Note")
        low = notice.lower() if isinstance(notice, str) else ""
        if any(m in low for m in ("rate limit", "requests per day", "call frequency")):
            raise AlphaVantageRateLimitError("Alpha Vantage: rate_limited")
        if any(marker in low for marker in ("premium", "subscription", "entitlement")):
            raise AlphaVantageEntitlementError("Alpha Vantage: permission_denied")
        if "api key" in low or "apikey" in low:
            raise AlphaVantageNotConfiguredError("Alpha Vantage: authentication_failed")
        raise ValueError("Alpha Vantage: provider_notice")
    if api_params.get("datatype") == "csv":
        raise ValueError("Alpha Vantage: invalid_csv")
    data_keys = {
        "NEWS_SENTIMENT": ("feed",),
        "INSIDER_TRANSACTIONS": ("data",),
        "OVERVIEW": ("Symbol",),
        "BALANCE_SHEET": ("annualReports", "quarterlyReports"),
        "CASH_FLOW": ("annualReports", "quarterlyReports"),
        "INCOME_STATEMENT": ("annualReports", "quarterlyReports"),
    }.get(function_name)
    if payload and data_keys:
        field_type = str if function_name == "OVERVIEW" else list
        if not any(isinstance(payload.get(key), field_type) for key in data_keys):
            raise ValueError("Alpha Vantage: invalid_response")
    return response_text



def _filter_csv_by_date_range(csv_data: str, start_date: str, end_date: str) -> str:
    """
    Filter CSV data to include only rows within the specified date range.

    Args:
        csv_data: CSV string from Alpha Vantage API
        start_date: Start date in yyyy-mm-dd format
        end_date: End date in yyyy-mm-dd format

    Returns:
        Filtered CSV string
    """
    if not csv_data or csv_data.strip() == "":
        return csv_data

    try:
        # Parse CSV data
        df = pd.read_csv(StringIO(csv_data))

        # Assume the first column is the date column (timestamp)
        date_col = df.columns[0]
        df[date_col] = pd.to_datetime(df[date_col])

        # Filter by date range
        start_dt = pd.to_datetime(start_date)
        end_dt = pd.to_datetime(end_date)

        filtered_df = df[(df[date_col] >= start_dt) & (df[date_col] <= end_dt)]

        # Convert back to CSV string
        return filtered_df.to_csv(index=False)

    except (ValueError, TypeError, IndexError, OverflowError):
        pass
    raise ValueError("Alpha Vantage: invalid_csv")
