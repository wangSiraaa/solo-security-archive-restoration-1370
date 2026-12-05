#!/usr/bin/env python3
"""挂在起始提交（0d37f9e）的 Git 工作树上，核对“正常签收 + 同一签收再次送达”。

做法：
- 基线工作树 .worktrees/baseline 固定在起始提交，永不前进（git worktree add --detach 0d37f9e）；
- 同一套脚本在基线代码与当前修复代码上各跑一遍，各自使用独立临时账本，互不污染；
- 基线：第二次送达抛 ValueError（非幂等），回单无再次送达留痕；
- 修复：第二次送达幂等成功，封套不重复移交，凭原回单号可查 delivered/redelivered 三态。

用法：python scripts/verify_handover_worktree.py
"""

import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE = os.path.join(REPO, ".worktrees", "baseline")
PINNED_COMMIT = "0d37f9e"

# 在目标工作树内执行的核对代码：读环境变量 ROOT 取账本目录
# 同一份探针同时兼容基线（无 at 参数、无 get_delivery）与修复版。
PROBE = r"""
import inspect, os, sys, json
sys.path.insert(0, os.getcwd())
from archive_coop.storage import Storage
from archive_coop.cabinet import IssuingCabinet
from archive_coop.policy import SITE_RECOVERY

root = os.environ["ROOT"]
st = Storage(root)
cab = IssuingCabinet(st)
cab.seal_volume("V1", [(1, "页一")], SITE_RECOVERY)
env_id = st.load_ledger()["custodians"]["东甲"]["envelopes"][0]

def accepts_at(fn):
    return "at" in inspect.signature(fn).parameters

kw = {"at": "15:59"} if accepts_at(cab.start_handover) else {}
rcp = cab.start_handover(env_id, "东甲", "东乙", **kw)
rid = rcp["receipt_id"]
kw = {"at": "16:00"} if accepts_at(cab.sign_handover) else {}
cab.sign_handover(rid, "东乙", **kw)
holder_after_first = st.read_envelope(env_id)["holder"]
try:
    kw = {"at": "16:05"} if accepts_at(cab.sign_handover) else {}
    cab.sign_handover(rid, "东乙", **kw)
    second = "idempotent_ok"
except ValueError as exc:
    second = f"raised:{exc}"
receipt = st.read_receipt(rid)
out = {
    "holder_after_first": holder_after_first,
    "second_delivery": second,
    "redeliveries": len(receipt.get("redeliveries", [])),
    "has_delivery_lookup": hasattr(cab, "get_delivery"),
    "delivery_state": cab.delivery_state(rid) if hasattr(cab, "delivery_state") else None,
    "holder_now": st.read_envelope(env_id)["holder"],
    "custodian_entries": st.load_ledger()["custodians"]["东乙"]["envelopes"].count(env_id),
}
print("JSON_RESULT=" + json.dumps(out, ensure_ascii=False))
"""


def run_in(worktree: str) -> dict:
    if not os.path.isdir(worktree):
        raise SystemExit(f"工作树不存在：{worktree}（先 git worktree add --detach {worktree} {PINNED_COMMIT}）")
    with tempfile.TemporaryDirectory(prefix="wtprobe_") as root:
        env = dict(os.environ, ROOT=root, PYTHONPATH=worktree)
        proc = subprocess.run(
            [sys.executable, "-c", PROBE], cwd=worktree, env=env,
            capture_output=True, text=True,
        )
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr)
        raise SystemExit(f"探针在 {worktree} 执行失败")
    line = next(l for l in proc.stdout.splitlines() if l.startswith("JSON_RESULT="))
    return json.loads(line[len("JSON_RESULT="):])


def main() -> None:
    print(f"基线工作树（固定在起始提交 {PINNED_COMMIT}）：{BASELINE}")
    head = subprocess.run(["git", "-C", BASELINE, "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    print(f"基线 HEAD = {head}（期望 {PINNED_COMMIT}）")
    assert head == PINNED_COMMIT, "基线工作树已离开起始提交，核对无意义"

    base = run_in(BASELINE)
    fixed = run_in(REPO)
    print("\n--- 基线（起始提交原始代码）---")
    print(json.dumps(base, ensure_ascii=False, indent=2))
    print("\n--- 修复后（当前工作树）---")
    print(json.dumps(fixed, ensure_ascii=False, indent=2))

    ok = True
    print("\n判定：")
    if base["second_delivery"].startswith("raised:"):
        print("  ✔ 基线复现缺陷：同一签收再次送达直接报错 ——", base["second_delivery"])
    else:
        ok = False
        print("  ✘ 基线未复现预期缺陷")
    if fixed["second_delivery"] == "idempotent_ok":
        print("  ✔ 修复后再次送达幂等成功，不抛错")
    else:
        ok = False
        print("  ✘ 修复后仍报错：", fixed["second_delivery"])
    if fixed["redeliveries"] == 1 and fixed["delivery_state"] == "redelivered":
        print("  ✔ 旧联重达留痕 1 条，三态查询 = redelivered")
    else:
        ok = False
    if fixed["holder_now"] == "东乙" and fixed["custodian_entries"] == 1:
        print("  ✔ 封套只移交一次，接任人柜存无重复条目")
    else:
        ok = False
    if fixed["has_delivery_lookup"]:
        print("  ✔ 最终实交可凭原回单号查取（get_delivery）")
    else:
        ok = False
    print("\n结果：", "全部符合" if ok else "存在不符")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
