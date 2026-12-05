"""签发台（UnderwritingDesk）单元测试。

运行：python -m unittest archive_coop.tests.test_underwriting -v

覆盖：
- 过渡临时承诺与确定保障各自需要的独立事实；
- 事故时刻断点：赔入保 / 保留待核 / 不赔；
- 禁止追溯：实交晚于事故、保障生效晚于事故都不能补保额；
- 长保额度只有一份、占完即拒；许可停用后已掌物人仍真无保障；
- 已承担费用可逐笔追溯，预留款结案原路退回。
"""

import shutil
import tempfile
import unittest

from ..cabinet import IssuingCabinet
from ..policy import SITE_RECOVERY
from ..storage import Storage
from ..underwriting import (
    BINDER, POLICY, CLAIM_CLOSED, CLAIM_DENIED, CLAIM_PAID, CLAIM_PENDING,
    REASON_BEFORE_EFFECTIVE, REASON_NO_PERMIT, REASON_QUOTA_EXHAUSTED,
    UnderwritingDesk, UnderwritingError,
)


class UnderwritingDeskTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="uwtest_")
        self.storage = Storage(self.root)
        self.cab = IssuingCabinet(self.storage)
        self.desk = UnderwritingDesk(self.storage, self.cab)
        self.cab.seal_volume("VA", [(1, "甲卷")], SITE_RECOVERY)
        self.cab.seal_volume("VB", [(1, "乙卷")], SITE_RECOVERY)
        self.desk.set_quota(1)  # 本班只有一份长保额度
        self.desk.register_written_authorization(
            "WA", "东乙", "东库", ["VA", "VB"], "16:00", "16:06", at="15:59")
        self.desk.register_insurer_authorization("IA", "东乙", "东库", "16:00", at="15:59")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _handover(self, vid, sign_at):
        ledger = self.storage.load_ledger()
        env_id = next(
            eid for eid in ledger["custodians"]["东甲"]["envelopes"]
            if self.storage.read_envelope(eid)["volume_id"] == vid
        )
        rcp = self.cab.start_handover(env_id, "东甲", "东乙", at="15:59")
        self.cab.sign_handover(rcp["receipt_id"], "东乙", at=sign_at)
        return self.cab.issue_handover_evidence(rcp["receipt_id"], at=sign_at)

    # ---- 独立事实 ----
    def test_binder_needs_written_authorization_only(self):
        evd = self._handover("VA", "16:00")
        binder = self.desk.open_binder("VA", evd["evidence_id"], "WA", at="16:00")
        self.assertEqual(binder["kind"], BINDER)
        self.assertFalse(binder["consumes_long_term_quota"])
        self.assertEqual(binder["effective_to"], "2026-12-05T16:06:00")
        # 窗口外开不出临时承诺
        with self.assertRaises(UnderwritingError):
            self.desk.open_binder("VA", evd["evidence_id"], "WA", at="16:07")
        # 临时承诺不占长保额度
        self.assertEqual(self.desk.fund_trail()["long_term_quota"]["available"], 1)

    def test_policy_needs_all_four_facts(self):
        evd = self._handover("VA", "16:00")
        # 校准未到：拒
        with self.assertRaises(UnderwritingError):
            self.desk.underwrite_policy("VA", evd["evidence_id"], "IA", at="16:05")
        self.desk.register_calibration("东乙", True, at="16:08")
        pol = self.desk.underwrite_policy("VA", evd["evidence_id"], "IA", at="16:10")
        self.assertEqual(pol["kind"], POLICY)
        self.assertGreaterEqual(pol["effective_from"], "2026-12-05T16:10:00")
        self.assertEqual(self.desk.fund_trail()["long_term_quota"]["available"], 0)

    def test_failed_calibration_does_not_grant_cover(self):
        evd = self._handover("VA", "16:00")
        self.desk.register_calibration("东乙", False, at="16:08")
        self.assertIsNone(self.desk.calibration_at("东乙", "16:09"))
        with self.assertRaises(UnderwritingError):
            self.desk.underwrite_policy("VA", evd["evidence_id"], "IA", at="16:09")

    def test_evidence_digest_is_verified(self):
        evd = self._handover("VA", "16:00")
        import json
        path = self.storage.evidence_path(evd["evidence_id"])
        with open(path, encoding="utf-8") as f:
            tampered = json.load(f)
        tampered["payload"]["successor"] = "西乙"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(tampered, f, ensure_ascii=False)
        with self.assertRaises(UnderwritingError):
            self.desk.open_binder("VA", evd["evidence_id"], "WA", at="16:00")

    def test_no_evidence_for_in_transit_handover(self):
        ledger = self.storage.load_ledger()
        env_id = next(
            eid for eid in ledger["custodians"]["东甲"]["envelopes"]
            if self.storage.read_envelope(eid)["volume_id"] == "VA"
        )
        rcp = self.cab.start_handover(env_id, "东甲", "东乙")
        with self.assertRaises(ValueError):
            self.cab.issue_handover_evidence(rcp["receipt_id"])

    # ---- 断点与赔付 ----
    def test_claim_inside_binder_paid_even_if_reported_late(self):
        evd = self._handover("VA", "16:00")
        self.desk.open_binder("VA", evd["evidence_id"], "WA", at="16:00")
        claim = self.desk.file_claim(
            "CL-1", "VA", "东乙", "东库", "16:03", 500, "16:30", evd["evidence_id"])
        result = self.desk.adjudicate(claim["claim_id"], at="16:30")
        self.assertEqual(result["decision"], CLAIM_PAID)
        self.assertTrue(result["late_reported"])
        self.assertEqual(self.desk.fund_trail()["claim_fund"]["paid_out"], 500)

    def test_gap_minute_goes_pending_then_denied_without_retroaction(self):
        # 书面授权 16:06 止，事故 16:07 落在空档
        evd = self._handover("VB", "16:10")  # 实交本身就晚于事故
        claim = self.desk.file_claim("CL-2", "VB", "东乙", "东库", "16:07", 300, "16:09")
        first = self.desk.adjudicate(claim["claim_id"], at="16:09")
        self.assertEqual(first["decision"], CLAIM_PENDING)
        # 晚到证据证实实交 16:10 晚于事故 16:07：禁止追溯，结案并退回预留
        self.desk.attach_evidence(claim["claim_id"], evd["evidence_id"], at="16:11")
        self.assertEqual(self.desk.adjudicate(claim["claim_id"], at="16:11")["decision"],
                         CLAIM_PENDING)
        closed = self.desk.close_pending(claim["claim_id"], REASON_BEFORE_EFFECTIVE, at="16:12")
        self.assertEqual(closed["decision"], CLAIM_CLOSED)
        trail = self.desk.fund_trail()["claim_fund"]
        self.assertEqual(trail["reserved_now"], 0)
        self.assertEqual(trail["released_back"], 300)
        self.assertEqual(trail["paid_out"], 0)

    def test_policy_never_covers_event_before_effective_from(self):
        evd = self._handover("VA", "16:00")
        self.desk.register_calibration("东乙", True, at="16:08")
        pol = self.desk.underwrite_policy("VA", evd["evidence_id"], "IA", at="16:08")
        # 事故 16:05 早于生效 16:08：不能事后补保额
        claim = self.desk.file_claim(
            "CL-3", "VA", "东乙", "东库", "16:05", 200, "16:20", evd["evidence_id"])
        result = self.desk.adjudicate(claim["claim_id"], at="16:20")
        self.assertIn(result["decision"], (CLAIM_PENDING, CLAIM_DENIED))
        if result["decision"] == CLAIM_PENDING:
            result = self.desk.close_pending(claim["claim_id"], REASON_BEFORE_EFFECTIVE, at="16:21")
            self.assertEqual(result["decision"], CLAIM_CLOSED)
        # 覆盖查询如实反映 16:05 无保、16:09 有保
        self.assertFalse(self.desk.coverage_at("VA", "东乙", "东库", "16:05")["covered"])
        cov = self.desk.coverage_at("VA", "东乙", "东库", "16:09")
        self.assertTrue(cov["covered"] and cov["record_id"] == pol["policy_id"])

    def test_single_long_term_quota_second_volume_denied(self):
        evd_a = self._handover("VA", "16:00")
        evd_b = self._handover("VB", "16:00")
        self.desk.register_calibration("东乙", True, at="16:08")
        self.desk.underwrite_policy("VA", evd_a["evidence_id"], "IA", at="16:08")
        with self.assertRaises(UnderwritingError) as ctx:
            self.desk.underwrite_policy("VB", evd_b["evidence_id"], "IA", at="16:09")
        self.assertEqual(str(ctx.exception), REASON_QUOTA_EXHAUSTED)
        # VB 已掌物但无额度：申报只能待核后结案
        claim = self.desk.file_claim("CL-4", "VB", "东乙", "东库", "16:10", 100, "16:11")
        self.desk.adjudicate(claim["claim_id"], at="16:11")
        closed = self.desk.close_pending(claim["claim_id"], REASON_QUOTA_EXHAUSTED, at="16:12")
        self.assertEqual(closed["decision"], CLAIM_CLOSED)

    def test_revoked_permit_leaves_holder_without_cover(self):
        evd = self._handover("VA", "16:00")
        self.desk.register_calibration("东乙", True, at="16:08")
        pol = self.desk.underwrite_policy("VA", evd["evidence_id"], "IA", at="16:08")
        self.desk.revoke_insurer_authorization("IA", at="16:13")
        # 停许可之前的事故仍可赔
        before = self.desk.file_claim(
            "CL-5", "VA", "东乙", "东库", "16:09", 100, "16:30", evd["evidence_id"])
        self.assertEqual(self.desk.adjudicate(before["claim_id"], at="16:30")["decision"],
                         CLAIM_PAID)
        # 停许可之后：手里有卷也真无保障
        after = self.desk.file_claim(
            "CL-6", "VA", "东乙", "东库", "16:14", 100, "16:30", evd["evidence_id"])
        result = self.desk.adjudicate(after["claim_id"], at="16:30")
        self.assertEqual(result["decision"], CLAIM_PENDING)
        closed = self.desk.close_pending(after["claim_id"], REASON_NO_PERMIT, at="16:31")
        self.assertEqual(closed["decision"], CLAIM_CLOSED)
        self.assertFalse(self.desk.coverage_at("VA", "东乙", "东库", "16:14")["covered"])
        self.assertEqual(pol["status"], "in_force")  # 保障单本身不抹账，只是资格失效

    def test_fund_movements_are_fully_traceable(self):
        evd = self._handover("VA", "16:00")
        self.desk.open_binder("VA", evd["evidence_id"], "WA", at="16:00")
        paid = self.desk.file_claim(
            "CL-7", "VA", "东乙", "东库", "16:02", 250, "16:20", evd["evidence_id"])
        self.desk.adjudicate(paid["claim_id"], at="16:20")
        pending = self.desk.file_claim("CL-8", "VB", "东乙", "东库", "16:07", 80, "16:09")
        self.desk.adjudicate(pending["claim_id"], at="16:09")
        self.desk.close_pending(pending["claim_id"], REASON_QUOTA_EXHAUSTED, at="16:30")
        trail = self.desk.fund_trail()
        memos = " ".join(m["memo"] for m in trail["movements"])
        self.assertIn("赔付 CL-7", memos)
        self.assertIn("预留待核 CL-8", memos)
        self.assertIn("退回预留 CL-8", memos)
        self.assertEqual(trail["claim_fund"],
                         {"paid_out": 250, "reserved_now": 0, "released_back": 80})


if __name__ == "__main__":
    unittest.main()
