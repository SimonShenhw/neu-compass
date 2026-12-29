# 请求门禁与前端失败提示

07C 是**默认关闭、单进程**的 search/chat 总量保护，不是生产容量调优、按用户限流、账单预算或反滥用体系。本批仅模拟时钟／ASGI／HTTP／Streamlit AppTest／内存库验证，未改运行 `.env`、重启 NAS 或发现场请求。修改和验证历史统一记录在 [开发修改日志](development-change-log.md)。

## 保护范围

`REQUEST_GUARD_ENABLED=false` 时 factory 不创建 guard，不加门禁 middleware，不读门禁时钟；正常 API 请求／响应不增加字段，原行为保留。单独模块 `api.admission` 仅标准库，导入不加载配置、DB 或模型。

明确启用才对 **POST /search、POST /chat**（含尾斜杠路径）应用共享 token bucket＋ASGI 生命周期名额。两接口合用同一份额度；`X-Eval-Run`、Bearer、X-User-Id、X-Forwarded-For、CF-Connecting-IP 都不创建桶或豁免。不把请求头当身份，也不保存 IP、token、query、payload 或逐条时间戳。

health／ready、只读浏览、认证、Co-op、反馈、其他路径／方法及非 HTTP ASGI 消息不受此门禁；这不是“所有接口已限流”。名额检查与扣减用进程内锁，O(1) 状态（tokens／last clock／active），没有队列、周期清理、外部存储、后台任务或持久化日志。即使同时多个线程调用也不超配；release 可重复调用，只释放一次。

配置在 `.env.example` 仅作示例，**没有改运行 .env**：

| 字段 | 默认示例 | 范围／含义 |
|---|---|---|
| REQUEST_GUARD_ENABLED | false | 开关；启用须重启 API，先审容量／路径／调用者共享影响 |
| REQUEST_GUARD_CAPACITY | 8 | 1–10000，初始 burst token 容量 |
| REQUEST_GUARD_REFILL_PER_SECOND | 1.0 | 0.01–1000，有限 tokens/sec，非“每用户请求数” |
| REQUEST_GUARD_MAX_INFLIGHT | 2 | 1–100，两个接口合计同时占用的 ASGI 生命周期 |

这些默认数字未经过 NAS 实测，不是性能最优值。数字布尔值、越界、NaN／Infinity 拒绝；pydantic-settings 仍支持合法环境字符串。`create_app(run_startup=False, admission_guard=...)` 允许测试显式注入 fake clock／policy，不启动模型或持久化配置。

## 准入和失败

1. 只有目标方法／路径读取时钟与额度；没有等待队列。并发已满先返回 **503 service_busy**，Retry-After=1，不扣 token。
2. 有并发名额但 token <1 时返回 **429 rate_limited**，Retry-After 为 `ceil((1−tokens)/refill_rate)` 正整数。不透支，不给拒绝请求补用户查询日志。
3. 接受才扣 1 token、占 1 名额；无论随后是 200、422、业务错误，都消耗这次已接受请求的 token，结束后不返还。拒绝请求会补充经过时间的 token，但不额外扣额度。
4. 名额持有到 `await app(...)` 返回／抛异常，包括所有 stream body 和 app 清理；不在 HTTP headers 或首 token 时提前释放。异常、send 失败、断连处理返回或 coroutine 取消均在 finally 释放，释放不依赖时钟。

计时使用单调 clock、闲置 refill 上限 capacity；时钟倒退／不有限／异常时失败关闭，503 service_unavailable，不放行、不展示异常文本。拒绝响应固定 `detail / error_type / status_code` JSON，`Cache-Control: no-store`、有界整数 Retry-After；门禁本身不读 body。到达门禁时，外层已经读完请求体。门禁拒绝后不调用 route/dependencies、DB 或模型。既有 RequestLogMiddleware 在外层，因此拒绝仍有 x-request-id／访问日志；这**不等于**禁用所有既有日志。

Rate token 只数请求，不数 query 长度、k、实际 Gemini 次数或费用；单请求仍可触发原检索／救援路径。HTTP /ready 200 也不代表当前空闲。慢请求在 max_inflight 内可以长时间占名额，没有强制超时／取消计算或新排队机制。

## 前端行为

`web/src/api/client.ts` 的 ApiError 只带 status、有界的 errorType 和 retryAfter、422 拒绝的字段名、登录被拒的 reason 和 409 的确认选项，不带 API 的 detail 原文；`apiErrorMessage` 按状态给固定中文提示，不展示 API／代理原文或原 transport exception。429／service_busy 区分“频繁”和“忙”；timeout 明确处理可能还在进行，不提示“已撤销”或可安全马上重复提交。

Retry-After 只解析 1–3600 的 ASCII delta-seconds；HTTP-date、越界、符号／小数／坏值当未知，提示稍后。它是提示，不是成功／容量预测，也没有 sleep、倒计时或自动补发。HTTP client 明确不自动 follow redirect，Co-op／feedback／OAuth／chat 写请求均不自动重试。

