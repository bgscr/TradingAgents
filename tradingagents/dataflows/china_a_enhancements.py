from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import akshare as ak
import pandas as pd

from .config import get_config
from .monetary_facts import extract_chinese_monetary_facts, render_monetary_source_facts
from .symbol_utils import resolve_china_a_symbol

CATEGORY_FLOW_SENTIMENT = "flow_sentiment"
CATEGORY_ANNOUNCEMENTS = "announcements"
CATEGORY_INDUSTRY_POLICY = "industry_policy"

PRESET_CATEGORIES = {
    "basic": set(),
    "flow_sentiment": {CATEGORY_FLOW_SENTIMENT},
    "announcements": {CATEGORY_ANNOUNCEMENTS},
    "industry_policy": {CATEGORY_INDUSTRY_POLICY},
    "all": {
        CATEGORY_FLOW_SENTIMENT,
        CATEGORY_ANNOUNCEMENTS,
        CATEGORY_INDUSTRY_POLICY,
    },
}

SOURCE_TIMEOUT_SECONDS = 8
CACHE_TTL_SECONDS = 6 * 60 * 60
MAX_SOURCE_LINES = 8
MAX_SOURCE_LINE_CHARS = 360
SOURCE_LINE_PREFIXES = ("- Source:", "- Source unavailable:")
STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"


@dataclass(frozen=True)
class SourceResult:
    source: str
    status: str
    as_of: str | None
    records: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class SnapshotSection:
    title: str
    results: Sequence[SourceResult]
    status: str


def _cache_root() -> Path:
    return Path(get_config()["data_cache_dir"]) / "china_a_enhancements"


def _cache_path(
    ticker: str, curr_date: str, preset: str, categories: set[str], *, industry_today: bool | None = None,
) -> Path:
    identity = {
        "ticker": ticker,
        "curr_date": curr_date,
        "preset": preset,
        "categories": sorted(categories),
    }
    if CATEGORY_ANNOUNCEMENTS in categories:
        # Rendered snapshots from before either validation policy are untrusted.
        identity["announcement_date_policy"] = "cninfo-dates-v1"
        identity["eastmoney_notice_policy"] = "code-title-date-v1"
    if CATEGORY_FLOW_SENTIMENT in categories:
        identity["individual_fund_flow_projection"] = "percent-only-v1"
    if CATEGORY_INDUSTRY_POLICY in categories:
        identity["industry_today"] = (
            _IndustryClock(curr_date).check() if industry_today is None else industry_today
        )
        # Older same-day snapshots may count a sector diagnostic as evidence.
        identity["industry_projection"] = "timed-v3" if identity["industry_today"] else "timed-v2"
    key = json.dumps(identity, sort_keys=True)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return _cache_root() / f"{digest}.md"


def _read_cache(path: Path, *, clock: _IndustryClock | None = None) -> str | None:
    if not path.exists():
        return None
    age = datetime.now().timestamp() - path.stat().st_mtime
    if age > CACHE_TTL_SECONDS:
        return None
    if age < 0 and clock is not None:
        clock.valid = False
    return path.read_text(encoding="utf-8")


def _write_cache(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _call_source(
    source: str,
    fn: Callable[[], pd.DataFrame],
    timeout_seconds: int = SOURCE_TIMEOUT_SECONDS,
) -> tuple[pd.DataFrame | None, SourceResult | None]:
    def _wrapped() -> pd.DataFrame:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return fn()

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_wrapped)
    try:
        frame = future.result(timeout=timeout_seconds)
    except TimeoutError:
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        return None, SourceResult(
            source=source,
            status="unavailable",
            as_of=None,
            error=f"timed out after {timeout_seconds}s",
        )
    except Exception as exc:  # noqa: BLE001 - fail-open enrichment surface
        future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        return None, SourceResult(
            source=source,
            status="unavailable",
            as_of=None,
            error=str(exc),
        )
    executor.shutdown(wait=False, cancel_futures=True)
    if frame is None or frame.empty:
        return None, SourceResult(
            source=source,
            status="unavailable",
            as_of=None,
            error="returned no rows",
        )
    return frame, None


