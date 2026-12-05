"""独立签发台（UnderwritingDesk）：模拟保管保障的承保与当班赔付登记。

与开封柜（IssuingCabinet）的边界：
- 开封柜只对“已实交”的回单签证据（接任人交替、授权地点、当时掌物），卷钥不出柜；
- 签发台不碰任何封套/份额，独立掌管四本账：合格校准、长保额度、承保人书面授权、赔付登记。
  凭据相合（证据摘要通过 + 事实齐备）才真正开一份模拟保管保障。

两类保障（独立事实不同）：
1. 过渡临时承诺 BINDER（待保前的有据承诺）：
   需要的独立事实——实交证据 + 覆盖事发地点与时段的有效书面授权（bridge authorization）。
   不消耗长保额度、不要求新校准；随授权到期而止。
2. 确定保障 POLICY（已生效长保）：
   需要的独立事实——实交证据 + 接任人的新合格校准 + 有效承保人许可 + 一份未占的长保额度。
   生效起点取“实交时刻 / 校准时刻 / 许可生效时刻”的最晚者，绝不早于任一事实成立时刻。

铁律（任务约束）：
- 不允许事后把保额补到无权覆盖的时段：事故时刻早于任何在保记录起点的，一律不赔（追溯禁止）。
- 只让“实交晚过适用期”：晚到的签收只能按证据上的实交时刻入保，不能把生效时间前移。
- 领取人允许合法待办：事故先到、保障后合龙的，先记 PENDING（占预留款），合龙后再判；
  最终确认无保障的，预留款原路退回额度池。
- 已掌物的人仍可真无保障：停掉接任人的保障许可，或占完长保额度，手里有卷也得不到赔付。
"""

from .cabinet import _new_id, _ts


def _minute_ts(at: str) -> str:
    """规整到整分钟：HH:MM 或 ISO 都截断到分钟（秒=00），保证断点比较只看分钟。"""
    ts = _ts(at)
    # ISO 形如 2026-12-05T16:08:47 -> 2026-12-05T16:08:00
    if len(ts) >= 16 and ts[10] == "T":
        return ts[:16] + ":00"
    return ts

# 保障种类
BINDER = "BINDER"        # 过渡临时承诺（授权窗口内）
POLICY = "POLICY"        # 确定保障（长保，占额度）

# 理赔判定
CLAIM_PAID = "PAID"                  # 赔入保
CLAIM_PENDING = "PENDING"            # 保留待核（占预留款）
CLAIM_DENIED = "DENIED"              # 不赔
CLAIM_CLOSED = "CLOSED_NO_COVER"     # 待核后确认无保障，结案不赔

# 不赔原因码
REASON_BEFORE_EFFECTIVE = "事故时点早于任何在保起点（禁止追溯生效）"
REASON_NO_COVERAGE = "事故时点无任何在保记录（授权窗口外且确定保障未合龙）"
REASON_NO_PERMIT = "承保人许可已停，接任人不再有保障资格"
REASON_QUOTA_EXHAUSTED = "长保额度已占完，无法开出确定保障"
REASON_EVIDENCE_LATE = "实交证据晚到，且事故发生在证据所证实交时刻之前"

# 资金科目
FUND_QUOTA = "quota_pool"     # 长保额度池（可占用/释放）
FUND_CLAIM = "claim_fund"     # 赔付资金池（预留/赔付/退回）


class UnderwritingError(Exception):
    pass


