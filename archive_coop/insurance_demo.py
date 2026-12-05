"""接任班次保管保障演练：交接幂等 + 独立签发台承保/理赔全时间线。

时间线（2026-12-05 下午班，东库，前任东甲 -> 接任东乙）：
  15:59  两卷 VA/VB 封卷；前任出具书面过渡授权（窗口 16:00–16:06）；承保人许可登记。
  16:00  新人实接 VA（正常签收）；开过渡临时承诺（有据，不占长保额度）。
         同一签收再次送达两次 -> 幂等，只留“重新收到旧联”，封套不重复移交。
  16:03  VA 伤损事故；16:20 才迟报 -> 临时承诺在保，赔入保（迟报不改变事故时刻断点）。
  16:04  VB 交运截止，但 VB 回单仍在途（未实交）。
  16:07  VB 需要证明保障：窗口已过、新校准未到 -> 无覆盖，只能登记合法待办。
         VB 伤损事故落在 16:07 空档 -> 先保留待核并预留赔付资金。
  16:08  新人新的合格校准到。
  16:10  VB 迟报签收（实交晚于 16:07 事故）；证据合龙后证实无权追溯 -> 结案不赔、预留退回。
         VA 四项独立事实合龙 -> 开确定保障，生效不早于 16:08，占掉本班唯一份长保额度。
  16:11  VB 再申请确定保障 -> 额度已占完；已掌物但真无保障，待核结案、预留原路退回。
  16:13  停掉接任人承保许可；16:14 再出事故 -> 手里有卷也得不到赔付。
  全程   每笔赔付/预留/退回都有资金流水，可逐笔追溯。

运行：python -m archive_coop.cli --root ./archive_insurance demo-insurance
"""

import os
import shutil
import sys

from .cabinet import IssuingCabinet
from .policy import SITE_RECOVERY
from .storage import Storage
from .underwriting import (
    BINDER, POLICY, CLAIM_CLOSED, CLAIM_PAID, CLAIM_PENDING,
    REASON_BEFORE_EFFECTIVE, REASON_NO_PERMIT, REASON_QUOTA_EXHAUSTED,
    UnderwritingDesk, UnderwritingError,
)

results = []


def check(name: str, ok: bool, detail: str = ""):
    results.append((name, ok))
    print(f"  [{'✔' if ok else '✘'}] {name}" + (f" —— {detail}" if detail else ""))


def section(title: str):
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def _env_of(storage: Storage, volume_id: str, holder: str) -> dict:
    for env_id in storage.load_ledger()["custodians"][holder]["envelopes"]:
        env = storage.read_envelope(env_id)
        if env["volume_id"] == volume_id:
            return env
    raise KeyError(f"{holder} 柜中找不到卷 {volume_id} 的封套")