def _string_value(value) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def _first_present(row: pd.Series, names: tuple[str, ...]) -> str:
    for name in names:
        if name in row:
            value = _string_value(row.get(name))
            if value:
                return value
    return ""


def _find_column(frame: pd.DataFrame, names: tuple[str, ...]) -> str | None:
    for name in names:
        if name in frame.columns:
            return name
    return None


def _profile_pairs(frame: pd.DataFrame) -> dict[str, str]:
    if frame.empty:
        return {}

    item_col = _find_column(frame, ("item", "name", "项目", "字段"))
    value_col = _find_column(frame, ("value", "值", "内容"))
    if item_col and value_col:
        pairs = {}
        for _, row in frame.iterrows():
            key = _string_value(row.get(item_col))
            value = _string_value(row.get(value_col))
            if key and value:
                pairs[key] = value
        return pairs

    row = frame.iloc[0]
    return {
        str(column): _string_value(row.get(column))
        for column in frame.columns
        if _string_value(row.get(column))
    }


def _profile_value(pairs: dict[str, str], names: tuple[str, ...]) -> str:
    normalized_names = tuple(name.lower() for name in names)
    for key, value in pairs.items():
        normalized_key = key.strip().lower()
        if any(name in normalized_key for name in normalized_names):
            return value
    return ""


def _split_concepts(value: str) -> list[str]:
    if not value:
        return []
    normalized = value.replace("，", ",").replace("、", ",").replace(";", ",")
    return [part.strip() for part in normalized.split(",") if part.strip()]


def _matches_any_term(value: str, terms: list[str]) -> bool:
    lowered = value.lower()
    return any(term.lower() in lowered or lowered in term.lower() for term in terms if term)


