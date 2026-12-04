# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/allocation/preview | film、minute，整批预览同片多场候补配座，不占座 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 同片多场整批配座

1. 场务先 `POST /v1/allocation/preview`（仅编辑及以上角色），得到每张候补单分到的场次、入座人数、评分总和与 `basis` 指纹。预览走只读事务，不占座，也不阻塞其他影片的认领。
2. 再 `POST /v1/operate`，command 为 `confirm_allocation`，payload 带 `film`、`minute`、本次配座流水 `reference`，可附预览拿到的 `basis`。
3. 确认时若候补或余座有变（`basis` 不一致）会按最新状态重算并在响应里标 `recomputed: true`；已有暂留照旧保留，响应中标记为 `kept`。
4. 整批暂留在同一事务内生效，失败不留半批；以相同 Idempotency-Key 或相同 `reference` 重试不会重复占座。响应的 `assignments` 写明每张候补单分到的场次与暂留单号。
