# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 底片独占排印动作

| 动作 | 关键字段 | 说明 |
| --- | --- | --- |
| `submit-negative-print-plan` | `shelf`、`actor`、`plan`、`negative`、`journal`、`edition`、`page`、`print_day`、`until` | 建立底片独占排印占用，返回回执与 `occupied_until`（最后占用日） |
| `register-negative-exclusivity` | `shelf`、`actor`、`license`、`negative`、`journal`、`print_day`、`until` | 登记独占许可；遇先签回执时降级 `deferred` 并在 `cost` 写明代价 |
| `inspect-negative-occupancy` | `shelf`、`negative`，可选 `journal` | 只读返回当前占用方、占至何日及生效中的独占许可 |

排印日窗为左闭右开 `[print_day, until)`。同一 `journal` 的不同 `edition`/`page` 不算重叠；
不同 `journal` 在同一 `negative` 上日窗相交时，写动作返回 409 `negative_occupied`，其
`error.details.blockers` 给出占用方（含 `journal`、`occupied_until`、`receipt` 等）。
两个写动作均为可重放动作：相同 `Idempotency-Key` 与载荷重放只回原回执；同标识更换档期返回
409 `plan_conflict` 或 `license_conflict`。409 错误可携带 `error.details` 结构化补充字段。