def _truncate_text(text: str, limit: int = MAX_SOURCE_LINE_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _format_result(result: SourceResult) -> list[str]:
    if result.status == STATUS_OK:
        lines = []
        monetary_facts = []
        for index, record in enumerate(result.records):
            lines.append(
                f"- Source: {result.source}; as_of: {result.as_of or 'unknown'}; "
                f"{_truncate_text(record)}"
            )
            monetary_facts.extend(
                extract_chinese_monetary_facts(
                    record,
                    source_ref=(
                        f"{result.source}:{result.as_of or 'unknown'}:record-{index}"
                    ),
                )
            )
        if monetary_facts:
            lines.append(render_monetary_source_facts(tuple(monetary_facts)))
        return lines
    return [
        f"- Source unavailable: {result.source} "
        f"({_truncate_text(result.error or 'unknown error')})."
    ]


def _source_result_is_ok(result: SourceResult) -> bool:
    return result.status == STATUS_OK and bool(result.records)


def _section_status(results: Sequence[SourceResult]) -> str:
    ok_count = sum(1 for result in results if _source_result_is_ok(result))
    if ok_count == 0:
        return STATUS_FAILED
    if ok_count < len(results):
        return STATUS_PARTIAL
    return STATUS_OK


def _snapshot_status(sections: Sequence[SnapshotSection]) -> str:
    if not sections:
        return STATUS_FAILED
    statuses = {section.status for section in sections}
    if statuses == {STATUS_OK}:
        return STATUS_OK
    if statuses == {STATUS_FAILED}:
        return STATUS_FAILED
    return STATUS_PARTIAL


def _should_cache_snapshot(sections: Sequence[SnapshotSection]) -> bool:
    return _snapshot_status(sections) != STATUS_FAILED


def _section_source_line_limit(section_count: int) -> int:
    if section_count <= 1:
        return MAX_SOURCE_LINES
    return max(1, MAX_SOURCE_LINES // section_count)


def _format_snapshot(
    ticker: str,
    curr_date: str,
    preset: str,
    sections: Sequence[SnapshotSection],
) -> str:
    if not sections:
        return ""

    lines = [
        "## China A-share Enhancement Snapshot",
        f"Ticker: {ticker}",
        f"Analysis date: {curr_date}",
        f"Preset: {preset}",
        f"Overall status: {_snapshot_status(sections)}",
        "",
        "Use this source-labeled snapshot as supplemental China-local context.",
        "",
    ]
    section_source_limit = _section_source_line_limit(len(sections))
    for section in sections:
        lines.append(f"### {section.title}")
        lines.append(f"Section status: {section.status}")
        source_line_count = 0
        for result in section.results:
            for line in _format_result(result):
                if line.startswith(SOURCE_LINE_PREFIXES):
                    if source_line_count >= section_source_limit:
                        continue
                    source_line_count += 1
                lines.append(line)
        lines.append("")
    return "\n".join(lines).strip()


def _eastmoney_symbol(instrument) -> str:
    prefix = "SH" if instrument.exchange == "shanghai" else "SZ"
    return f"{prefix}{instrument.akshare_code}"


def _market_arg(instrument) -> str:
    return "sh" if instrument.exchange == "shanghai" else "sz"


def _individual_flow_percentages(frame: pd.DataFrame, curr_date: str) -> SourceResult:
    source = "stock_individual_fund_flow"
    end = date.fromisoformat(curr_date)
    observations = {}
    for _, row in frame.iterrows():
        parsed = _local_date_value(_first_present(row, ("date", "日期", "鏃ユ湡")))
        if parsed is None or not end - timedelta(days=7) <= parsed[1] <= end:
            continue
        fields = []
        for label, names in (
            ("pct_change", ("pct_change", "涨跌幅", "娑ㄨ穼骞�")),
            ("main_net_ratio", ("main_net_ratio", "主力净流入-净占比", "涓诲姏鍑€娴佸叆-鍑€鍗犳瘮")),
        ):
            value = _first_present(row, names).removesuffix("%")
            if re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,16})?", value):
                number = Decimal(value).normalize() or Decimal(0)
                fields.append(f"{label}={number:f}%")
        if fields:
            day = parsed[1].isoformat()
            record = "; ".join([f"date={day}", *fields])
            if day in observations and observations[day] != record:
                return SourceResult(source, "unavailable", None, error="conflicting percentage rows")
            observations[day] = record
    if not observations:
        return SourceResult(source, "unavailable", None, error="no dated percentage rows in window")
    dates = sorted(observations)[-5:]
    return SourceResult(source, "ok", dates[-1], tuple(observations[day] for day in dates))


