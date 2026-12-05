# 档案合作社：本地发份柜与恢复工作台

四名保管人（东库：东甲、东乙；西库：西甲、西乙），各人一只柜。封卷时由可信
**开封柜（IssuingCabinet）** 生成卷钥并按门限分发份额；恢复时由柜外
**恢复工作台（Workbench）** 收集实有封套、委托柜内合份，再从实际卷副本取页核对。

## 模块

| 文件 | 职责 |
| --- | --- |
| `gf256.py` | GF(2⁸)（Rijndael 多项式 0x11b，生成元 3）四则运算与拉格朗日插值 |
| `secretshare.py` | GF(256) 上逐字节 Shamir 门限份；同份位重复自动去重 |
| `crypto.py` | 页内容摘要 sha256（绑定卷号+页号）、页级 HMAC-SHA256 标签 |
| `storage.py` | 原子写 JSON、封套/回单/封存页/清单分目录、跨进程账本文件锁 |
| `cabinet.py` | 可信开封柜：封卷发行、交接回单、补发换代、柜内合份；卷钥不出柜 |
| `workbench.py` | 柜外恢复台：只收实有份、从副本取页、双重核对、落恢复单 |
| `policy.py` | 两种互斥保障单（SITE_RECOVERY 2-of-4 / SPLIT_SITE 3-of-4） |
| `underwriting.py` | 独立签发台：校准/长保额度/承保人许可/赔付登记四本账，开临时承诺与确定保障，按事故时刻断点理赔 |
| `insurance_demo.py` | 接任班次保管保障时间线演练（27 项断言，16:00–16:14） |
| `cli.py` | 普通入口 |
| `demo.py` | 任务规定的全套演练（33 项断言） |
| `scripts/verify_handover_worktree.py` | 固定在起始提交的 Git 工作树上核对交接幂等修复（基线 vs 修复） |

## 关键边界（对应任务约束）

1. **门限即底线**：门限 ≥ 2，任何单人只有 1 份，不能独自开卷。
2. **两份回单/两只盒子/两名到场人 ≠ 两份材料**：合份按封套唯一 ID 与份位去重；
   回单只是交接凭证，在途封套 `status=in_transit`，不计入任何一方柜存。
3. **柜外没有原钥**：卷钥在柜内内存生成，永不写入磁盘（可用 `grep -rl key data/` 验证）；
   工作台只能提交实有封套，合份结果仅用于页标签核验，不存在“测试原钥”入口。
4. **页必须从实际副本取且双重核对**：摘要清单（防串卷/换页）+ 当前代 HMAC 标签与代际
   （防旧页顶替）。任一不过，该页进 `failed_pages`，不能签“两页均已恢复”。
5. **旧版份额照实登记**：补发换代后旧封套标 `superseded` 并保留 `still_held_by` 留痕，
   旧份不能开新卷；跨卷份额在补发与合份两处都被拒，不能拿别卷新份补本卷。
6. **两种保证互斥**：
   - `SITE_RECOVERY`（2-of-4）：西库断线东库可自力恢复；但东库整批交管时代管方拿齐 2 份可开卷。
   - `SPLIT_SITE`（3-of-4）：任一处只拿 2 份都不足门限，整库交管安全；但西库断线时东库无法独力恢复。
   - 同一静态份额配置里两个方向相反，保障单只能二选一，档主签收或退件。
7. **在途材料的灾备承诺**：交接未签收前该份位从有效柜存剔除，只按“缺这一份”评估态势。

## 交接签收的幂等与三态（接任保管人场景）

`sign_handover` 对“同一签收再次送达”是幂等的，回单上区分三种独立事实：

- **接到待办（todo）**：回单 pending，封套在途，未实交；不能签发实交证据。
- **实际拿卷（delivered）**：首次签收，封套真正进入接任人柜存一次，记 `physical_delivery`。
- **重新收到旧联（redelivered）**：回单已 completed 后再次送达，**不移动封套、不改 holder、不重复
  追加柜存**，只在 `redeliveries` 留痕。
- 最终实交始终可凭**原回单号** `delivery RCP_xxx`（`get_delivery`）查取；证据经
  `evidence RCP_xxx`（`issue_handover_evidence`）签发，含接任人交替、授权地点、当时掌物与摘要。

修复前（起始提交 `0d37f9e`）第二次送达直接抛 `ValueError: 回单不在待签收状态`。用固定在该提交的
工作树核对：

```bash
git worktree add --detach .worktrees/baseline 0d37f9e   # 已建好则跳过
python scripts/verify_handover_worktree.py
```

## 独立签发台（`underwriting.py`）

签发台不碰任何封套/份额，与开封柜只通过**实交证据文件**（`evidence/EVD_*.json`，带 sha256 摘要）
衔接，独立掌管四本账：合格校准、长保额度、承保人许可、赔付登记。

