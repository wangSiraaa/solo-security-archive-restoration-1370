"""普通入口：值班员命令行。

示例：
  python -m archive_coop.cli --root ./data seal V1 --pages 1=第一页 2=第二页 --policy SITE_RECOVERY
  python -m archive_coop.cli --root ./data guarantee V1 --sign
  python -m archive_coop.cli --root ./data status
  python -m archive_coop.cli --root ./data handover ENV_xxx --from 东甲 --to 东乙
  python -m archive_coop.cli --root ./data receive RCP_xxx --as 东乙
  python -m archive_coop.cli --root ./data recover V1 --custodians 东甲 西甲
  python -m archive_coop.cli --root ./data order ORD_xxxx
  python -m archive_coop.cli --root ./data demo        # 全流程演练（含全部规定动作）
"""

import argparse
import json
import sys

from .cabinet import IssuingCabinet
from .policy import POLICIES, build_guarantee
from .storage import Storage
from .underwriting import UnderwritingDesk, UnderwritingError
from .workbench import RecoveryError, Workbench


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _get(storage: Storage):
    cabinet = IssuingCabinet(storage)
    bench = Workbench(storage, cabinet)
    return cabinet, bench


def _desk(storage: Storage):
    cabinet = IssuingCabinet(storage)
    return cabinet, UnderwritingDesk(storage, cabinet)


def cmd_seal(args):
    storage = Storage(args.root)
    cabinet, _ = _get(storage)
    pages = []
    for item in args.pages:
        no, _, text = item.partition("=")
        pages.append((int(no), text))
    if args.policy not in POLICIES:
        raise SystemExit(f"未知配置，可选：{list(POLICIES)}")
    cabinet.seal_volume(args.volume, pages, args.policy)
    guarantee = build_guarantee(args.volume, args.policy, len(pages))
    print("=== 保障单（封卷前递给档主，签收或退件）===")
    print(f"卷号：{guarantee['volume_id']}    配置：{guarantee['title']}")
    for line in guarantee["lines"]:
        print(f"  - {line}")
    print("保障单状态：issued（待档主决定）。用 guarantee --sign 签收，或 guarantee --reject 退件。")


def cmd_guarantee(args):
    storage = Storage(args.root)
    cabinet, _ = _get(storage)
    ledger = storage.load_ledger()
    if args.volume not in ledger["guarantees"]:
        # 允许对已封卷补建保障单
        vol = ledger["volumes"][args.volume]
        guarantee = build_guarantee(args.volume, vol["policy"], len(vol["page_numbers"]))
    else:
        guarantee = ledger["guarantees"][args.volume]
    if args.sign:
        decision = "signed"
    elif args.reject:
        decision = "rejected"
    else:
        _print(guarantee)
        return
    _print(cabinet.record_guarantee_decision(guarantee, decision))


def cmd_status(args):
    storage = Storage(args.root)
    ledger = storage.load_ledger()
    out = {"volumes": {}, "custodians": {}, "pending_handover": ledger["pending_handover"]}
    for name, info in ledger["custodians"].items():
        envelopes = []
        for env_id in info["envelopes"]:
            env = storage.read_envelope(env_id)
            envelopes.append(
                {
                    "envelope_id": env["envelope_id"],
                    "volume_id": env["volume_id"],
                    "index": env["index"],
                    "generation": env["generation"],
                    "status": env["status"],
                }
            )
        out["custodians"][name] = {"site": info["site"], "envelopes": envelopes}
    for vid, vol in ledger["volumes"].items():
        guarantee = ledger["guarantees"].get(vid)
        out["volumes"][vid] = {
            "policy": vol["policy"],
            "generation": vol["generation"],
            "pages": vol["page_numbers"],
            "guarantee": guarantee["status"] if guarantee else None,
        }
    _print(out)


def cmd_handover(args):
    storage = Storage(args.root)
    cabinet, _ = _get(storage)
    _print(cabinet.start_handover(args.envelope, args.frm, args.to, at=args.at))


def cmd_receive(args):
    storage = Storage(args.root)
    cabinet, _ = _get(storage)
    if args.cancel:
        _print(cabinet.cancel_handover(args.receipt, at=args.at))
    else:
        _print(cabinet.sign_handover(args.receipt, args.as_custodian, at=args.at))


def cmd_recover(args):
    storage = Storage(args.root)
    cabinet, bench = _get(storage)
    try:
        order = bench.recover(args.volume, args.custodians)
    except RecoveryError as exc:
        print(f"[恢复被拒] {exc}")
        sys.exit(2)
    _print(order)