def _collect_flow_sentiment(instrument, curr_date: str) -> list[SourceResult]:
    results: list[SourceResult] = []

    frame, error = _call_source(
        "stock_individual_fund_flow",
        lambda: ak.stock_individual_fund_flow(
            stock=instrument.akshare_code,
            market=_market_arg(instrument),
        ),
    )
    results.append(error or _individual_flow_percentages(frame, curr_date))

    end_dt = datetime.strptime(curr_date, "%Y-%m-%d")
    start = (end_dt - timedelta(days=14)).strftime("%Y%m%d")
    end = end_dt.strftime("%Y%m%d")

    frame, error = _call_source(
        "stock_lhb_detail_em",
        lambda: ak.stock_lhb_detail_em(start_date=start, end_date=end),
    )
    if error:
        results.append(error)
    else:
        code_col = _find_column(frame, ("code", "代码", "证券代码"))
        if code_col is None:
            results.append(SourceResult("stock_lhb_detail_em", "unavailable", None, error="missing code column"))
        else:
            stock_rows = frame[frame[code_col].astype(str).str.zfill(6) == instrument.akshare_code]
            records = []
            for _, row in stock_rows.head(3).iterrows():
                records.append(
                    "date={date}; reason={reason}; net_buy={net_buy}".format(
                        date=_first_present(row, ("date", "上榜日", "日期")),
                        reason=_first_present(row, ("reason", "解读", "上榜原因", "原因")),
                        net_buy=_first_present(row, ("net_buy", "龙虎榜净买额", "净买额")),
                    )
                )
            if not records:
                records = ["no Dragon-Tiger listing found in the 14-day lookback window"]
            results.append(SourceResult("stock_lhb_detail_em", "ok", curr_date, tuple(records)))

    source_name = (
        "stock_margin_detail_sse" if instrument.exchange == "shanghai" else "stock_margin_detail_szse"
    )
    margin_fn = (
        ak.stock_margin_detail_sse
        if instrument.exchange == "shanghai"
        else ak.stock_margin_detail_szse
    )
    frame, error = _call_source(source_name, lambda: margin_fn(date=end))
    if error:
        results.append(error)
    else:
        code_col = _find_column(frame, ("code", "证券代码", "标的证券代码"))
        if code_col is None:
            results.append(SourceResult(source_name, "unavailable", None, error="missing code column"))
        else:
            stock_rows = frame[frame[code_col].astype(str).str.zfill(6) == instrument.akshare_code]
            records = []
            for _, row in stock_rows.head(2).iterrows():
                records.append(
                    "financing_balance={fin}; securities_lending_balance={lend}".format(
                        fin=_first_present(
                            row,
                            ("financing_balance", "融资余额", "铻嶈祫浣欓", "融资余额(元)", "铻嶈祫浣欓(鍏�"),
                        ),
                        lend=_first_present(
                            row,
                            (
                                "securities_lending_balance",
                                "融券余额",
                                "铻嶅埜浣欓",
                                "融券余额(元)",
                                "铻嶅埜浣欓(鍏�",
                            ),
                        ),
                    )
                )
            if not records:
                records = ["no margin detail row found for this stock on the requested date"]
            results.append(SourceResult(source_name, "ok", curr_date, tuple(records)))

    em_symbol = _eastmoney_symbol(instrument)
    frame, error = _call_source(
        "stock_hot_rank_latest_em",
        lambda: ak.stock_hot_rank_latest_em(symbol=em_symbol),
    )
    if error:
        results.append(error)
    else:
        row = frame.iloc[0]
        rank = _first_present(row, ("rank", "排名", "当前排名", "鎺掑悕", "褰撳墠鎺掑悕"))
        results.append(SourceResult("stock_hot_rank_latest_em", "ok", curr_date, (f"rank={rank or 'unknown'}",)))

    frame, error = _call_source(
        "stock_hot_keyword_em",
        lambda: ak.stock_hot_keyword_em(symbol=em_symbol),
    )
    if error:
        results.append(error)
    else:
        keyword_col = _find_column(frame, ("title", "关键词", "概念名称", "鍏抽敭璇�", "姒傚康鍚嶇О"))
        values = []
        if keyword_col is not None:
            values = [_string_value(v) for v in frame[keyword_col].head(5).tolist()]
            values = [value for value in values if value]
        results.append(
            SourceResult(
                "stock_hot_keyword_em",
                "ok",
                curr_date,
                (f"top_keywords={', '.join(values) if values else 'none'}",),
            )
        )

    return results


def _announcement_window(curr_date: str) -> tuple[datetime, datetime]:
    if not isinstance(curr_date, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", curr_date) is None:
        raise ValueError("invalid announcement analysis date")
    try:
        end = datetime.strptime(curr_date, "%Y-%m-%d")
        return end - timedelta(days=90), end
    except (ValueError, OverflowError):
        raise ValueError("invalid announcement analysis date") from None


def _local_date_value(value) -> tuple[str, date] | None:
    # The installed SDK renders Shanghai-local timestamps as naive strings.
    # Preserve date/date-time compatibility without guessing offsets or epochs.
    if isinstance(value, datetime):
        if pd.isna(value) or value.tzinfo is not None or value.microsecond or getattr(value, "nanosecond", 0):
            return None
        text = value.isoformat(sep=" ")
    elif isinstance(value, date):
        text = value.isoformat()
    elif isinstance(value, str):
        text = value
    else:
        return None
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2}:[0-9]{2})?", text) is None:
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d" if len(text) == 10 else "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return text, parsed.date()