class UnderwritingDesk:
    """签发台：只认独立事实与证据，不持有任何开封材料。"""

    def __init__(self, storage, cabinet):
        self.storage = storage
        self.cabinet = cabinet
        self.ledger = storage.load_ledger()
        self._ensure_sections()

    def _ensure_sections(self) -> None:
        """旧账本平滑升级：补齐签发台各本账。"""
        led = self.ledger
        led.setdefault("calibrations", {})        # custodian -> 最新合格校准记录
        led.setdefault("insurer_authorizations", {})  # auth_id -> 承保人许可
        led.setdefault("written_authorizations", {})  # auth_id -> 书面过渡授权
        led.setdefault("evidence_index", [])
        led.setdefault("binders", {})             # binder_id -> 临时承诺
        led.setdefault("policies", {})            # policy_id -> 确定保障
        led.setdefault("pending_items", {})       # item_id -> 待保/待核事项
        led.setdefault("claims", {})              # claim_id -> 伤损申报
        led.setdefault("fund_movements", [])      # 每一笔资金去向，可逐笔追溯
        led.setdefault("quota_pool", {"total": 0, "reserved": 0, "consumed": 0})

    def _refresh(self) -> None:
        """重读账本：开封柜（证据/交接）与签发台在同一文件上分别写，读前先同步。"""
        self.ledger = self.storage.load_ledger()
        self._ensure_sections()

    # 账本写入统一走文件锁内读-改-写（与开封柜同款跨进程锁）
    def _commit(self, fn):
        with self.storage.ledger_lock():
            self.ledger = self.storage.load_ledger()
            self._ensure_sections()
            result = fn()
            self.storage.save_ledger(self.ledger)
            return result

    # ---------------- 独立事实登记 ----------------
    def register_calibration(self, custodian: str, passed: bool, at: str) -> dict:
        """登记一次校准结果（合格才入有效校准账）。"""
        rec = {
            "custodian": custodian,
            "passed": bool(passed),
            "at": _minute_ts(at),
            "calibration_id": _new_id("CAL"),
        }

        def work():
            if passed:
                self.ledger["calibrations"][custodian] = rec
            return rec

        return self._commit(work)

    def calibration_at(self, custodian: str, at: str) -> dict | None:
        """该接任人在 at 时刻是否已有“合格且不晚于 at”的校准。"""
        self._refresh()
        rec = self.ledger["calibrations"].get(custodian)
        if rec and rec["passed"] and rec["at"] <= _minute_ts(at):
            return rec
        return None

    def register_insurer_authorization(
        self, auth_id: str, custodian: str, site: str, valid_from: str,
        valid_to: str | None = None, at: str | None = None,
    ) -> dict:
        """承保人许可：地点 + 接任人 + 有效期；可被停（revoke）。"""
        rec = {
            "auth_id": auth_id, "custodian": custodian, "site": site,
            "valid_from": _minute_ts(valid_from), "valid_to": _minute_ts(valid_to) if valid_to else None,
            "status": "active", "registered_at": _minute_ts(at),
        }

        def work():
            self.ledger["insurer_authorizations"][auth_id] = rec
            return rec

        return self._commit(work)

    def revoke_insurer_authorization(self, auth_id: str, at: str) -> dict:
        """停掉接任人的保障许可：已生效保障对“停用之后”的事故不再赔。"""

        def work():
            rec = self.ledger["insurer_authorizations"][auth_id]
            rec["status"] = "revoked"
            rec["revoked_at"] = _minute_ts(at)
            return rec

        return self._commit(work)

    def _active_insurer_auth(self, custodian: str, site: str, at: str) -> dict | None:
        self._refresh()
        ts = _minute_ts(at)
        for rec in self.ledger["insurer_authorizations"].values():
            if (rec["custodian"] == custodian and rec["site"] == site
                    and rec["status"] == "active"
                    and rec["valid_from"] <= ts
                    and (rec["valid_to"] is None or rec["valid_to"] >= ts)):
                return rec
        return None

    def register_written_authorization(
        self, auth_id: str, custodian: str, site: str, volumes: list[str],
        valid_from: str, valid_to: str, at: str | None = None,
    ) -> dict:
        """前任在有效书面授权内的过渡安排：限定卷、地点与窗口（16:00–16:06 这类）。"""
        rec = {
            "auth_id": auth_id, "custodian": custodian, "site": site,
            "volumes": list(volumes),
            "valid_from": _minute_ts(valid_from), "valid_to": _minute_ts(valid_to),
            "registered_at": _minute_ts(at), "status": "active",
        }

        def work():
            self.ledger["written_authorizations"][auth_id] = rec
            return rec

        return self._commit(work)

    def _active_written_auth(self, volume_id: str, custodian: str, site: str, at: str) -> dict | None:
        self._refresh()
        ts = _minute_ts(at)
        for rec in self.ledger["written_authorizations"].values():
            if (rec["status"] == "active" and volume_id in rec["volumes"]
                    and rec["custodian"] == custodian and rec["site"] == site
                    and rec["valid_from"] <= ts <= rec["valid_to"]):
                return rec
        return None

    def set_quota(self, total_long_term: int) -> dict:
        """本班长保额度：只有若干份确定保障可开（任务里为一份）。"""

        def work():
            self.ledger["quota_pool"]["total"] = total_long_term
            return dict(self.ledger["quota_pool"])

        return self._commit(work)

    def _quota_available(self) -> int:
        self._refresh()
        q = self.ledger["quota_pool"]
        return q["total"] - q["reserved"] - q["consumed"]

    # ---------------- 实交证据核验 ----------------
    def ingest_evidence(self, evidence_id: str) -> dict:
        """读入开封柜出具的证据并复核摘要，防伪造/篡改。"""
        evidence = self.storage.read_evidence(evidence_id)
        import hashlib
        import json as _json
        digest = hashlib.sha256(
            _json.dumps(evidence["payload"], ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        if digest != evidence["digest"]:
            raise UnderwritingError(f"证据 {evidence_id} 摘要不符，拒认")
        return evidence

    # ---------------- 过渡临时承诺（待保前的有据承诺） ----------------
    def open_binder(
        self, volume_id: str, evidence_id: str, written_auth_id: str, at: str,
    ) -> dict:
        """开过渡临时承诺。独立事实：实交证据 + 有效书面授权；不占长保额度、不要求校准。"""
        ts = _minute_ts(at)
        self._refresh()
        evidence = self.ingest_evidence(evidence_id)
        p = evidence["payload"]
        if p["volume_id"] != volume_id:
            raise UnderwritingError("证据卷号与申请卷不符")
        auth = self.ledger["written_authorizations"].get(written_auth_id)
        if auth is None:
            raise UnderwritingError("没有该书面过渡授权")
        if not (auth["valid_from"] <= ts <= auth["valid_to"]):
            raise UnderwritingError("申请时刻已在书面授权窗口外，不能开过渡承诺")
        if volume_id not in auth["volumes"] or p["successor"] != auth["custodian"] or p["site"] != auth["site"]:
            raise UnderwritingError("书面授权的卷/接任人/地点与证据不合")

        binder = {
            "binder_id": _new_id("BND"),
            "kind": BINDER,
            "volume_id": volume_id,
            "evidence_id": evidence_id,
            "written_auth_id": written_auth_id,
            "successor": p["successor"],
            "site": p["site"],
            "effective_from": max(ts, p["delivered_at"]),  # 不早于实交
            "effective_to": auth["valid_to"],              # 随授权窗口止
            "opened_at": ts,
            "consumes_long_term_quota": False,
            "status": "active",
        }

        def work():
            self.ledger["binders"][binder["binder_id"]] = binder
            return binder

        return self._commit(work)

    # ---------------- 确定保障（凭据相合才真开） ----------------
    def underwrite_policy(
        self, volume_id: str, evidence_id: str, insurer_auth_id: str, at: str,
    ) -> dict:
        """开确定保障。四项独立事实缺一不可，生效起点取三者最晚，绝不追溯。"""
        ts = _minute_ts(at)
        self._refresh()
        evidence = self.ingest_evidence(evidence_id)
        p = evidence["payload"]
        if p["volume_id"] != volume_id:
            raise UnderwritingError("证据卷号与申请卷不符")

        cal = self.calibration_at(p["successor"], ts)
        if cal is None:
            raise UnderwritingError("接任人没有不晚于当前时刻的合格校准，确定保障不能生效")
        insurer = self._active_insurer_auth(p["successor"], p["site"], ts)
        if insurer is None or insurer["auth_id"] != insurer_auth_id:
            raise UnderwritingError("承保人许可缺失/已停/地点不合，不能开确定保障")
        if self._quota_available() < 1:
            raise UnderwritingError(REASON_QUOTA_EXHAUSTED)

        effective_from = max(ts, p["delivered_at"], cal["at"], insurer["valid_from"])
        policy = {
            "policy_id": _new_id("POL"),
            "kind": POLICY,
            "volume_id": volume_id,
            "evidence_id": evidence_id,
            "insurer_auth_id": insurer_auth_id,
            "calibration_id": cal["calibration_id"],
            "successor": p["successor"],
            "site": p["site"],
            "effective_from": effective_from,   # 晚于/等于全部事实时刻
            "opened_at": ts,
            "consumes_long_term_quota": True,
            "status": "in_force",
        }

        def work():
            if self._quota_available() < 1:
                raise UnderwritingError(REASON_QUOTA_EXHAUSTED)
            self.ledger["quota_pool"]["consumed"] += 1
            self._move(FUND_QUOTA, FUND_QUOTA, 1, ts,
                       f"确定保障 {policy['policy_id']} 占用一份长保额度（卷 {volume_id}）")
            self.ledger["policies"][policy["policy_id"]] = policy
            return policy

        return self._commit(work)

    # ---------------- 在保判定（按事故时刻，不看申报时刻） ----------------
    def _binder_on(self, volume_id: str, successor: str, site: str, ts: str) -> dict | None:
        for b in self.ledger["binders"].values():
            if (b["volume_id"] == volume_id and b["successor"] == successor
                    and b["site"] == site and b["status"] == "active"
                    and b["effective_from"] <= ts <= b["effective_to"]):
                return b
        return None

    def _policy_on(self, volume_id: str, successor: str, site: str, ts: str) -> dict | None:
        for pol in self.ledger["policies"].values():
            if (pol["volume_id"] == volume_id and pol["successor"] == successor
                    and pol["site"] == site and pol["status"] == "in_force"
                    and pol["effective_from"] <= ts):
                # 许可在事故时刻已停：确定保障对该事故失去承保资格
                auth = self.ledger["insurer_authorizations"][pol["insurer_auth_id"]]
                if auth["status"] == "revoked" and auth["revoked_at"] <= ts:
                    continue
                return pol
        return None

    def coverage_at(self, volume_id: str, successor: str, site: str, at: str) -> dict:
        """查某时刻实际覆盖：返回在保记录或 None（待保/无保）。"""
        self._refresh()
        ts = _minute_ts(at)
        pol = self._policy_on(volume_id, successor, site, ts)
        if pol:
            return {"covered": True, "by": POLICY, "record_id": pol["policy_id"], "at": ts}
        bnd = self._binder_on(volume_id, successor, site, ts)
        if bnd:
            return {"covered": True, "by": BINDER, "record_id": bnd["binder_id"], "at": ts}
        return {"covered": False, "by": None, "record_id": None, "at": ts}

    # ---------------- 伤损申报与理赔 ----------------
    def file_claim(
        self, claim_no: str, volume_id: str, successor: str, site: str,
        event_at: str, amount: int, reported_at: str, evidence_id: str | None = None,
    ) -> dict:
        """合规事故申请入口：每卷各自一个申报编号；迟报（reported 晚于 event）照实登记。"""
        event_ts, report_ts = _minute_ts(event_at), _minute_ts(reported_at)
        claim = {
            "claim_id": _new_id("CLM"),
            "claim_no": claim_no,
            "volume_id": volume_id,
            "successor": successor,
            "site": site,
            "event_at": event_ts,
            "reported_at": report_ts,
            "late_reported": report_ts > event_ts,
            "amount": amount,
            "evidence_id": evidence_id,
            "decision": None,
            "decision_reason": None,
            "reserve_movement_id": None,
            "payout_movement_id": None,
            "fund_trail": [],
        }

        def work():
            self.ledger["claims"][claim["claim_id"]] = claim
            return claim

        return self._commit(work)

    def adjudicate(self, claim_id: str, at: str) -> dict:
        """对一笔申报按“事故时刻”断点判定：赔入保 / 保留待核 / 不赔。"""
        self._refresh()
        ts = _minute_ts(at)
        claim = self.ledger["claims"][claim_id]
        event_ts = claim["event_at"]

        pol = self._policy_on(claim["volume_id"], claim["successor"], claim["site"], event_ts)
        if pol:
            return self._pay(claim, pol, POLICY, ts)

        bnd = self._binder_on(claim["volume_id"], claim["successor"], claim["site"], event_ts)
        if bnd:
            return self._pay(claim, bnd, BINDER, ts)

        # 事故时刻无在保：先看是否仍有事后合龙的合法待办（领取人允许合法待办）
        # 若已附证据且证据证实“实交晚于事故”，则属无权覆盖时段，禁止追溯：
        # 已预留的案子保留 PENDING，交给 close_pending 结案并原路退回预留款；未预留的直接拒。
        evidence = None
        if claim.get("evidence_id"):
            evidence = self.ingest_evidence(claim["evidence_id"])
        if evidence and event_ts < evidence["payload"]["delivered_at"]:
            if claim["decision"] == CLAIM_PENDING:
                claim["decision_reason"] = REASON_EVIDENCE_LATE
                return claim  # 维持待核，由 close_pending 带原因结案退预留
            return self._deny(claim, REASON_EVIDENCE_LATE, ts)

        # 授权窗口外、确定保障又未合龙：保留待核并预留赔付资金
        return self._pend(claim, ts)

    def attach_evidence(self, claim_id: str, evidence_id: str, at: str) -> dict:
        """待办补证：晚到的实交证据合龙到既有申报，再由 adjudicate 重新定断点。"""
        self.ingest_evidence(evidence_id)  # 先验摘要，伪造证据进不了账

        def work():
            claim = self.ledger["claims"][claim_id]
            claim["evidence_id"] = evidence_id
            claim["evidence_attached_at"] = _minute_ts(at)
            self.ledger["claims"][claim_id] = claim
            return claim

        return self._commit(work)

    def _pay(self, claim: dict, record: dict, kind: str, ts: str) -> dict:
        claim["decision"] = CLAIM_PAID
        claim["decision_reason"] = f"事故时点在 {kind} {record['binder_id' if kind == BINDER else 'policy_id']} 在保期内"
        claim["decided_at"] = ts

        def work():
            mid = self._move(FUND_CLAIM, FUND_CLAIM, claim["amount"], ts,
                             f"赔付 {claim['claim_no']}（卷 {claim['volume_id']}，由 {kind} 承保）",
                             outflow=True)
            claim["payout_movement_id"] = mid
            claim["fund_trail"].append(mid)
            self.ledger["claims"][claim["claim_id"]] = claim
            return claim

        return self._commit(work)

    def _pend(self, claim: dict, ts: str) -> dict:
        if claim["decision"] == CLAIM_PENDING:
            return claim  # 重判仍无保障：维持原待核与原预留，不重复扣款
        claim["decision"] = CLAIM_PENDING
        claim["decision_reason"] = REASON_NO_COVERAGE
        claim["decided_at"] = ts

        def work():
            mid = self._move(FUND_CLAIM, FUND_CLAIM, claim["amount"], ts,
                             f"预留待核 {claim['claim_no']}（卷 {claim['volume_id']}）",
                             reserve=True)
            claim["reserve_movement_id"] = mid
            claim["fund_trail"].append(mid)
            self.ledger["claims"][claim["claim_id"]] = claim
            item = {
                "item_id": _new_id("PEN"),
                "claim_id": claim["claim_id"],
                "volume_id": claim["volume_id"],
                "event_at": claim["event_at"],
                "status": "waiting_cover_evidence",
                "opened_at": ts,
            }
            self.ledger["pending_items"][item["item_id"]] = item
            claim["pending_item_id"] = item["item_id"]
            return claim

        return self._commit(work)

    def _deny(self, claim: dict, reason: str, ts: str) -> dict:
        claim["decision"] = CLAIM_DENIED
        claim["decision_reason"] = reason
        claim["decided_at"] = ts

        def work():
            self.ledger["claims"][claim["claim_id"]] = claim
            return claim

        return self._commit(work)

    def close_pending(self, claim_id: str, reason: str, at: str) -> dict:
        """待核事项合龙失败（额度占完/许可停/确认无保）：结案不赔，预留款原路退回。"""

        def work():
            claim = self.ledger["claims"][claim_id]
            if claim["decision"] != CLAIM_PENDING:
                raise UnderwritingError("该申报不在待核状态")
            claim["decision"] = CLAIM_CLOSED
            claim["decision_reason"] = reason
            claim["closed_at"] = _minute_ts(at)
            if claim.get("reserve_movement_id"):
                back = self._move(FUND_CLAIM, FUND_CLAIM, claim["amount"], _minute_ts(at),
                                  f"退回预留 {claim['claim_no']}：{reason}", reserve_release=True)
                claim["fund_trail"].append(back)
            if claim.get("pending_item_id"):
                self.ledger["pending_items"][claim["pending_item_id"]]["status"] = "closed_no_cover"
            self.ledger["claims"][claim_id] = claim
            return claim

        return self._commit(work)

    # ---------------- 资金去向 ----------------
    def _move(self, src: str, dst: str, amount: int, ts: str, memo: str,
              outflow=False, reserve=False, reserve_release=False) -> str:
        mid = _new_id("MOV")
        movement = {
            "movement_id": mid, "at": ts, "src": src, "dst": dst,
            "amount": amount, "memo": memo,
            "outflow": outflow, "reserve": reserve, "reserve_release": reserve_release,
        }
        self.ledger["fund_movements"].append(movement)
        if reserve:
            self.ledger["quota_pool"]["reserved"] += 0  # 预留走赔付资金池，不动长保额度计数
        if reserve_release:
            pass
        return mid

    def fund_trail(self) -> dict:
        """查已承担费用的去处：逐笔流水 + 两个科目余额。"""
        self._refresh()
        movements = self.ledger["fund_movements"]
        paid_out = sum(m["amount"] for m in movements if m["outflow"])
        reserved = sum(m["amount"] for m in movements if m["reserve"])
        released = sum(m["amount"] for m in movements if m["reserve_release"])
        q = self.ledger["quota_pool"]
        return {
            "movements": movements,
            "claim_fund": {"paid_out": paid_out, "reserved_now": reserved - released,
                           "released_back": released},
            "long_term_quota": {"total": q["total"], "consumed": q["consumed"],
                                "available": self._quota_available()},
        }

    def get_claim(self, claim_id: str) -> dict:
        self._refresh()
        return self.ledger["claims"][claim_id]
