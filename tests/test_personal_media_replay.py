"""Exercise the actual Personal PowerShell entry with a sealed synthetic run and no network."""

import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
import venv
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
BODY = "09点31分张江高科（600895）触及涨停板。"
URL = "https://stock.stockstar.com/RB2024022900000001.shtml"
OFFLINE = """
import os
import sys

def offline(event, args):
    if event in {'socket.__new__', 'socket.connect', 'socket.getaddrinfo', 'socket.sendto',
                 'http.client.connect', 'urllib.Request', 'subprocess.Popen', 'os.system'}:
        raise PermissionError('offline fixture')
    if event == 'open' and isinstance(args[0], (str, bytes)):
        name = os.path.basename(os.fsdecode(args[0])).lower()
        if name.startswith('.env') or name in {'_netrc', '.netrc', 'tradingagents.local.json'}:
            raise PermissionError('protected fixture input')
sys.addaudithook(offline)
"""


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


ANALYSIS = (
    b'{"contract_version":"2.0","diagnostic_codes":[],"readiness":"insufficient",'
    b'"reason":"admission_blocked"}'
)
TERMINAL = (
    b'{"active_phase":null,"analysis_outcome_sha256":"' + b"0" * 64
    + b'","contract_version":"1.0","coverage":{'
    b'"decision_assertions":{"covered_count":0,"ratio":0.0,"total_count":0},'
    b'"source_availability":{"covered_count":1,"ratio":0.5,"total_count":2},'
    b'"validated_facts":{"covered_count":0,"ratio":0.0,"total_count":0}},'
    b'"evidence_integrity_status":"insufficient","lifecycle_status":"completed",'
    b'"operational_error_category":null,"output_sha256":"' + sha256(ANALYSIS).hexdigest().encode()
    + b'","terminal_outcome_kind":"analysis_outcome","trading_decision_id":null}'
)


def no_rating_audit():
    return {
        "schema_version": "4.0", "terminal": json.loads(TERMINAL),
        "trading_decision": None, "analysis_outcome_contract": json.loads(ANALYSIS),
    }