def _announcement_values(row: pd.Series, columns: tuple[str, ...]):
    for column in columns:
        if column not in row:
            continue
        value = row[column]
        if (value is None or value is pd.NA or value is pd.NaT
                or (isinstance(value, str) and value == "")
                or (isinstance(value, float) and math.isnan(value))):
            continue
        yield value


def _announcement_row_date(row: pd.Series, columns: tuple[str, ...]) -> tuple[str, date] | None:
    selected = None
    for value in _announcement_values(row, columns):
        parsed = _local_date_value(value)
        if parsed is None or (selected is not None and parsed[1] != selected[1]):
            return None
        if selected is None:
            selected = parsed
    return selected


def _cninfo_row_date(row: pd.Series) -> tuple[str, date] | None:
    return _announcement_row_date(
        row, ("公告时间", "date", "公告日期", "披露日期", "鍏憡鏃ユ湡", "鎶湶鏃ユ湡")
    )


def _notice_text(row: pd.Series, columns: tuple[str, ...]) -> str:
    selected = ""
    for value in _announcement_values(row, columns):
        if not isinstance(value, str) or not value.replace("\u3000", " ").isprintable():
            return ""
        if selected and selected != value:
            return ""
        selected = value
    return selected


def _collect_announcements(instrument, curr_date: str) -> list[SourceResult]:
    begin_dt, end_dt = _announcement_window(curr_date)
    begin = begin_dt.strftime("%Y%m%d")
    end = end_dt.strftime("%Y%m%d")
    results: list[SourceResult] = []

    frame, error = _call_source(
        "stock_individual_notice_report",
        lambda: ak.stock_individual_notice_report(
            security=instrument.akshare_code,
            symbol="全部",
            begin_date=begin,
            end_date=end,
        ),
    )
    if error:
        results.append(error)
    else:
        important = (
            "业绩",
            "分红",
            "回购",
            "减持",
            "质押",
            "重组",
            "诉讼",
            "关联交易",
            "合同",
            "公告",
            "earnings",
            "dividend",
            "buyback",
            "stake reduction",
            "pledge",
            "restructuring",
            "litigation",
            "related party",
            "contract",
            "announcement",
        )
        records = []
        rejected = False
        for _, row in frame.head(20).iterrows():
            code = _notice_text(row, ("代码", "code", "证券代码", "股票代码", "stock_code"))
            title = _notice_text(row, ("title", "公告标题", "标题", "鍏憡鏍囬", "鏍囬")).strip()
            published = _announcement_row_date(
                row, ("date", "公告时间", "公告日期", "披露日期", "鍏憡鏃堕棿", "鍏憡鏃ユ湡", "鎶湶鏃ユ湡")
            )
            if (
                code != instrument.akshare_code
                or not re.fullmatch(r"[0-9]{6}", code)
                or not any(char.isalnum() for char in title)
                or title.casefold() in {
                    "nan", "nat", "none", "null", "na", "n/a", "<na>", "unknown", "未知", "无", "暂无", "暂无数据",
                }
                or published is None
                or not begin_dt.date() <= published[1] <= end_dt.date()
            ):
                rejected = True
                continue
            if any(token in title for token in important):
                records.append(f"date={published[0]}; title={title}")
            if len(records) >= 8:
                break
        if not records and rejected:
            results.append(SourceResult(
                "stock_individual_notice_report", "unavailable", None,
                error="cannot establish announcement coverage in the requested window",
            ))
        else:
            if not records:
                records = ["no high-priority company announcements found in the lookback window"]
            results.append(SourceResult("stock_individual_notice_report", "ok", curr_date, tuple(records)))

    frame, error = _call_source(
        "stock_zh_a_disclosure_report_cninfo",
        lambda: ak.stock_zh_a_disclosure_report_cninfo(
            symbol=instrument.akshare_code,
            market="沪深京",
            keyword="",
            category="",
            start_date=begin,
            end_date=end,
        ),
    )
    if error:
        results.append(error)
    else:
        records = []
        for _, row in frame.head(5).iterrows():
            published = _cninfo_row_date(row)
            if published is None or not begin_dt.date() <= published[1] <= end_dt.date():
                continue
            records.append(
                "date={date}; title={title}".format(
                    date=published[0],
                    title=_first_present(row, ("title", "公告标题", "标题", "鍏憡鏍囬", "鏍囬")),
                )
            )
        if not records:
            results.append(SourceResult(
                "stock_zh_a_disclosure_report_cninfo", "unavailable", None,
                error="no valid dated disclosures in the requested window",
            ))
        else:
            results.append(SourceResult("stock_zh_a_disclosure_report_cninfo", "ok", curr_date, tuple(records)))

    return results