def run_insurance_demo(root: str):
    if os.path.exists(root):
        shutil.rmtree(root)
    storage = Storage(root)
    cab = IssuingCabinet(storage)
    desk = UnderwritingDesk(storage, cab)

    # ---------------- 15:59 封卷与授权 ----------------
    section("15:59 封两卷；书面过渡授权 16:00–16:06；承保人许可；本班一份长保额度")
    cab.seal_volume("VA", [(1, "甲卷封存页")], SITE_RECOVERY)
    cab.seal_volume("VB", [(1, "乙卷封存页")], SITE_RECOVERY)
    desk.set_quota(1)
    desk.register_written_authorization(
        "WA-BRIDGE", "东乙", "东库", ["VA", "VB"], "16:00", "16:06", at="15:59")
    desk.register_insurer_authorization("IA-1", "东乙", "东库", "16:00", at="15:59")
    print("  书面授权 WA-BRIDGE：东库/东乙，卷 VA、VB，窗口 16:00–16:06")
    print("  承保许可 IA-1：东库/东乙，16:00 起有效；长保额度池 = 1 份")

    # ---------------- 16:00 VA 实接 + 幂等签收 ----------------
    section("16:00 VA 实接；同一签收再次送达（幂等三态）")
    rcp_a = cab.start_handover(_env_of(storage, "VA", "东甲")["envelope_id"],
                               "东甲", "东乙", at="15:59")
    check("签收前为“接到待办”(todo)", cab.delivery_state(rcp_a["receipt_id"]) == "todo")
    cab.sign_handover(rcp_a["receipt_id"], "东乙", at="16:00")
    check("首次签收为“实际拿卷”(delivered)",
          cab.delivery_state(rcp_a["receipt_id"]) == "delivered")
    cab.sign_handover(rcp_a["receipt_id"], "东乙", at="16:05")
    cab.sign_handover(rcp_a["receipt_id"], "东乙", at="16:09")
    delivery = cab.get_delivery(rcp_a["receipt_id"])
    check("再次送达转为“重新收到旧联”(redelivered)，留痕 2 条",
          delivery["delivery_state"] == "redelivered" and len(delivery["redeliveries"]) == 2)
    check("封套只移交一次，holder 始终是东乙、柜存无重复",
          delivery["physical_holder_now"] == "东乙"
          and storage.load_ledger()["custodians"]["东乙"]["envelopes"].count(
              delivery["envelope_id"]) == 1)
    check("最终实交可凭原回单号查取",
          cab.get_delivery(rcp_a["receipt_id"])["receipt_id"] == rcp_a["receipt_id"])
    evd_a = cab.issue_handover_evidence(rcp_a["receipt_id"], at="16:00")
    print(f"  开封柜证据：{evd_a['evidence_id']}（接任={evd_a['payload']['successor']}，"
          f"地点={evd_a['payload']['site']}，掌物={evd_a['payload']['held_at_evidence']}）")

    # ---------------- 16:00 过渡临时承诺 ----------------
    section("16:00 过渡临时承诺（独立事实：实交证据 + 书面授权；不占长保额度）")
    binder = desk.open_binder("VA", evd_a["evidence_id"], "WA-BRIDGE", at="16:00")
    check("临时承诺生效，16:06 随授权窗口止",
          binder["effective_from"] == "2026-12-05T16:00:00"
          and binder["effective_to"] == "2026-12-05T16:06:00")
    check("临时承诺不占长保额度", desk.fund_trail()["long_term_quota"]["available"] == 1)

    # ---------------- 16:03 事故 / 16:20 迟报 ----------------
    section("16:03 VA 事故，16:20 迟报：事故时刻在临时承诺窗口内 -> 赔入保")
    claim1 = desk.file_claim("CL-NO-1", "VA", "东乙", "东库",
                             "16:03", 500, "16:20", evd_a["evidence_id"])
    r1 = desk.adjudicate(claim1["claim_id"], at="16:20")
    check("迟报照实登记（late_reported=True）", r1["late_reported"] is True)
    check("按事故时刻断点赔入保（PAID，500）",
          r1["decision"] == CLAIM_PAID and desk.get_claim(claim1["claim_id"])["amount"] == 500)

    # ---------------- 16:04 VB 交运截止但仍在途 ----------------
    section("16:04 VB 交运截止；回单仍在途，在途材料不计入任何一方有效柜存")
    rcp_b = cab.start_handover(_env_of(storage, "VB", "东甲")["envelope_id"],
                               "东甲", "东乙", at="16:01")
    check("VB 回单 16:04 仍是 pending（未实交）",
          storage.read_receipt(rcp_b["receipt_id"])["state"] == "pending")
    check("在途封套不能出实交证据", not _try(
        lambda: cab.issue_handover_evidence(rcp_b["receipt_id"])))

    # ---------------- 16:07 空档：要保障无门、事故待核 ----------------
    section("16:07 跨分钟断点：授权窗口已过、校准未到，VB 无覆盖；事故先保留待核")
    cov_1607 = desk.coverage_at("VB", "东乙", "东库", "16:07")
    check("16:07 VB 实际无覆盖", cov_1607["covered"] is False)
    claim2 = desk.file_claim("CL-NO-2", "VB", "东乙", "东库", "16:07", 300, "16:09")
    r2 = desk.adjudicate(claim2["claim_id"], at="16:09")
    check("无在保记录 -> PENDING 并预留赔付资金 300",
          r2["decision"] == CLAIM_PENDING
          and desk.fund_trail()["claim_fund"]["reserved_now"] == 300)

    # ---------------- 16:08 合格校准 + VA 确定保障即合龙 ----------------
    section("16:08 新人新的合格校准到；VA 四项事实此刻合龙，立即开确定保障")
    desk.register_calibration("东乙", True, at="16:08")
    check("16:07 时刻回看仍无校准（校准不回溯）",
          desk.calibration_at("东乙", "16:07") is None)
    check("16:08 起校准可用", desk.calibration_at("东乙", "16:08") is not None)
    policy = desk.underwrite_policy("VA", evd_a["evidence_id"], "IA-1", at="16:08")
    check("确定保障生效起点 = max(实交16:00, 校准16:08, 许可16:00) = 16:08",
          policy["effective_from"] == "2026-12-05T16:08:00")
    check("占掉本班唯一份长保额度",
          desk.fund_trail()["long_term_quota"]["available"] == 0)
    cov_1605 = desk.coverage_at("VA", "东乙", "东库", "16:05")
    cov_1607 = desk.coverage_at("VA", "东乙", "东库", "16:07")
    cov_1609 = desk.coverage_at("VA", "东乙", "东库", "16:09")
    check("保障接力：16:05 临时承诺 BINDER -> 16:07 两不靠空档 -> 16:09 确定保障 POLICY",
          cov_1605["by"] == BINDER and cov_1607["covered"] is False
          and cov_1609["by"] == POLICY)
    # 确定保障下的新事故
    claim4 = desk.file_claim("CL-NO-4", "VA", "东乙", "东库",
                             "16:09", 400, "16:22", evd_a["evidence_id"])
    check("16:09 事故由确定保障赔入保（PAID，400）",
          desk.adjudicate(claim4["claim_id"], at="16:22")["decision"] == CLAIM_PAID)

    # ---------------- 16:10 VB 迟报签收：实交晚于事故 ----------------
    section("16:10 VB 迟报签收；实交晚于 16:07 事故，禁止追溯")
    cab.sign_handover(rcp_b["receipt_id"], "东乙", at="16:10")
    evd_b = cab.issue_handover_evidence(rcp_b["receipt_id"], at="16:10")
    check("VB 证据证实交时刻 16:10",
          evd_b["payload"]["delivered_at"] == "2026-12-05T16:10:00")
    desk.attach_evidence(claim2["claim_id"], evd_b["evidence_id"], at="16:11")
    desk.adjudicate(claim2["claim_id"], at="16:11")
    closed2 = desk.close_pending(claim2["claim_id"], REASON_BEFORE_EFFECTIVE, at="16:12")
    check("CL-NO-2 结案不赔（CLOSED_NO_COVER）", closed2["decision"] == CLAIM_CLOSED)
    check("预留 300 原路退回，赔付池未因 VB 出钱",
          desk.fund_trail()["claim_fund"]["reserved_now"] == 0
          and desk.fund_trail()["claim_fund"]["paid_out"] == 900)

    # ---------------- VB 额度占完：已掌物仍无保障 ----------------
    section("16:11 VB 再申请确定保障：长保额度已占完")
    denied_quota = False
    try:
        desk.underwrite_policy("VB", evd_b["evidence_id"], "IA-1", at="16:11")
    except UnderwritingError as exc:
        denied_quota = str(exc) == REASON_QUOTA_EXHAUSTED
        print(f"  签发台答复：{exc}")
    check("VB 确定保障被拒（额度占完）", denied_quota)
    claim5 = desk.file_claim("CL-NO-5", "VB", "东乙", "东库", "16:11", 150, "16:12")
    desk.adjudicate(claim5["claim_id"], at="16:12")
    closed5 = desk.close_pending(claim5["claim_id"], REASON_QUOTA_EXHAUSTED, at="16:13")
    check("VB 已掌物但真无保障：CL-NO-5 结案不赔，预留 150 退回",
          closed5["decision"] == CLAIM_CLOSED
          and desk.fund_trail()["claim_fund"]["released_back"] == 450)

    # ---------------- 停许可：已掌物人仍无赔 ----------------
    section("16:13 停接任人保障许可；16:14 再出事故")
    desk.revoke_insurer_authorization("IA-1", at="16:13")
    claim6 = desk.file_claim("CL-NO-6", "VA", "东乙", "东库",
                             "16:14", 100, "16:23", evd_a["evidence_id"])
    r6 = desk.adjudicate(claim6["claim_id"], at="16:23")
    check("许可停后事故不能由原确定保障赔 -> 先 PENDING", r6["decision"] == CLAIM_PENDING)
    closed6 = desk.close_pending(claim6["claim_id"], REASON_NO_PERMIT, at="16:24")
    check("结案不赔（NO_PERMIT），预留 100 退回；手里有卷也无保障",
          closed6["decision"] == CLAIM_CLOSED
          and desk.coverage_at("VA", "东乙", "东库", "16:14")["covered"] is False)

    # ---------------- 资金去向汇总 ----------------
    section("已承担费用去向（逐笔可追溯）")
    trail = desk.fund_trail()
    for m in trail["movements"]:
        print(f"  {m['movement_id']}  {m['at'][-8:]}  金额 {m['amount']:>4}  {m['memo']}")
    print(f"  赔付池：实赔 {trail['claim_fund']['paid_out']}，"
          f"当前预留 {trail['claim_fund']['reserved_now']}，退回 {trail['claim_fund']['released_back']}")
    print(f"  长保额度：总额 {trail['long_term_quota']['total']}，"
          f"已占 {trail['long_term_quota']['consumed']}，可用 {trail['long_term_quota']['available']}")
    check("实赔仅 500+400=900；所有预留（300+150+100）全部退回",
          trail["claim_fund"]["paid_out"] == 900
          and trail["claim_fund"]["reserved_now"] == 0
          and trail["claim_fund"]["released_back"] == 550)

    section("演练结果汇总")
    failed = [n for n, ok in results if not ok]
    for name, ok in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print(f"\n共 {len(results)} 项，通过 {len(results) - len(failed)} 项，失败 {len(failed)} 项。")
    if failed:
        sys.exit(1)


def _try(fn):
    try:
        fn()
        return True
    except Exception:
        return False