stream 中途 timeout／连接失败仍走 error event，保留已产出内容、固定“仅部分回答／未结束／手动重试”提示，无异常原文。正常 EOF 若未见 done/error，也补 incomplete_stream 错误；malformed JSON、非对象行、未知 event 或超过 100 万字符的行，以 invalid_stream 错误结束（`web/src/api/chatStream.ts`）。收到 done/error 后结束，不把后面的 event 接成新回答。不是全量 NDJSON schema 验证。

评价按钮只给正常结束（done）的回答（`web/src/features/search-answer/AnswerFeedback.tsx`），不绑定未完成回答的反馈凭证；页面保留文字与警告，不伪造完整回答／成功评价。已见 done 的完整回答保留原逻辑；下层服务器可能已经保存完整回答但客户端没收到 done，本批不删除服务器数据或回滚写入，也不将“没收到”称为“未执行”。

## 试用期的数值和每日模型上限（T 批，2026-10-21）

用户 10-21 定（政策 P5）：打开限流，并且模型调用每天最多 200 次。
- **限流（compose）：** `REQUEST_GUARD_ENABLED=true`，容量 20，每秒补 0.5，同时最多 4 个。
  - 这组数没有在 NAS 上量过，是这样估的：同时 4 个，大约是两个聊天流加两个搜索；聊天是流式的，一次几秒，大部分时间在等 Gemini。每秒补 0.5，就是全站每分钟持续 30 个；10–20 个同学在高峰时一人一分钟问一次，也才 20 个。
  - 被挡下的请求不写 query_log，所以每周统计里看不到。要看就得数 API 日志里的 429／503。
- **每日模型上限（`MODEL_DAILY_CALL_LIMIT=200`，`api/model_budget.py`）：** 这和上面的限流是两回事。限流数的是请求，这里数的是真正调了几次 Gemini。
  - 回答生成算一次；HyDE 救援只有过了课号规则、真去调模型才算；经过 API 的评测流量也算。
  - 名额在调用之前就占掉：还没到 Google 就失败的调用（比如客户端没配好）也用掉一个。
  - `scripts/` 里的离线脚本（评测、校准、生成测试集和文档、评价富化）通过 `llm` 直接调 Gemini，不经过 API，不占名额，也不受这个上限管。
  - 按 UTC 日期计数，存在数据库同目录的 `model_budget.json`，重启不归零。文件是原子替换的，但没有 fsync；文件坏了（比如断电）当天就从 0 重数。
  - 名额用完以后，`/chat` 在 meta 后面发固定的 `daily_limit` 错误事件，不调模型，检索结果照常列出；`/search` 跳过救援，按门控原来的结果返回，日志记 `rescue.skipped`。提示里写了恢复时间：UTC 零点，也就是波士顿时间晚上 8 点（冬令时晚上 7 点）。
  - 每天第一次用完时记一条 `model_budget.exhausted`。
  - 只有一个 API 进程，所以用进程锁；这不是多进程或按用户的配额。
  - 名额全站共用。按上面的限流（容量 20，每秒补 0.5），匿名的 `/chat` 请求（或够格救援的 `/search`）连着发，最快大约三分钟就能用完一天的 200 次：够格救援的 `/chat` 一次占两个名额（救援一个、回答一个），100 个请求是一开始的 20 个加上 80 ÷ 0.5 秒；一次只占一个名额的，大约六分钟；之后到 UTC 零点之前，所有人都只拿到 `daily_limit`。这是不按人分配的上限本来就有的代价；要防，得先有按身份的配额（见下面「不变的边界」）。

## 不变的边界与后续

- 每个 app／worker 有独立桶，重启重置 burst；多 worker、多个 NAS／UI 实例无共享额度。同步 worker／GPU／LLM 在 ASGI 被取消后可能继续执行，本 gate 仅约束 ASGI 生命周期，**不证明计算任务已终止或所有实际模型调用都在名额内**。
- 所有学生共用全局桶，单一使用者仍可挤占资源；匿名／认证／代理可信边界、按身份公平配额和分布式保护未实现。启用前须明确代理拓扑、worker 数、目标吞吐／队列／长流策略，不依靠伪造 header。
- 拒绝不会产生 query_log，future live eval 碰到门禁必须按 [probe 契约](live-probe-contract.md) 中止并报告真实分母，不自动豁免 eval／关门禁、凑成功样本或据此调模型。
- [请求体上限](api_contract.md#safe-error-exits-safe-02)按去掉末尾斜杠的路径分档。`/search` 和 `/chat` 为 1 MiB，`/coop` 为 512 KiB，其余为 128 KiB。前端已限制 NDJSON 行长。NDJSON 事件预算、真实客户端断连后底层计算回收及生产配置／并发压力仍待验证，付费／真实后端／static-shape 实验仍须另行授权；不重试已否决的 512→256。
- 06C-1 凭证风险处置、真实账号、留存／备份／分发仍待本人确认。没有部署、真实容量／SLA 或 organic 结论，机器通过不代替上线审批。