@unittest.skipUnless(os.name == "nt" and shutil.which("pwsh"), "requires Windows and PowerShell 7")
class ArchivalMediaReplayWindowsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="media-")
        cls.addClassCleanup(temp.cleanup)
        cls.project = Path(temp.name)
        (cls.project / "scripts").mkdir()
        for name in ("start_personal_research.ps1", "scripts/personal_full.py"):
            shutil.copyfile(ROOT / name, cls.project / name)
        venv.EnvBuilder(with_pip=False, system_site_packages=True).create(cls.project / ".venv")
        site = cls.project / ".venv/Lib/site-packages"
        (site / "media_replay_guard.py").write_text(OFFLINE, encoding="utf-8")
        (site / "media_fixture.pth").write_text(
            f"import media_replay_guard\n{ROOT}\n{sysconfig.get_path('purelib')}\n", encoding="utf-8"
        )
        cls.home = cls.project / "home"
        cls.home.mkdir()
        cls.personal = cls.project / "reports/personal"
        cls.sequence = 0

    def setUp(self):
        type(self).sequence += 1
        self.run_id = f"{self.sequence:032x}"
        self.folder = self.personal / self.run_id
        with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}), patch.object(sys, "path", [str(ROOT), *sys.path]):
            from tradingagents.report_exports import publish_report_export
            from tradingagents.report_storage import ReportStore

        graph_id = "run:" + "2" * 64
        audit = {
            **no_rating_audit(),
            "flag": True, "nested": {"count": 7, "nil": None, "ratio": 1.25, "中文": "值"},
            "run": {"run_id": graph_id, "ticker": "600895.SS", "trade_date": "2024-02-29"}, "unicode": "张江",
        }
        self.audit_golden = (
            b'{"analysis_outcome_contract":' + ANALYSIS
            + b',"flag":true,"nested":{"count":7,"nil":null,"ratio":1.25,'
            b'"\xe4\xb8\xad\xe6\x96\x87":"\xe5\x80\xbc"},"run":{"run_id":"run:'
            + b"2" * 64
            + b'","ticker":"600895.SS","trade_date":"2024-02-29"},"schema_version":"4.0","terminal":'
            + TERMINAL + b',"trading_decision":null,"unicode":"\xe5\xbc\xa0\xe6\xb1\x9f"}'
        )
        self.assertEqual(encoded(audit), self.audit_golden)
        self.audit_hash = sha256(self.audit_golden).hexdigest()
        with ReportStore(self.folder / "report") as store:
            store.write_bytes("decision-audit.json", encoded({**audit, "audit_sha256": self.audit_hash}))
            report = publish_report_export(
                store, SimpleNamespace(run_id=graph_id, audit_digest=self.audit_hash),
                "English", {"complete_report.md": "private synthetic report"}, (),
            )
        self.report = report
        self.status = self.folder / "status.json"
        self.status.write_bytes(encoded({
            "run_id": self.run_id, "ticker": "600895.SS", "exchange_session": "2024-02-29",
            "mode": "personal_research", "evidence_preset": "full", "status": "completed",
            "usage_final": True, "report_written": True, "report_relative_path": report.relative_to(self.folder).as_posix(),
            "outcome": "analysis_outcome", "rating_status": "no_rating",
            "decision_coverage": audit["terminal"]["coverage"], "private_label": "private synthetic rating",
        }))

    def packet(self, **article_edits):
        article = {
            "publisher": "stockstar", "url": URL, "ticker": "600895.SH", "kind": "limit_up_touch",
            "published_local": "2024-02-29 09:32:00", "publication_zone": "Asia/Shanghai",
            "acquired": {"precision": "instant", "value": "2024-03-01T09:00:00+08:00"},
            "body": BODY, "body_sha256": sha256(BODY.encode()).hexdigest(), **article_edits,
        }
        return {
            "contract": "personal-reviewed-media.v1", "run_id": self.run_id,
            "report_sha256": sha256(self.report.read_bytes()).hexdigest(), "audit_sha256": self.audit_hash,
            "ticker": "600895.SH", "session": "2024-02-29", "articles": [article],
        }

    def write_packet(self, packet):
        raw = encoded(packet)
        pin = sha256(raw).hexdigest()
        path = self.personal / ".media-replay" / f"{pin}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(raw)
        return path

    def entry(self, *flags):
        allowed = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "PATH"}
        env = {key: val for key, val in os.environ.items() if key.upper() in allowed}
        env.update(PYTHON_DOTENV_DISABLED="1", USERPROFILE=str(self.home), HOME=str(self.home),
                   APPDATA=str(self.home), LOCALAPPDATA=str(self.home))
        return subprocess.run([
            shutil.which("pwsh"), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
            str(self.project / "start_personal_research.ps1"), "-Ticker", "600895.SH", *flags,
        ], cwd=self.project, env=env, capture_output=True, text=True, timeout=45)

    def replay(self, pin, *extra):
        return self.entry("-ReplayArchivalMedia", "-MediaRunId", self.run_id, "-MediaPacketSha256", pin, *extra)

    def test_typed_publication_and_repeated_replay(self):
        before = {p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        pin = self.write_packet(self.packet()).stem
        first = self.replay(pin)
        self.assertEqual(first.returncode, 0, first.stderr)
        result = json.loads(first.stdout)
        raw = (self.folder / result["path"]).read_bytes()
        self.assertEqual((result["status"], result["sha256"]), ("archival_media_published", sha256(raw).hexdigest()))
        appendix = json.loads(raw)
        self.assertEqual(appendix["contract"], "archival-media-appendix.v1")
        self.assertEqual(appendix["core"]["report_sha256"], sha256(before[self.report]).hexdigest())
        self.assertEqual(appendix["external_requests"], 0)
        self.assertEqual(appendix["documents"][0]["event_minute"], "09:31")
        for private in (BODY.encode(), b"no_rating", b"private synthetic report", b"private synthetic rating", str(self.project).encode()):
            self.assertNotIn(private, raw)
        self.assertNotIn("body", appendix["documents"][0])
        self.assertNotIn("title", appendix["documents"][0])
        self.assertEqual(self.replay(pin).returncode, 2)
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_reject_unverified_input_without_output_or_private_diagnostics(self):
        foreign = BODY.replace("600895", "000001")
        other_company = BODY.replace("张江高科", "合成公司")
        cases = {
            "wrong company": self.packet(body=other_company, body_sha256=sha256(other_company.encode()).hexdigest()),
            "wrong security": self.packet(ticker="000001.SZ"),
            "foreign body": self.packet(body=foreign, body_sha256=sha256(foreign.encode()).hexdigest()),
            "title only": self.packet(body=""),
            "changed digest": self.packet(body_sha256="0" * 64),
            "private trailing text": self.packet(body=BODY + "private marker", body_sha256=sha256((BODY + "private marker").encode()).hexdigest()),
            "after cutoff": self.packet(published_local="2024-02-29 15:00:01"),
            "wrong zone": self.packet(publication_zone="UTC"),
            "unknown instant offset": self.packet(acquired={"precision": "instant", "value": "2024-03-01T09:00:00"}),
            "same-day date only": self.packet(acquired={"precision": "date", "value": "2024-02-29"}),
            "pre-cutoff capture": self.packet(acquired={"precision": "instant", "value": "2024-02-29T09:35:00+08:00"}),
            "foreign host": self.packet(url=URL.replace(".com/", ".com.invalid/")),
            "query": self.packet(url=URL + "?private=marker"),
            "another run": {**self.packet(), "run_id": "f" * 32},
            "core mismatch": {**self.packet(), "report_sha256": "0" * 64},
        }
        dup = self.packet()
        dup["articles"].append({**dup["articles"][0], "url": URL.replace("0001.", "0002.")})
        cases["same episode, different URL"] = dup
        for name, packet in cases.items():
            with self.subTest(case=name):
                result = self.replay(self.write_packet(packet).stem)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(json.loads(result.stdout), {"status": "archival_media_rejected"})
                self.assertFalse(result.stderr)
                self.assertFalse((self.folder / "appendices").exists())

    def test_default_and_check_only_keep_their_original_preflight(self):
        # This established rejection exercises the normal route before config, credentials or graph setup.
        for mode in ((), ("-CheckOnly",)):
            with self.subTest(mode=mode):
                result = self.entry(*mode, "-FetchEastmoneyRatio", "-TusharePoints", "0")
                self.assertEqual(result.returncode, 2, result.stderr)
                receipt = json.loads(result.stdout)
                self.assertEqual(receipt["error"], "moneyflow_dc_points_requirement")
                self.assertEqual(receipt["admitted_attempts"], 0)
                self.assertFalse(receipt["report_written"])
        self.assertFalse((self.folder / "appendices").exists())

    def test_mixed_modes_are_rejected_before_launch(self):
        pin = self.write_packet(self.packet()).stem
        for extra in ("-CheckOnly", "-Run", "-SupplementEvidence"):
            with self.subTest(extra=extra):
                result = self.replay(pin, extra)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
        self.assertFalse((self.folder / "appendices").exists())

    def test_day_precision_and_concurrent_publish(self):
        # The accepted date remains a date in the output; publication must not invent a clock.
        acquired = {"precision": "date", "value": "2024-03-01"}
        pin = self.write_packet(self.packet(acquired=acquired)).stem
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = list(pool.map(self.replay, (pin, pin)))
        self.assertEqual(sorted(p.returncode for p in attempts), [0, 2])
        result = json.loads(next(p.stdout for p in attempts if p.returncode == 0))
        raw = (self.folder / result["path"]).read_bytes()
        document = json.loads(raw)["documents"][0]
        self.assertEqual(document["acquired"], acquired)
        self.assertEqual(document["acquisition_date_comparison_zone"], "Asia/Shanghai")

    def test_date_acquisition_uses_shanghai_day_at_utc_midnight_boundary(self):
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from scripts.personal_media_replay import acquisition

        cutoff = datetime(2024, 2, 29, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
        value = {"precision": "date", "value": "2024-03-01"}
        with self.assertRaises(ValueError):
            acquisition(value, cutoff, datetime.fromisoformat("2024-02-29T15:59:59+00:00"))
        self.assertEqual(
            acquisition(value, cutoff, datetime.fromisoformat("2024-02-29T16:00:00+00:00")),
            value,
        )

    def _reject_packet(self, packet):
        reply = self.replay(self.write_packet(packet).stem)
        self.assertEqual(reply.returncode, 2)
        self.assertEqual(json.loads(reply.stdout), {"status": "archival_media_rejected"})
        self.assertFalse((self.folder / "appendices").exists())

    def test_two_distinct_event_minutes_reject_the_whole_packet(self):
        first_body = BODY.replace("09点31分", "13点35分")
        packet = self.packet(
            body=first_body, body_sha256=sha256(first_body.encode()).hexdigest(),
            published_local="2024-02-29 13:36:23",
        )
        later = BODY.replace("09点31分", "13点41分")
        other = self.packet(
            body=later, body_sha256=sha256(later.encode()).hexdigest(), published_local="2024-02-29 13:42:23",
            url=URL.replace("0001.", "0002."),
        )
        packet["articles"].extend(other["articles"])
        self._reject_packet(packet)

    def test_zero_articles_and_pre_midnight_utc_date_are_rejected(self):
        empty = self.packet()
        empty["articles"] = []
        self._reject_packet(empty)
        # This day value represents the Shanghai date before the 16:00Z rollover.
        self._reject_packet(self.packet(acquired={"precision": "date", "value": "2024-02-29"}))

    def test_wrong_digest_and_hardlink_rejected(self):
        packet = self.write_packet(self.packet())
        (self.home / "packet-copy.json").hardlink_to(packet)
        self.assertEqual(self.replay(packet.stem).returncode, 2)
        elsewhere = self.write_packet(self.packet(kind="unreviewed"))
        elsewhere.write_bytes(packet.read_bytes())
        self.assertEqual(self.replay(elsewhere.stem).returncode, 2)
        self.assertFalse((self.folder / "appendices").exists())

    def test_sealed_audit_and_manifest_use_independent_canonical_golden_checks(self):
        audit = json.loads((self.folder / "report/decision-audit.json").read_bytes())
        self.assertEqual(audit.pop("audit_sha256"), sha256(self.audit_golden).hexdigest())
        self.assertEqual(json.dumps(audit, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(), self.audit_golden)
        manifest = json.loads((self.report.parent / "manifest.json").read_bytes())
        content_id, export_id = manifest.pop("content_id"), manifest.pop("export_id")
        expected = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(content_id, sha256(expected).hexdigest())
        self.assertRegex(export_id, r"^[0-9a-f]{32}$")


if __name__ == "__main__":
    unittest.main()
