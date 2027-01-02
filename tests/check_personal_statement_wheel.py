"""Copy only this probe to an empty offline work directory outside the checkout.

From there run python -I -S -B check_personal_statement_wheel.py SITE_PACKAGES
with a fresh, non-editable wheel install and its dependencies in SITE_PACKAGES.
"""

import os
import sys
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path


def main():
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and __debug__):
        raise RuntimeError("requires -I -S -B without optimization")
    store = Path.cwd()
    site = Path(sys.argv[1]).resolve(strict=True)
    assert set(store.iterdir()) == {Path(__file__).resolve()}
    assert not (site / "pyproject.toml").exists()
    sys.path.append(str(site))  # No .pth processing or checkout on sys.path.
    os.environ.update(PYTHON_DOTENV_DISABLED="1", TRADINGAGENTS_PROJECT_ROOT=str(store))
    files = {item.as_posix() for item in distribution("tradingagents").files}
    assert not any(name.startswith("scripts/") for name in files)
    assert find_spec("scripts") is None

    from cli import _personal_local
    from tradingagents.budget_readiness import _financial_identity
    from tradingagents.dataflows import (
        bank_identity_snapshot as ids,
        current_tushare_statements as current,
        personal_identity,
    )

    for module in (_personal_local, personal_identity, current):
        relative = module.__name__.replace(".", "/") + ".py"
        assert relative in files and Path(module.__file__).resolve() == site / relative

    ticker = "600895.SS"
    stamp = datetime.now(timezone.utc)
    row = ["600895.SH", "600895", "样本", "制造", "主板", "SSE", "CNY", "L", "20100101", ""]
    response = {"code": 0, "data": {"fields": list(ids.FIELDS), "items": [row], "has_more": False}}
    source = personal_identity.PersonalIdentity(store, ticker)
    record = {
        "observed": ids.utc_text(stamp),
        "response": response,
        "digest": sha256(ids.json_bytes(response)).hexdigest(),
    }
    projection = source.project(response, stamp)
    source.path.parent.mkdir()
    source.path.write_bytes(ids.json_bytes(record))
    projection.pin.write_bytes(projection.document)
    config = {
        "instrument_identity_registry_path": str(projection.pin),
        "instrument_identity_registry_sha256": projection.digest,
    }
    identity = _financial_identity(config, ticker, None)
    revision = current.statement_identity_revision(identity, store)
    assert revision == (
        "personal-stock-basic-v1:2afe3b4be574da93da713c6f281db4628a0f2b46948cb5366f498fd353c9084c"
    )
    scope = current.StatementCacheScope(
        "synthetic", revision, current.TOOL_ENDPOINTS["get_balance_sheet"],
        sha256(b"https://api.waditu.com/dataapi").hexdigest(), current.NORMALIZER_VERSION,
    )
    assert scope.key == "8950131f9047d05210ce23ca61d13de13e2af45f08816fd44fd8db39402a2049"
    assert source.path.read_bytes() == ids.json_bytes(record)
    assert projection.pin.read_bytes() == projection.document


if __name__ == "__main__":
    main()
