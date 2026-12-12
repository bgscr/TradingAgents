"""Run the unchanged public PowerShell scripts against a transport-free synthetic latest worker."""

import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).absolute().parents[1]
P = runpy.run_path(str(ROOT / "scripts/propose_ordinary_latest_recipe.py"))
H = P["H"]
DAY = "2026-11-26"
DAILY = "https://api.waditu.com/dataapi/daily"


def write(root, name, data):
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def historical_recipe(folder):
    raw = H["git"](ROOT, ["cat-file", "blob", H["RELEASE"] + ":" + H["LOCK"]])
    write(folder, H["LOCK"], raw)
    return H["recipe"](folder)


def reviewed_bytes(data, expected):
    lf = data.replace(b"\r\n", b"\n")
    chosen = next((b for b in (data, lf, lf.replace(b"\n", b"\r\n")) if H["sha"](b) == expected), None)
    H["require"](chosen is not None, "unreviewed_parent_bytes")
    return chosen


def historical_proposal(folder):
    """Run the real proposal against the digest-checked public parent, never live-tree inputs."""
    release = H["RELEASE"]
    pins = H["public"](historical_recipe(folder))
    names = sorted(pins)
    query = "".join(f"{release}:{name}\n" for name in names).encode("ascii")
    stream = io.BytesIO(H["git"](ROOT, ["cat-file", "--batch"], query))
    for name in names:
        header = stream.readline().split()
        H["require"](len(header) == 3 and header[1] == b"blob", "missing_reviewed_blob")
        data = stream.read(int(header[2]))
        H["require"](stream.read(1) == b"\n", "invalid_batch")
        write(folder, name, reviewed_bytes(data, pins[name]))
    H["require"](not stream.read(1), "invalid_batch")

    # The added helper did not exist in the parent release. Its own review pins both source and bytes.
    review = runpy.run_path(str(ROOT / "scripts/export_latest_source_review.py"))
    helper = P["NEW_HELPER"]
    data = H["git"](ROOT, ["cat-file", "blob", review["REVISION"] + ":" + helper])
    H["require"](H["sha"](data) == review["HELPER_SHA"], "unreviewed_proposal_helper")
    write(folder, helper, data)
    with patch.dict(P["proposal"].__globals__, ROOT=folder):
        return P["proposal"](), P["added_sources"]()