def _sector_metric(row: pd.Series, names: tuple[str, ...]) -> str:
    value = _first_present(row, names)
    return "" if value.casefold() in {"unknown", "nan", "-", "--"} else value


def _fetch_today_sector_flow(curr_date: str) -> pd.DataFrame:
    # Check inside the source worker in case dispatch straddles Shanghai midnight.
    if curr_date != datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat():
        raise ValueError("today-only sector data")
    return ak.stock_sector_fund_flow_rank(indicator="今日")


_NO_SECTOR_TERMS = SourceResult(
    "stock_sector_fund_flow_rank", "unavailable", None,
    error="no ticker-specific industry/concept fields available to filter sector fund flow",
)


def _sector_flow_result(frame: pd.DataFrame, terms: list[str], curr_date: str) -> SourceResult:
    source = "stock_sector_fund_flow_rank"
    # Recheck after I/O. This endpoint has no observation date, even with alias columns.
    if curr_date != datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat():
        return SourceResult(source, "unavailable", None, error="today-only sector data")
    if not terms:
        return _NO_SECTOR_TERMS

    records = []
    matched = False
    for _, row in frame.head(30).iterrows():
        sector = _first_present(row, ("sector", "名称", "板块名称", "鍚嶇О", "鏉垮潡鍚嶇О"))
        if not sector or not _matches_any_term(sector, terms):
            continue
        matched = True
        pct = _sector_metric(row, ("pct_change", "今日涨跌幅", "涨跌幅", "娑ㄨ穼骞�"))
        net = _sector_metric(
            row,
            ("net_inflow", "今日主力净流入-净额", "主力净流入-净额", "净流入",
             "涓诲姏鍑€娴佸叆-鍑€棰�", "鍑€娴佸叆"),
        )
        if not pct and not net:
            continue
        records.append(
            f"sector={sector}; pct_change={pct or 'unknown'}; net_inflow={net or 'unknown'}"
        )
        if len(records) >= 3:
            break
    if not matched:
        records.append("no sector fund-flow row matched ticker industry/concepts: " + ", ".join(terms[:5]))
    if not records:
        return SourceResult(source, "unavailable", None, error="matched sector missing both metrics")
    return SourceResult(source, "ok", curr_date, tuple(records))


@dataclass
class _IndustryClock:
    day: str
    latest: datetime | None = None
    valid: bool = True

    def check(self) -> bool:
        if not self.valid:
            return False
        try:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
        except KeyError:
            self.valid = False
            return False
        if now.date().isoformat() != self.day or (self.latest is not None and now < self.latest):
            self.valid = False
            return False
        self.latest = now
        return True


def _industry_digest(path: Path, payload: str) -> str:
    # Bind the entire envelope to the versioned cache key. Not authentication.
    return hashlib.sha256(f"{path.name}\0{payload}".encode()).hexdigest()


def _industry_cached(path: Path, raw: str, clock: _IndustryClock) -> str | None:
    digest, _, payload = raw.partition("\n")
    if digest != _industry_digest(path, payload):
        return None
    try:
        data = json.loads(payload)
        if not isinstance(data, list) or len(data) != 3:
            return None
        stamp, text, fallback = data
        if not isinstance(text, str) or not isinstance(fallback, str) or not fallback:
            return None
        if stamp is None:
            return fallback
        observed = datetime.fromisoformat(stamp)
        if observed.utcoffset() != timedelta(hours=8) or observed.date().isoformat() != clock.day:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    if not clock.check() or observed > clock.latest:
        return fallback
    if clock.latest - observed > timedelta(seconds=CACHE_TTL_SECONDS):
        return None
    return text


