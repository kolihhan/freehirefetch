# 聚合采集与宽筛变更记录｜2026-12-21 MYT

## 目标（所有者确认）
少数有维护者的免费聚合来源，代码每四小时批量采集；代码宽筛保留可能相关岗位，Dot 每半小时持续精筛，合格职位集中交付（目标每批 5–10，未达不凑数）。原申请门槛不放宽；采集和初筛数量不是净新增或可投数量。

## 可复现代码
- [新增独立采集流程与 API provider 选择](https://github.com/kolihhan/freehirefetch/commit/329625376db602646a91498535fa44fa858d1174)
- [Workopia + Riley 采集脚本](https://github.com/kolihhan/freehirefetch/blob/a260c7ebf69cfe0ebc574f3e0cde98f19fa9ff4a/collect_curated_aggregators.py) — 标准库下载公开 JSON/gzip，校验响应与分片，按 SG/MY/CN 分流，精确 URL 去重，只排除明确实习/不相关记录；未知薪资/公司/工签不硬剔除，以 AI 信号排序。
- [现有四小时工作流增补](https://github.com/kolihhan/freehirefetch/commit/53fd11c14fe9c064a1374cac319858d2d1675bd4) — `Independent Job Aggregators`，`49 */4 * * *` UTC；附独立只读 `curated-trials` job，不转载完整 JD，不使用用户数据或账号凭证。
- `python collect_curated_aggregators.py --self-test`：6 条基本宽筛检查；`python collect_curated_aggregators.py`：读取两项公开聚合数据、打印 AGGREGATOR_ROW 和 AGGREGATOR_HEALTH。

## 实际回执（首轮）
| 来源 | 上游数据时点（UTC） | 原始条数 | 宽筛后（地区内精确 URL 去重） | 优先 AI 信号 | 状态 |
|---|---|---:|---|---:|---|
| Workopia | 12/20 00:05:54 | 882 | SG 326 | 104 | curated slice |
| Riley Job Board Aggregator | 12/20 14:38:52 | 918,746 | SG 1,415 / CN 669 / MY 333 | 509 | 37/37 分片完整 |
| JobRadar | 12/20 02:06:50 | 179 distinct source IDs from 10 queries | CN 179（97 社招 / 82 校招；非资格宽筛） | 未核 | bounded query |
| AI Dev Jobs | 12/21 01:46 MYT 首轮 | UNKNOWN | UNKNOWN | UNKNOWN | degraded response / unavailable |
| Dev Global Jobs | 12/21 01:46 MYT 首轮 | UNKNOWN | UNKNOWN | UNKNOWN | 0 successful pages, partial coverage |
| FreeHire | 现有独立 clean feed | 见 feed health | 见 review-SG/MY/CN | 见 review rank | 原采集继续；本表不重复计算 |

- [Workopia/Riley 初次真实运行](https://github.com/kolihhan/freehirefetch/actions/runs/50659701444/job/156319502590) — SUCCESS，6 条检查通过。宽筛共 2,743 个 source-market URL 记录，613 个 AI 信号；**未跨来源历史去重、未逐一读 JD、未验证申请、没有声称新增 APPLY**。Riley 数据的上游缓存可能包含陈旧记录。
- [JobRadar 初次真实运行](https://github.com/kolihhan/freehirefetch/actions/runs/50658380442/job/156315424943) — SUCCESS。部分查询 stale，正式采用前核原始申请入口/毕业窗。
- [两个 API 失败的原始运行](https://github.com/kolihhan/freehirefetch/actions/runs/50658380442/job/156315424712) — FAILURE，已发布 source health；非成功返回 0。
- [整体第二轮运行](https://github.com/kolihhan/freehirefetch/actions/runs/50659701444) — 在记录时 API 子任务仍进行中；不能提前声明整轮成功。

## 后续验收
使用现有 job-resources/cursor、全状态 Issues、Temp、queue 做跨来源/历史查重；宽筛信息未知保留待验证，精筛严格核实际 JD、申请资格与公司。采集器每轮留下 raw、宽筛、地区、AI signal、来源 freshness、失败或覆盖状态。Dot 每轮记录唯一新初筛、重复、GOLD/CORE、净新增 APPLY 与证据链接。失败数据不当成 0；不为了数字新增假岗位。保留现有定时任务，不增重复 scheduler。