def document(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def fixture_close():
    observed = DAY + "T16:05:01+08:00"
    fields = ["ts_code", "trade_date", "close"]
    body = {
        "code": 0,
        "msg": "",
        "data": {"fields": fields, "items": [["601328.SH", "20261126", 4.0]]},
    }
    raw = H["sha"](document(body))
    receipt = {
        "status": "observed_daily_close",
        "http_status": 200,
        "source": DAILY,
        "response_sha256": raw,
        "scope": "auction_close_price",
        "ticker": "601328.SH",
        "trading_date": DAY,
        "published_at": None,
        "observed_at": observed,
        "first_observed_at": observed,
        "close": 4.0,
    }
    reservation = {
        "method": "POST",
        "url": DAILY,
        "fields": fields,
        "reserved": 1,
        "params": {
            "ts_code": "601328.SH",
            "trade_date": "20261126",
            "ts_type_name": "https://api.waditu.com/dataapi",
        },
        "started_at": DAY + "T16:05:00+08:00",
    }
    contract = {
        "adapter": "tushare-daily-close-v1",
        "source": DAILY,
        "scope": "auction_close_price",
    }
    originals = {H["sha"](document(v)): document(v) for v in (body, receipt, reservation, contract)}
    row = {
        "trading_date": DAY,
        "raw_sha256": raw,
        "observed_at": observed,
        "published_at": None,
        "reservation_sha256": H["sha"](document(reservation)),
        "receipt_sha256": H["sha"](document(receipt)),
    }
    projection = document(
        {
            "ticker": "601328.SS",
            "source": DAILY,
            "contract_sha256": H["sha"](document(contract)),
            "rows": [row],
        }
    )
    return projection, originals


class ProposalContract(unittest.TestCase):
    def test_old_recipe_and_runtime_are_preserved_and_public_changes_are_exact(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            candidate, additions = historical_proposal(parent)
            old = H["recipe"](parent)
        old_public = H["public"](old)
        self.assertEqual(candidate["status"], "unapproved")
        self.assertEqual(
            set(old_public) | set(additions), set(candidate["public_project"])
        )
        self.assertEqual(len(old_public), 301)
        self.assertEqual(
            {n for n in old_public if old_public[n] != candidate["public_project"][n]}, P["CHANGED"]
        )
        self.assertEqual(candidate["target_runtime"], old["runtime"])
        self.assertEqual(
            candidate["explicit_historical_replay"]["paths"], old["local_evidence"]["paths"]
        )
        self.assertEqual(
            candidate["explicit_historical_replay"]["requires_parent_recipe"], H["PIN"]
        )

    def test_wrong_date_unreviewed_digest_and_other_source_do_not_propose_bindings(self):
        projection, _ = fixture_close()
        for ticker, day, raw, digest, reason in (
            ("601328.SS", DAY, projection, "0" * 64, "projection_digest_mismatch"),
            ("601328.SS", "2026-11-25", projection, H["sha"](projection), "wrong_close_date"),
            ("000001.SZ", DAY, projection, H["sha"](projection), "wrong_close_source"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                P["proposed_close_bindings"](ticker, day, raw, digest)


def reviewed_powershell(expected):
    executable = shutil.which("pwsh.exe")
    if not executable:
        raise ValueError("reviewed_powershell_required: pwsh.exe not found")
    try:
        actual = H["sha"](Path(executable).read_bytes())
    except OSError:
        raise ValueError("reviewed_powershell_required: cannot read pwsh.exe") from None
    if actual != expected:
        raise ValueError(
            f"reviewed_powershell_required: pwsh.exe SHA-256 mismatch (expected {expected}, actual {actual})"
        )
    return executable


class PowerShellPrerequisite(unittest.TestCase):
    def test_missing_or_unreadable_executable_is_not_a_hash_mismatch(self):
        with patch.object(shutil, "which", return_value=None), self.assertRaisesRegex(
            ValueError, "^reviewed_powershell_required: pwsh.exe not found$"
        ):
            reviewed_powershell("0" * 64)
        with (
            patch.object(shutil, "which", return_value="private-path"),
            patch.object(Path, "read_bytes", side_effect=PermissionError("private-path")),
            self.assertRaisesRegex(ValueError, "^reviewed_powershell_required: cannot read pwsh.exe$"),
        ):
            reviewed_powershell("0" * 64)

    def test_only_an_exact_executable_digest_passes(self):
        expected = H["sha"](b"reviewed")
        actual = H["sha"](b"different")
        with (
            patch.object(shutil, "which", return_value="fixture") as which,
            patch.object(Path, "read_bytes", side_effect=[b"different", b"reviewed"]),
        ):
            with self.assertRaises(ValueError) as error:
                reviewed_powershell(expected)
            self.assertEqual(
                str(error.exception),
                f"reviewed_powershell_required: pwsh.exe SHA-256 mismatch (expected {expected}, actual {actual})",
            )
            which.assert_called_once_with("pwsh.exe")
            self.assertEqual(reviewed_powershell(expected), "fixture")


@unittest.skipUnless(os.name == "nt", "requires the reviewed Windows Git reader")
class PublicEntryContracts(unittest.TestCase):
    """Exercise the pinned Python contracts without provisioning the PowerShell launcher."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.site = Path(temp.name)
        self.recipe = historical_recipe(self.site)
        self.pins = H["public"](self.recipe)

    def member(self, name):
        H["require"](name in self.pins, "public_parent_member_required")
        data = H["git"](ROOT, ["cat-file", "blob", H["RELEASE"] + ":" + name])
        return reviewed_bytes(data, self.pins[name])

    def entry(self):
        script = "scripts/analyze_mainland_bounded.py"
        return runpy.run_path(str(write(self.site, script, self.member(script))))

    def test_unmatched_file_on_disk_is_rejected_by_the_reviewed_policy(self):
        policy = json.loads(self.member("config/ordinary-full-pair-policy.json"))
        expected = policy["executable_sha256"]
        marker = write(self.site, "not-an-executable.bin", b"synthetic unmatched file")
        actual = H["sha"](marker.read_bytes())
        self.assertNotEqual(actual, expected)
        with patch.object(shutil, "which", return_value=str(marker)), self.assertRaises(ValueError) as error:
            reviewed_powershell(expected)
        self.assertEqual(
            str(error.exception),
            f"reviewed_powershell_required: pwsh.exe SHA-256 mismatch (expected {expected}, actual {actual})",
        )

    def test_proposal_contract_is_refused_before_reading_deployment(self):
        proposal = P["describe_proposal"](self.recipe, self.pins, {}, {})
        self.assertEqual(proposal["status"], "unapproved")
        with self.assertRaisesRegex(RuntimeError, "release_contract"):
            self.entry()["verify_release"](proposal, source=self.site)

    def test_research_activation_requires_the_exact_reviewed_intake_postimage(self):
        verify = self.entry()["research_policy"]
        key = P["ACTIVATION"]
        before = self.member(key)
        after = P["proposed_source"](key, before, self.pins[key])
        policy = write(self.site, key, before)
        pins = dict(self.pins)
        intake = P["INTAKE"]
        proposed = P["proposed_source"](intake, self.member(intake), pins[intake])
        pins[intake] = H["sha"](proposed)
        self.assertEqual(pins[intake], P["INTAKE_AFTER"])

        def index():
            return {
                "files": [{"root": "project", "relative": n, "sha256": v} for n, v in pins.items()]
            }

        with self.assertRaisesRegex(RuntimeError, "research_activation_unbound"):
            verify(index())
        policy.write_bytes(after)
        with self.assertRaisesRegex(RuntimeError, "research_activation_changed"):
            verify(index())
        pins[key] = H["sha"](after)
        accepted = verify(index())
        self.assertEqual(accepted["mode"], "portfolio-research-v3")
        self.assertEqual(accepted["budget"], [60, 3, 1200])
        self.assertIs(accepted["search_enabled"], False)
        self.assertEqual(accepted["sources"][intake], pins[intake])

@unittest.skipUnless(
    os.name == "nt", "requires reviewed Windows PowerShell 7 and a local project runtime"
)
class LatestRecipe(unittest.TestCase):
    @classmethod
    def historical_inputs(cls, key):
        pins = H["public"](H["recipe"](cls.parent))
        H["require"](key in pins, "public_parent_member_required")
        return pins, H["R"]["small_file"](cls.parent / key, 500000)

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="latest recipe lab ")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.public = cls.root / "public"
        cls.prepare_public()
        cls.station = cls.root / "independent fixture inputs"
        policy = json.loads((cls.public / "config/ordinary-full-pair-policy.json").read_bytes())
        cls.pwsh = reviewed_powershell(policy["executable_sha256"])
        cls.deps = Path(sys.executable).absolute().parents[1] / "Lib/site-packages"
        cls.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP")}
        cls.env.update(POWERSHELL_TELEMETRY_OPTOUT="1", DOTNET_CLI_TELEMETRY_OPTOUT="1")
        cls.projection, cls.originals = fixture_close()
        cls.close_pins = P["proposed_close_bindings"](
            "601328.SS", DAY, cls.projection, H["sha"](cls.projection)
        )
        cls.review_key = "config/full_evidence/XSHG/601328.SS/latest-target-review.json"
        write(cls.root, "SYNTHETIC-ONLY", b"no authority\n")

    @classmethod
    def prepare_public(cls):
        cls.parent = cls.root / "public parent"
        cls.draft, additions = historical_proposal(cls.parent)
        cls.pins = cls.draft["public_project"]
        for name, digest in cls.pins.items():
            if name in additions:
                data = additions[name]
            else:
                data = H["R"]["small_file"](cls.parent / name, 32_000_000)
                if name in P["CHANGED"]:
                    if name == "scripts/full_calendar_cache.py":
                        write(cls.root / "frozen control", name, data)
                    data = P["proposed_source"](name, data, cls.draft["proposed_changes"][name]["before"])
            H["require"](H["sha"](data) == digest, "unreviewed_proposal_postimage")
            write(cls.public, name, data)

    def setUp(self):
        self.site = self.root / self._testMethodName
        for n in (
            "start_tradingagents.ps1",
            "scripts/Start-MainlandAnalysis.ps1",
            "scripts/full_date_evidence.py",
        ):
            write(self.site, n, (self.public / n).read_bytes())
        venv.EnvBuilder(with_pip=False).create(self.site / ".venv")
        for role, name in (
            ("seed", "seed.py"),
            ("reader", "scripts/full_calendar_cache.py"),
            ("entry", "scripts/analyze_mainland_bounded.py"),
        ):
            if role == "reader" and self._testMethodName == "test_frozen_reader_import_control":
                role = "reader_parent_control"
            args = tuple(str(p) for p in (self.site, self.public, self.deps, self.station)) + (
                role,
            )
            lab = str(ROOT / "tests/ordinary_latest_recipe_fixture.py")
            write(
                self.site,
                name,
                f"import runpy\nraise SystemExit(runpy.run_path({lab!r})['worker'](*{args!r}))\n".encode(),
            )
        for n, digest in self.close_pins.items():
            write(self.site, n, self.originals.get(digest, self.projection))

    def seed(self, venue="SSE"):
        command = [sys.executable, "-I", "-S", "-B", str(self.site / "seed.py"), venue]
        p = subprocess.run(command, cwd=self.site, env=self.env, capture_output=True, timeout=45)
        self.assertEqual(p.returncode, 0, p.stderr.decode(errors="replace")[-1400:])
        row = json.loads(self.projection)["rows"][0]
        claim = {
            "contract": "ordinary-latest-target-review-v1",
            "purpose": "current_retrospective_selection",
            "projection_sha256": H["sha"](self.projection),
            "contract_sha256": json.loads(self.projection)["contract_sha256"],
            "security": "601328.SS",
            "venue": "XSHG",
            "trading_date": DAY,
            "calendar_revision": json.loads(p.stdout),
            "calendar_observed_at": DAY + "T17:00:00+08:00",
            **{k: row[k] for k in P["DAILY_REFS"][1:]},
        }
        self.review(claim)

    def review(self, claim):
        raw = document(claim)
        write(self.site, self.review_key, raw)
        write(
            self.station,
            self.site.name + "-pins.json",
            document(self.pins | self.close_pins | {self.review_key: H["sha"](raw)}),
        )

    def launch(self, *options):
        command = [
            self.pwsh,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(self.site / "start_tradingagents.ps1"),
            "-Full",
            "-Ticker",
            "601328.SH",
            "-CheckOnly",
            *options,
        ]
        p = subprocess.run(
            command, cwd=self.site.parent, env=self.env, capture_output=True, timeout=45
        )
        self.assertFalse((self.site / "config/bounded_mainland_release.json").exists())
        self.assertFalse((self.site / "reports").exists())
        self.assertTrue(p.stdout.strip(), p.stderr.decode(errors="replace")[-1000:])
        for guard in self.site.glob("fixture-guard-*.jsonl"):
            for line in guard.read_bytes().splitlines():
                self.assertEqual(json.loads(line)["unexpected"], 0, (guard.name, json.loads(line)))
        return p.returncode, json.loads(p.stdout)

    def test_normal_latest(self):
        self.seed()
        code, data = self.launch()
        self.assertEqual(code, 0, data)
        self.assertEqual(data["status"], "selection_verified")
        selected = data["selection"]
        self.assertEqual(
            (selected["security"], selected["venue"], selected["trading_date"]),
            ("601328.SS", "XSHG", DAY),
        )
        self.assertFalse(selected["counts_as_full_acceptance"])
        self.assertIsNone(data["ready_for_live"])
        for role, children in (("entry", 1), ("reader", 0), ("seed", 0)):
            audit = json.loads((self.site / ("fixture-guard-" + role + ".jsonl")).read_bytes())
            self.assertEqual(audit["permitted_reader_children"], children)
            self.assertEqual(audit["unexpected"], 0)

    def test_frozen_reader_import_control(self):
        self.seed()
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "missing_module_full_auction_schedule")

    def test_missing_and_wrong_exchange(self):
        self.seed("SZSE")
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "calendar_coverage_missing")

    def test_local_calendar_missing(self):
        self.seed("missing")
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "calendar_coverage_missing")

    def test_mixed_store_binds_exchange_revision_and_observation(self):
        self.seed("mixed")
        code, data = self.launch()
        self.assertEqual(code, 0, data)
        selected = data["selection"]
        expected = json.loads((self.site / self.review_key).read_bytes())
        self.assertEqual(selected["calendar_revision"], expected["calendar_revision"])

    def test_mixed_store_conflict_remains_a_veto(self):
        self.seed("conflict")
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "calendar_membership_conflict")

    def test_independent_calendar_revision_must_match(self):
        self.seed()
        expected = json.loads((self.site / self.review_key).read_bytes())
        self.review(expected | {"calendar_revision": "different-training-revision"})
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "target_evidence_mismatch_calendar_revision")

    def test_target_cannot_introduce_its_own_review_or_claim_historical_purpose(self):
        self.seed()
        expected = json.loads((self.site / self.review_key).read_bytes())
        write(self.station, self.site.name + "-pins.json", document(self.pins | self.close_pins))
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "reviewed_input_missing")
        self.review(expected | {"purpose": "as_known_on_date"})
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "wrong_evidence_purpose")

    def test_missing_close_and_tampered_original(self):
        self.seed()
        name = "config/full_evidence/market-releases.json"
        (self.site / name).unlink()
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "FileNotFoundError")
        write(self.site, name, self.projection)
        sha = json.loads(self.projection)["rows"][0]["raw_sha256"]
        write(
            self.site, "config/full_evidence/originals/" + sha + ".bin", b"changed synthetic close"
        )
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "security_close_missing")

    def test_wrong_expected_day_and_historical_is_separate(self):
        self.seed()
        code, data = self.launch("-ExpectedTradingDate", "2026-11-25")
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "unexpected_trading_date")
        code, data = self.launch("-AnalysisDate", "2026-11-20")
        self.assertNotEqual(code, 0)
        self.assertEqual(data["error"], "reviewed_input_missing")

    def test_proposal_cannot_start_formal_entry(self):
        entry = (self.public / "scripts/analyze_mainland_bounded.py").read_bytes()
        write(self.site, "scripts/analyze_mainland_bounded.py", entry)
        write(self.site, "unapproved-proposal.json", document(self.draft))
        code, data = self.launch()
        self.assertNotEqual(code, 0)
        self.assertEqual(data["status"], "stopped")
        self.assertEqual(data["reason"], "missing_bound_file")
        verify = runpy.run_path(str(self.public / "scripts/analyze_mainland_bounded.py"))[
            "verify_release"
        ]
        with self.assertRaisesRegex(RuntimeError, "release_contract"):
            verify(self.draft, source=self.site)

    def test_historical_resolver_with_its_own_synthetic_inputs(self):
        # Independently provision a different, training-only historical profile. No latest
        # card, target calendar store, or original release's private evidence is available.
        day = "2026-11-19"
        cal = {
            "normalizer_version": "tushare-market-history-normalizer-v1",
            "adjustment_methodology": "tushare-adj-factor-divide-end-anchor-qfq-v1",
            "calendar": [{"cal_date": "20261119", "exchange": "SSE", "is_open": "1"}],
        }
        raw_hash = H["sha"](document(cal))
        fields = {
            "payload_digest": raw_hash,
            "provider_dataset_id": "synthetic-training-calendar",
            "reference_market": "mainland-cn",
            "timezone_name": "Asia/Shanghai",
            "sessions": [
                {"session_date": day, "status": "open", "opens_at": None, "closes_at": None}
            ],
        }
        revision = "market-session-calendar=sha256:" + H["sha"](
            document({"fields": fields, "kind": "market-session-calendar"})
        )
        handoff = {
            "context": {
                "venue": "XSHG",
                "destination": "https://api.waditu.com/dataapi/trade_cal",
                "analysis_date": day,
                "refresh_source": fields["provider_dataset_id"],
            },
            "result": {"status": "ready", "revision": revision, "analysis_date": day},
        }
        receipt = {
            "handoff_sha256": H["sha"](document(handoff)),
            "raw_sha256": raw_hash,
            "venue": "XSHG",
            "day": day,
            "revision": revision,
            "observed_at": day + "T17:00:00+08:00",
        }
        key = "scripts/full_date_evidence.py"
        old, original = self.historical_inputs(key)
        original = original.replace(b"\r\n", b"\n")
        write(
            self.site,
            key,
            next(
                b for b in (original, original.replace(b"\n", b"\r\n")) if H["sha"](b) == old[key]
            ),
        )
        for name, data in [
            (f"config/full_evidence/XSHG/{day}/completed-day.json", receipt),
            (f"config/full_evidence/originals/{raw_hash}.bin", cal),
            ("config/full_evidence/originals/" + receipt["handoff_sha256"] + ".bin", handoff),
        ]:
            write(self.site, name, document(data))
            old[name] = H["sha"](document(data))
        write(self.station, self.site.name + "-pins.json", document(old))
        code, data = self.launch("-AnalysisDate", day)
        self.assertEqual(code, 0, data)
        self.assertEqual(
            data, {"status": "synthetic_historical_selection", "day": day, "ready_for_live": False}
        )


if __name__ == "__main__":
    unittest.main()