def _industry_term(value: str) -> bool:
    return (
        value.replace("\u3000", " ").isprintable()
        and any(c.isalnum() for c in value)
        and value.casefold() not in {
            "nan", "nat", "none", "null", "na", "n/a", "<na>", "unknown", "未知", "无", "暂无", "暂无数据",
        }
    )


def _headline_field(row: pd.Series, names: tuple[str, ...]) -> str | None:
    for value in _announcement_values(row, names):
        if not isinstance(value, str) or not value.replace("\u3000", " ").isprintable():
            return None
        if value.strip():
            return value.strip()
    return ""


def _headline_time(value, observed: datetime) -> str | None:
    # This feed has no proven default timezone. Never localize a naive value.
    if not isinstance(value, str) or value.endswith("-00:00") or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
        r"(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))", value,
    ):
        return None
    try:
        local = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(observed.tzinfo)
    except (ValueError, OverflowError):
        return None
    return local.isoformat() if local.date() == observed.date() and local <= observed else None


def _industry_unavailable() -> list[SourceResult]:
    return [
        SourceResult("stock_individual_info_em", "unavailable", None, error="today-only profile"),
        SourceResult("stock_sector_fund_flow_rank", "unavailable", None, error="today-only sector data"),
        SourceResult("stock_info_global_em", "unavailable", None, error="today-only headlines"),
    ]


def _collect_industry_policy(
    instrument, curr_date: str, *, clock: _IndustryClock | None = None,
) -> list[SourceResult]:
    clock = clock or _IndustryClock(curr_date)

    def call_today(source, fn):
        def guarded():
            if not clock.check():
                raise ValueError("today-only industry data")
            return fn()

        return _call_source(source, guarded)

    if not clock.check():
        return _industry_unavailable()
    results: list[SourceResult] = []
    profile_terms: list[str] = []

    frame, error = call_today(
        "stock_individual_info_em",
        lambda: ak.stock_individual_info_em(symbol=instrument.akshare_code),
    )
    if not clock.check():
        return _industry_unavailable()
    if error:
        results.append(error)
    else:
        pairs = _profile_pairs(frame)
        industry = _profile_value(
            pairs,
            ("industry", "sector", "行业", "所属行业", "板块", "所属板块"),
        )
        concepts = _split_concepts(
            _profile_value(
                pairs,
                ("concept", "concepts", "概念", "所属概念", "概念板块"),
            )
        )
        had_terms = bool(industry or concepts)
        industry = industry if _industry_term(industry) else ""
        concepts = [value for value in concepts if _industry_term(value)]
        profile_terms = [term for term in [industry, *concepts] if term]
        records = []
        if industry:
            records.append(f"stock_code={instrument.akshare_code}; industry={industry}")
        if concepts:
            records.append(
                f"stock_code={instrument.akshare_code}; concepts={', '.join(concepts[:5])}"
            )
        if records:
            results.append(SourceResult("stock_individual_info_em", "ok", curr_date, tuple(records)))
        else:
            reason = "no usable industry/concept terms" if had_terms else "no industry/concept fields returned"
            results.append(SourceResult(
                "stock_individual_info_em", "unavailable", None,
                error=f"stock_code={instrument.akshare_code}; {reason}",
            ))

    if not profile_terms:
        if not clock.check():
            return _industry_unavailable()
        results.append(_NO_SECTOR_TERMS)
        results.append(SourceResult("stock_info_global_em", "unavailable", None, error="no industry/concept terms"))
        return results

    frame, error = call_today(
        "stock_sector_fund_flow_rank",
        lambda: _fetch_today_sector_flow(curr_date),
    )
    if not clock.check():
        return _industry_unavailable()
    if error:
        results.append(error)
    else:
        results.append(_sector_flow_result(frame, profile_terms, curr_date))

    source = "stock_info_global_em"
    if not clock.check():
        return _industry_unavailable()
    observed = clock.latest
    frame, error = call_today(source, lambda: ak.stock_info_global_em())
    if not clock.check():
        return _industry_unavailable()
    if error:
        results.append(error)
    else:
        records = []
        for _, row in frame.head(30).iterrows():
            stamp = _headline_time(row.get("发布时间"), observed)
            if not stamp:
                continue
            title = _headline_field(row, ("title", "标题", "新闻标题", "鏍囬", "鏂伴椈鏍囬"))
            if not title or not _industry_term(title) or not any(term.lower() in title.lower() for term in profile_terms):
                continue
            outlet = _headline_field(row, ("source", "来源", "文章来源", "鏉ユ簮", "鏂囩珷鏉ユ簮"))
            if outlet is None or (outlet and not _industry_term(outlet)):
                continue
            records.append(f"industry keyword match; published_at={stamp}; title={title}; source={outlet}")
            if len(records) >= 3:
                break
        if records:
            results.append(SourceResult(source, "ok", curr_date, tuple(records)))
        else:
            results.append(SourceResult(source, "unavailable", None, error="no dated industry match"))

    return results


