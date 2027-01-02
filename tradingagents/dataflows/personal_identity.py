"""Read-only personal stock_basic evidence shared by preparation and CURRENT."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from cli import _personal_local
from tradingagents.dataflows import bank_identity_snapshot as ids


def now():
    return datetime.now(timezone.utc)


class IdentityProjection(NamedTuple):
    path: Path
    digest: str
    document: bytes
    row: dict
    observation: dict

    @property
    def pin(self):
        return _personal_local.local_path(self.path.with_name(self.digest + ".registry.json"))

    def verified(self):
        pin = self.pin
        if not pin.is_file() or ids.read_bound(pin, self.digest, maximum=16384) != self.document:
            raise _personal_local.PreparationError("personal_identity_pin_missing")
        return pin, self.digest, self.row, self.observation


class PersonalIdentity:
    def __init__(self, store, ticker):
        self.ticker = ticker
        self.query = ids.exact_query(ticker)
        self.path = _personal_local.local_path(Path(store) / "identity" / (ticker + ".json"))

    def project(self, response, stamp):
        obs = ids.parse_exact_response(response, self.query, stamp, equity=True)
        row = ids._rows(obs["partition"])[0]
        source = _personal_local.digest_bytes(ids.json_bytes(obs))
        registry = {
            "schema_version": "1.0",
            "registry_id": "personal-equity:" + source,
            "rows": [
                {
                    "canonical_symbol": self.ticker,
                    "venue": "XSHG" if row["exchange"] == "SSE" else "XSHE",
                    "instrument_kind": "equity",
                    "currency": "CNY",
                    "provenance": {
                        "provider": "Tushare CURRENT stock_basic",
                        "source_ref": "stock-basic:" + source,
                        "retrieved_at": ids.utc_text(stamp),
                    },
                }
            ],
        }
        document = ids.json_bytes(registry)
        digest = _personal_local.digest_bytes(document)
        return IdentityProjection(self.path, digest, document, row, obs)

    def read(self, instant):
        if not self.path.exists():
            return None
        record = ids.decode_json(ids.read_bound(self.path, maximum=ids.MAX_RESPONSE_BYTES))
        stamp = ids.instant(record["observed"])
        if stamp > instant or _personal_local.digest_bytes(ids.json_bytes(record["response"])) != record["digest"]:
            raise _personal_local.PreparationError("personal_identity_unverified")
        if instant - stamp >= timedelta(days=1):
            return None
        return self.project(record["response"], stamp)


def personal_statement_revision(identity, store, *, instant=None):
    """Bind the personal raw cache to verified content, keeping time in the evidence."""
    if instant is None:
        instant = now()
    projection = PersonalIdentity(store, identity.symbol).read(instant)
    if projection is None:
        raise _personal_local.PreparationError("personal_statement_identity_unverified")
    _, digest, row, obs = projection.verified()
    proof = identity.provenance
    if (
        proof is None
        or proof.artifact_sha256 != digest
        or proof.provider != "Tushare CURRENT stock_basic"
        or proof.source_ref != "stock-basic:" + _personal_local.digest_bytes(ids.json_bytes(obs))
        or proof.retrieved_at != obs["partition"]["checked_at"]
        or identity.venue != {"SSE": "XSHG", "SZSE": "XSHE"}[row["exchange"]]
        or identity.instrument_kind.value != "equity"
        or identity.currency != row["curr_type"]
    ):
        raise _personal_local.PreparationError("personal_statement_identity_unverified")
    material = {"query": obs["query"], "row": row, "provider": proof.provider}
    return "personal-stock-basic-v1:" + _personal_local.digest_bytes(ids.json_bytes(material))
