# 潮汐湾浮标船位操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `publish-buoy-chart` | revision, changed |
| 2 | `publish-buoy-chart` | revision |
| 3 | `publish-transit-draft` | revision, status |
| 4 | `rank-bay-moorings` | item_ids, exclusions |
| 5 | `calculate-buoy-clearance` | floor_tide_cm, minimum_depth_cm, swing_buffer_cm |
| 6 | `hold-buoy` | error |
| 7 | `hold-buoy` | state, request_revision, item_revision |
| 8 | `publish-buoy-chart` | error |
| 9 | `confirm-buoy` | state, item_id |
| 10 | `report-arrival-outcome` | changed, item_revision |
| 11 | `buoy-receipt-summary` | samples, codes |
| 12 | `decision-drift` | request_changed, stale_items, expired |
| 13 | `set-buoy-status` | status, revision |
| 14 | `rank-bay-moorings` | item_ids, exclusions |
| 15 | `rank-bay-moorings` | error |
| 16 | `publish-buoy-chart` | error |