def _categories_for_preset(preset: str) -> set[str]:
    return set(PRESET_CATEGORIES.get(preset, set()))


def get_china_a_enhancements_for_categories(
    ticker: str,
    curr_date: str,
    preset: str,
    categories: set[str],
) -> str:
    instrument = resolve_china_a_symbol(ticker)
    if instrument is None:
        return ""

    allowed = _categories_for_preset(preset) & set(categories)
    if not allowed:
        return ""

    if CATEGORY_ANNOUNCEMENTS in allowed:
        _announcement_window(curr_date)
    clock = _IndustryClock(curr_date) if CATEGORY_INDUSTRY_POLICY in allowed else None
    today = clock.check() if clock else False
    cache_path = _cache_path(ticker, curr_date, preset, allowed, industry_today=today)
    cached = _read_cache(cache_path, clock=clock) if clock else _read_cache(cache_path)
    if cached is not None:
        if clock is None:
            return cached
        projection = _industry_cached(cache_path, cached, clock)
        if projection is not None:
            return projection

    sections: list[SnapshotSection] = []

    def add_section(title: str, results: list[SourceResult]) -> None:
        sections.append(
            SnapshotSection(
                title=title,
                results=tuple(results),
                status=_section_status(results),
            )
        )

    if CATEGORY_FLOW_SENTIMENT in allowed:
        add_section("Fund flow and trading activity", _collect_flow_sentiment(instrument, curr_date))
    if CATEGORY_ANNOUNCEMENTS in allowed:
        add_section("Announcements and disclosures", _collect_announcements(instrument, curr_date))
    if clock is not None:
        title = "Industry, sector, and keyword-matched headlines"
        add_section(title, _collect_industry_policy(instrument, curr_date, clock=clock))

    def render() -> str:
        return _format_snapshot(instrument.yahoo_symbol, curr_date, preset, sections)

    text = render()
    cacheable = bool(text) and _should_cache_snapshot(sections)
    if clock is None:
        if cacheable:
            _write_cache(cache_path, text)
        return text

    # Industry is last. Render the other sections unchanged, without fetching again.
    fallback = text
    if today:
        clock.check()
        sections.pop()
        add_section(title, _industry_unavailable())
        fallback = render()
        if not clock.check():
            return fallback
    if cacheable:
        stamp = clock.latest.isoformat() if today else None
        payload = json.dumps([stamp, text if today else "", fallback], ensure_ascii=False)
        _write_cache(cache_path, _industry_digest(cache_path, payload) + "\n" + payload)
    return text if today and clock.check() else fallback


def get_china_a_enhancements(ticker: str, curr_date: str, preset: str) -> str:
    return get_china_a_enhancements_for_categories(
        ticker=ticker,
        curr_date=curr_date,
        preset=preset,
        categories=_categories_for_preset(preset),
    )
