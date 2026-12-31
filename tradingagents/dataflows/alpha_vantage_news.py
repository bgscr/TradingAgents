import json

from .alpha_vantage_common import _make_api_request, format_datetime_for_api
from .errors import NoMarketDataError


def _request_news(params: dict, subject: str) -> dict[str, str] | str:
    result = _make_api_request("NEWS_SENTIMENT", params)
    # The router accepts nonempty text as evidence, even when it encodes an empty feed.
    payload = json.loads(result) if isinstance(result, str) else result
    if payload.get("feed") == []:
        raise NoMarketDataError(subject, detail="empty news feed")
    return result


def get_news(ticker, start_date, end_date) -> dict[str, str] | str:
    """Returns live and historical market news & sentiment data from premier news outlets worldwide.

    Covers stocks, cryptocurrencies, forex, and topics like fiscal policy, mergers & acquisitions, IPOs.

    Args:
        ticker: Stock symbol for news articles.
        start_date: Start date for news search.
        end_date: End date for news search.

    Returns:
        Dictionary containing news sentiment data or JSON string.

    Raises:
        NoMarketDataError: The provider returned an empty stock news feed.
    """

    params = {
        "tickers": ticker,
        "time_from": format_datetime_for_api(start_date),
        "time_to": format_datetime_for_api(end_date),
    }

    return _request_news(params, ticker)


def get_global_news(curr_date, look_back_days: int = 7, limit: int = 50) -> dict[str, str] | str:
    """Returns global market news & sentiment data without ticker-specific filtering.

    Covers broad market topics like financial markets, economy, and more.

    Args:
        curr_date: Current date in yyyy-mm-dd format.
        look_back_days: Number of days to look back (default 7).
        limit: Maximum number of articles (default 50).

    Returns:
        Dictionary containing global news sentiment data or JSON string.

    Raises:
        NoMarketDataError: The provider returned an empty global news feed.
    """
    from datetime import datetime, timedelta

    # The shared tool passes None for omitted values so every news vendor
    # inherits the active run's configured defaults.
    if look_back_days is None or limit is None:
        from .config import get_config

        config = get_config()
        if look_back_days is None:
            look_back_days = config["global_news_lookback_days"]
        if limit is None:
            limit = config["global_news_article_limit"]

    # Calculate start date
    curr_dt = datetime.strptime(curr_date, "%Y-%m-%d")
    start_dt = curr_dt - timedelta(days=look_back_days)
    start_date = start_dt.strftime("%Y-%m-%d")

    params = {
        "topics": "financial_markets,economy_macro,economy_monetary",
        "time_from": format_datetime_for_api(start_date),
        "time_to": format_datetime_for_api(curr_date),
        "limit": str(limit),
    }

    return _request_news(params, "global news")


def get_insider_transactions(symbol: str) -> dict[str, str] | str:
    """Returns latest and historical insider transactions by key stakeholders.

    Covers transactions by founders, executives, board members, etc.

    Args:
        symbol: Ticker symbol. Example: "IBM".

    Returns:
        Dictionary containing insider transaction data or JSON string.
    """

    params = {
        "symbol": symbol,
    }

    return _make_api_request("INSIDER_TRANSACTIONS", params)