def cmd_order(args):
    storage = Storage(args.root)
    _, bench = _get(storage)
    _print(bench.get_recovery_order(args.order_id))


# ---------- 交接实交查询与证据 ----------
def cmd_delivery(args):
    storage = Storage(args.root)
    cabinet, _ = _get(storage)
    _print(cabinet.get_delivery(args.receipt))


def cmd_evidence(args):
    storage = Storage(args.root)
    cabinet, _ = _get(storage)
    _print(cabinet.issue_handover_evidence(args.receipt, at=args.at))


# ---------- 签发台 ----------
def cmd_quota(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.set_quota(args.total))


def cmd_calibration(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    if args.passed == args.failed:
        raise SystemExit("校准结果必须二选一：--passed 或 --failed")
    _print(desk.register_calibration(args.custodian, args.passed, args.at))


def cmd_insurer_auth(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    if args.revoke:
        _print(desk.revoke_insurer_authorization(args.auth_id, args.at))
    else:
        _print(desk.register_insurer_authorization(
            args.auth_id, args.custodian, args.site, args.valid_from, args.valid_to, at=args.at))


def cmd_written_auth(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.register_written_authorization(
        args.auth_id, args.custodian, args.site, args.volumes,
        args.valid_from, args.valid_to, at=args.at))


def cmd_binder(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.open_binder(args.volume, args.evidence, args.auth_id, args.at))


def cmd_underwrite(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    try:
        _print(desk.underwrite_policy(args.volume, args.evidence, args.auth_id, args.at))
    except UnderwritingError as exc:
        print(f"[承保被拒] {exc}")
        sys.exit(2)


def cmd_claim(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.file_claim(
        args.claim_no, args.volume, args.custodian, args.site,
        args.event_at, args.amount, args.reported_at, args.evidence))


def cmd_adjudicate(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.adjudicate(args.claim_id, args.at))


def cmd_attach_evidence(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.attach_evidence(args.claim_id, args.evidence, args.at))


def cmd_close_pending(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.close_pending(args.claim_id, args.reason, args.at))


def cmd_coverage(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.coverage_at(args.volume, args.custodian, args.site, args.at))


def cmd_funds(args):
    storage = Storage(args.root)
    _, desk = _desk(storage)
    _print(desk.fund_trail())


def cmd_demo(args):
    from .demo import run_demo

    run_demo(args.root)


def cmd_demo_insurance(args):
    from .insurance_demo import run_insurance_demo

    run_insurance_demo(args.root)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="archive_coop", description="档案合作社：发份柜与恢复工作台")
    p.add_argument("--root", default="./archive_data", help="本地档案库目录")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("seal", help="封卷并发行份额（先出保障单）")
    sp.add_argument("volume")
    sp.add_argument("--pages", nargs="+", required=True, help="形如 1=第一页正文 2=第二页正文")
    sp.add_argument("--policy", required=True, choices=list(POLICIES))
    sp.set_defaults(func=cmd_seal)

    gp = sub.add_parser("guarantee", help="查看/签收/退件保障单")
    gp.add_argument("volume")
    gp.add_argument("--sign", action="store_true")
    gp.add_argument("--reject", action="store_true")
    gp.set_defaults(func=cmd_guarantee)

    sub.add_parser("status", help="查看各柜持有与在途交接").set_defaults(func=cmd_status)

    hp = sub.add_parser("handover", help="发起交接（封套进入在途，出具回单）")
    hp.add_argument("envelope")
    hp.add_argument("--from", dest="frm", required=True)
    hp.add_argument("--to", required=True)
    hp.add_argument("--at", help="事件时刻（HH:MM 或 ISO），缺省取当前时钟")
    hp.set_defaults(func=cmd_handover)

    rp = sub.add_parser("receive", help="接收方签收回单，或撤销交接")
    rp.add_argument("receipt")
    rp.add_argument("--as", dest="as_custodian")
    rp.add_argument("--cancel", action="store_true")
    rp.add_argument("--at", help="事件时刻（HH:MM 或 ISO）")
    rp.set_defaults(func=cmd_receive)

    dpv = sub.add_parser("delivery", help="凭原回单号查最终实交（待办/拿卷/旧联重达三态）")
    dpv.add_argument("receipt")
    dpv.set_defaults(func=cmd_delivery)

    ev = sub.add_parser("evidence", help="对已实交回单签发给签发台的交接证据")
    ev.add_argument("receipt")
    ev.add_argument("--at")
    ev.set_defaults(func=cmd_evidence)

    # ----- 签发台 -----
    qp = sub.add_parser("quota", help="设置本班长保额度（确定保障份数）")
    qp.add_argument("total", type=int)
    qp.set_defaults(func=cmd_quota)

    cap = sub.add_parser("calibration", help="登记接任人校准结果")
    cap.add_argument("custodian")
    cap.add_argument("--passed", action="store_true")
    cap.add_argument("--failed", action="store_true")
    cap.add_argument("--at", required=True)
    cap.set_defaults(func=cmd_calibration)

    iap = sub.add_parser("insurer-auth", help="登记/停用承保人许可")
    iap.add_argument("auth_id")
    iap.add_argument("--custodian")
    iap.add_argument("--site")
    iap.add_argument("--valid-from", dest="valid_from")
    iap.add_argument("--valid-to", dest="valid_to")
    iap.add_argument("--revoke", action="store_true")
    iap.add_argument("--at")
    iap.set_defaults(func=cmd_insurer_auth)

    wap = sub.add_parser("written-auth", help="登记前任书面过渡授权（限定卷/地点/窗口）")
    wap.add_argument("auth_id")
    wap.add_argument("--custodian", required=True)
    wap.add_argument("--site", required=True)
    wap.add_argument("--volumes", nargs="+", required=True)
    wap.add_argument("--valid-from", dest="valid_from", required=True)
    wap.add_argument("--valid-to", dest="valid_to", required=True)
    wap.add_argument("--at")
    wap.set_defaults(func=cmd_written_auth)

    bp = sub.add_parser("binder", help="开过渡临时承诺（实交证据+书面授权，不占长保额度）")
    bp.add_argument("volume")
    bp.add_argument("--evidence", required=True)
    bp.add_argument("--auth-id", dest="auth_id", required=True)
    bp.add_argument("--at", required=True)
    bp.set_defaults(func=cmd_binder)

    up = sub.add_parser("underwrite", help="开确定保障（证据+校准+许可+额度，凭据相合才生效）")
    up.add_argument("volume")
    up.add_argument("--evidence", required=True)
    up.add_argument("--auth-id", dest="auth_id", required=True)
    up.add_argument("--at", required=True)
    up.set_defaults(func=cmd_underwrite)

    clp = sub.add_parser("claim", help="合规伤损申报（每卷各自编号，迟报照实登记）")
    clp.add_argument("claim_no")
    clp.add_argument("volume")
    clp.add_argument("--custodian", required=True)
    clp.add_argument("--site", required=True)
    clp.add_argument("--event-at", dest="event_at", required=True)
    clp.add_argument("--reported-at", dest="reported_at", required=True)
    clp.add_argument("--amount", type=int, required=True)
    clp.add_argument("--evidence")
    clp.set_defaults(func=cmd_claim)

    adj = sub.add_parser("adjudicate", help="按事故时刻断点判定：赔入保/保留待核/不赔")
    adj.add_argument("claim_id")
    adj.add_argument("--at", required=True)
    adj.set_defaults(func=cmd_adjudicate)

    atp = sub.add_parser("attach-evidence", help="待办补证：晚到实交证据合龙到既有申报")
    atp.add_argument("claim_id")
    atp.add_argument("--evidence", required=True)
    atp.add_argument("--at", required=True)
    atp.set_defaults(func=cmd_attach_evidence)

    clz = sub.add_parser("close-pending", help="待核结案不赔，预留款原路退回")
    clz.add_argument("claim_id")
    clz.add_argument("--reason", required=True)
    clz.add_argument("--at", required=True)
    clz.set_defaults(func=cmd_close_pending)

    cov = sub.add_parser("coverage", help="查某时刻实际覆盖")
    cov.add_argument("volume")
    cov.add_argument("--custodian", required=True)
    cov.add_argument("--site", required=True)
    cov.add_argument("--at", required=True)
    cov.set_defaults(func=cmd_coverage)

    sub.add_parser("funds", help="查已承担费用去向与额度余额").set_defaults(func=cmd_funds)

    cp = sub.add_parser("recover", help="以到场保管人的实有份恢复指定卷")
    cp.add_argument("volume")
    cp.add_argument("--custodians", nargs="+", required=True)
    cp.set_defaults(func=cmd_recover)

    op = sub.add_parser("order", help="凭恢复单号查回交给档主的页面")
    op.add_argument("order_id")
    op.set_defaults(func=cmd_order)

    dp = sub.add_parser("demo", help="运行任务规定的全套演练")
    dp.set_defaults(func=cmd_demo)
    dip = sub.add_parser("demo-insurance", help="运行接任班次保管保障时间线演练")
    dip.set_defaults(func=cmd_demo_insurance)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