| 保障 | 需要的独立事实 | 占长保额度 | 生效/终止 |
| --- | --- | --- | --- |
| 过渡临时承诺 `BINDER` | 实交证据 + 覆盖卷/地点/窗口的有效书面授权 | 否 | 不早于实交，随授权窗口止（如 16:00–16:06） |
| 确定保障 `POLICY` | 实交证据 + 接任人新合格校准 + 有效承保人许可 + 一份未占额度 | 是 | 生效 = max(实交, 校准, 许可, 申请)，绝不追溯 |

理赔按**事故时刻**（不是申报时刻）定断点，迟报照实登记但不改变断点：

- 事故时刻有 BINDER/POLICY 在保 → `PAID` 赔入保；
- 无在保但可合法待办 → `PENDING` 预留赔付资金，待证据/保障合龙再判（`attach-evidence` 补证）；
- 证实事故早于实交/生效（无权覆盖时段）→ 禁止追溯，`close-pending` 结案不赔、预留款原路退回；
- 长保额度占完，或承保人许可被停 → 已掌物的人仍**真无保障**，只能待核后结案。
- 每笔赔付/预留/退回都落 `fund_movements`，`funds` 可查已承担费用去向与额度余额。

### 接任班次时间线演练

```bash
python -m archive_coop.cli --root ./archive_insurance demo-insurance   # 27 项断言
```

关键断点：16:00 实接 VA 并开临时承诺；16:03 事故 16:20 迟报仍赔；16:04 VB 交运截止但仍在途；
16:07 授权窗口外、校准未到的空档只待核；16:08 校准到、VA 确定保障合龙生效；16:10 VB 迟报签收
（实交晚于 16:07 事故）禁止追溯；唯一份长保额度被 VA 占完，VB 已掌物仍无保障；16:13 停许可后
16:14 事故同样不赔。

## 运行

```bash
# 全套演练（含西库失联、东库交管、回单顶替失败、旧页顶替、跨进程查单）
python -m archive_coop.cli --root ./archive_data demo

# 接任班次保管保障时间线演练（交接幂等 + 签发台承保/理赔/资金去向）
python -m archive_coop.cli --root ./archive_insurance demo-insurance

# 单元测试
python -m unittest archive_coop.tests.test_core archive_coop.tests.test_underwriting -v

# 日常操作
python -m archive_coop.cli --root ./data seal V1 --pages 1=第一页 2=第二页 --policy SITE_RECOVERY
python -m archive_coop.cli --root ./data guarantee V1 --sign
python -m archive_coop.cli --root ./data status
python -m archive_coop.cli --root ./data handover ENV_xxx --from 东甲 --to 东乙 --at 15:59
python -m archive_coop.cli --root ./data receive RCP_xxx --as 东乙 --at 16:00   # 或 --cancel
python -m archive_coop.cli --root ./data delivery RCP_xxx                        # 凭原号查实交三态
python -m archive_coop.cli --root ./data evidence RCP_xxx                        # 签发台用实交证据
# 签发台：额度/校准/许可/临时承诺/确定保障/申报/断点判定/资金去向
python -m archive_coop.cli --root ./data quota 1
python -m archive_coop.cli --root ./data written-auth WA --custodian 东乙 --site 东库 --volumes V1 --valid-from 16:00 --valid-to 16:06
python -m archive_coop.cli --root ./data binder V1 --evidence EVD_xxx --auth-id WA --at 16:00
python -m archive_coop.cli --root ./data calibration 东乙 --passed --at 16:08
python -m archive_coop.cli --root ./data underwrite V1 --evidence EVD_xxx --auth-id IA --at 16:08
python -m archive_coop.cli --root ./data claim CL-1 V1 --custodian 东乙 --site 东库 --event-at 16:03 --reported-at 16:20 --amount 500 --evidence EVD_xxx
python -m archive_coop.cli --root ./data adjudicate CLM_xxx --at 16:20
python -m archive_coop.cli --root ./data funds
python -m archive_coop.cli --root ./data recover V1 --custodians 东甲 西甲
python -m archive_coop.cli --root ./data order ORD_xxxx                 # 重启后查回交页
```

## 持久化布局

```
data/
  ledger.lock                      跨进程独占锁
  ledger.json                      卷、保管人柜存、在途交接、恢复单、保障单
  envelopes/ENV_*.json             份额封套（卷号、发行代、份位、份体、状态、留痕）
  receipts/RCP_*.json              交接回单（pending/completed/void + 实交/旧联重达留痕）
  evidence/EVD_*.json              实交证据（接任交替、授权地点、当时掌物 + 摘要，供签发台核验）
  manifests/<vid>.json             封卷时另存的页号+摘要+标签清单
  copies/<vid>/page_<n>__<r>.json  封存页：正文 + 该代 HMAC 标签 + 代际
  copies/<vid>/_gen<k>_snapshot/   补发时封存的旧代页（旧页演练与审计）
```

账本 `ledger.json` 另含签发台各账：`calibrations`、`insurer_authorizations`、
`written_authorizations`、`binders`、`policies`、`pending_items`、`claims`、
`fund_movements`、`quota_pool`。
