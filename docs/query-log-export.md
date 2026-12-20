# OPT-01 — 查询日志的私有导出

2026-10-07 本地实现，10-08 按两路审查修正；变更与测试结果记在 [开发修改记录](development-change-log.md) 第 15 节。2026-12-16（N5）加了翻页，见「[翻页](#翻页)」。本工具不操作生产库、不迁移表、不导入评测集，也不发布用户原文。

旧版 `scripts/export_query_log.py` 有四个问题：

- 用普通连接打开库，路径写错会建出一个空库；
- `SELECT *` 导出全部列，含查询原文和原始 `user_id`；
- 默认写到 `eval/query_log_export.jsonl`，这个路径没有被 Git 忽略；
- 已有文件会被直接覆盖。

现在它和 [反馈候选导出](feedback-review-export.md) 遵守同一套规则，只读快照、写入和来源分类的代码共用 `scripts/private_export.py`。

## 默认行为与命令

必须指定**已有**的数据库，里面要有原来的 `query_log` 表：真正的 INTEGER 主键 `log_id`，以及导出用到的列。连接用 SQLite URI `mode=ro` 加 `query_only=ON`，统计和导出在同一个读事务里完成；不建库、不迁移、不写入。路径写错、给的是目录、路径里有 symlink 循环，或者表结构不对，都直接失败。库要放在本地磁盘上：`\\server\share` 这样的 UNC 路径打不开，先把副本复制到本地。

| 参数 | 输出 |
|---|---|
| 只有 `--db-path` | stdout 一行统计，不写文件 |
| 加 `--out 新文件.jsonl` | 元数据 JSONL：没有查询原文、拒答原因和原始来源标记 |
| 再加 `--include-private-text --ack-private-data` | 元数据加 `private_text`（查询原文和拒答原因） |

两个原文开关必须一起给，而且必须有 `--out`；只给一个、或者想把原文打到 stdout，都会失败。成功的 stdout 不含查询原文、来源标记、未知的模式字符串或输出路径；翻页用的几个 `log_id`（见「翻页」）是行号，会出现在 stdout 里。失败只打印固定的一行，不回显参数值或异常原文。

下面的路径是示例；本批只在合成的临时库上跑过，没有读真实用户数据：

```bash
# 从 /mnt/h/neu-compass 运行；默认只统计，unmarked 不等于真人。
.venv/bin/python scripts/export_query_log.py \
  --db-path /tmp/neu-compass-copy.sqlite3 --origin all

# 元数据文件；目录须已存在，工具不会 mkdir。
mkdir -p data/raw/query_log_review
.venv/bin/python scripts/export_query_log.py \
  --db-path /tmp/neu-compass-copy.sqlite3 --since 2026-10-01 --until 2026-10-08 \
  --out data/raw/query_log_review/metadata-2026-10-07.jsonl

# 原文：先确认访问控制、原文审查的授权和留存安排。目录同样要先建好。
mkdir -p -m 700 /tmp/neu-compass-private-review
.venv/bin/python scripts/export_query_log.py \
  --db-path /tmp/neu-compass-copy.sqlite3 \
  --include-private-text --ack-private-data \
  --out /tmp/neu-compass-private-review/query-log-2026-10-07.jsonl
```

WSL 重启时会清空 `/tmp`，上面两个 `/tmp` 下的文件只是临时的；要保留的话，换成另一个操作者控制的私有目录。

在容器里跑时，仓库目录是镜像里的 `/app`，镜像里没有 `data/raw/`。输出要写到操作者控制的目录；写进挂载的数据目录的话，它可能被同步或备份带走，要一起管。

## 统计

- `selected_row_count` 是本次选择（来源 + 时间窗口，给了 `--max-log-id` 时再加上这个上界）的全部行数，**不受 `--limit` 和游标限制**：同一轮翻页，每一页报的计数都一样。
- `traffic_counts`、`route_counts`、`retrieval_mode_counts` 各自加起来都等于 `selected_row_count`，可以互相核对；只列出现过的取值。
- 统计只读 `log_id`、`created_at`、`route`、`matched_via`、`user_id` 五列，不读查询原文和拒答原因。
- 行数是请求数，不是人数，空结果也不能说明没有人用。
- 和反馈导出的区别：反馈导出的计数只覆盖本次选中、最多 `limit` 条的候选；这里的计数覆盖整个选择，`limit` 只限制写进文件的行数。

## 来源、窗口和一致性

- `--origin unmarked` 是默认：`user_id IS NULL`，只表示请求没带 `X-Eval-Run`，**不证明是真人**。`eval` 只匹配非空的 `eval:<run>`（区分大小写）；`eval:` 空值、空字符串和其他值都算 `unknown`，只有 `all` 会选进来。SQL 的选择和逐行分类用的是同一条规则，含 NUL 字符的标记也一致。
- `eval` 也只是自报的：任何客户端都能带 `X-Eval-Run` 头。要确认是自己跑的评测，用 `eval_run_sha256` 对照自己的评测名称。
- `/search`、`/chat` 只把合格式的 `X-Eval-Run` 原样记成 `eval:<run>`（N22，`api/eval_marker.py`）：1–64 个 ASCII 字符，字母或数字开头，后面只有字母、数字、下划线、加号、连字符，和评测工具检查 label 的规则一样，现有的标记（包括 `opt06-` 开头的）都合。别的值一律记成同一个占位 `eval:invalid`：照样算 `eval`，不存原值，也不存它的哈希；导出里这些行的 `eval_run_sha256` 都是 `eval:invalid` 的哈希，对不上任何评测名称。没带这个头或者头是空的，照旧是 NULL。校验写在路由里，没有用 `Header(pattern=…)`，所以 OpenAPI 不变，坏标记也不会变成 422。
- `--since YYYY-MM-DD` 含当天 UTC 00:00:00，`--until` 不含，都按 `query_log.created_at`；`--since` 不早于 `--until` 时直接失败。存储时间必须是 SQLite 的 UTC 秒级格式，输出成 `YYYY-MM-DDTHH:MM:SSZ`。
- 文件按 `log_id` 升序，最多 `--limit` 行（默认 200，范围 1–1000）；选择里（给了游标时，游标之后）还有更多时 `has_more=true`。一页放不下的选择用游标翻页，见下一节「翻页」。
- 被选中的行字段不对时，**整次失败，不跳过坏行**：
  - 统计阶段检查时间格式、route、来源标记和检索模式的类型；
  - 导出阶段另外检查查询原文（1–500 字）、结果 ID（JSON 数组，≤1000 个非空字符串，≤65536 字符）、k（空值或 1–50）、耗时（空值或有限的非负数）和拒答原因（空值或 1–1000 字）。
- 只验证本次选中的行：窗口外、来源不符、在快照上界之上的行两个阶段都不读；游标之前、排在 `limit` 之后的行只在统计阶段读分类字段，不读导出阶段的那些字段。不保证全库完整。

## 翻页

2026-12-16（N5）加的两个参数：把一个选择分成几页导出，每一行只出现一次、一行都不少。两个都不给时，统计、文件和执行的 SQL 都跟以前一样。

- `--max-log-id`：快照上界。选择（连同统计）只到这个 `log_id` 为止。`log_id` 是 AUTOINCREMENT，只增、不复用，翻页途中新记的行都在上界之上：不会挤进这一轮，也不会改变页怎么分。
- `--after-log-id`：游标。文件只写 `log_id` 大于它的行；统计不受它影响。
- 报告多三个键：
  - `after_log_id`：照抄给的游标，没给是 null；
  - `max_log_id`：这次用的上界。给了就是它；没给就是选中行里最大的 `log_id`，没有选中的行时是 null；
  - `next_after_log_id`：`has_more=true` 时是这个文件最后一行的 `log_id`，否则是 null。
- 一轮翻页：
  1. 第一页不给这两个参数，记下报告里的 `max_log_id`；
  2. 之后每一页都带上这个 `max_log_id`，游标用上一页报告的 `next_after_log_id`；
  3. `has_more=false` 的那一页是最后一页。
  - 来源、窗口、`--limit` 和原文开关每一页都保持一样，每一页写一个新文件。
- 每一页报的计数都是整轮的计数，各页的 `exported_row_count` 加起来等于 `selected_row_count`，可以拿来核对没有重复、没有遗漏。坏行照旧整次失败：统计每一页都会读整个选择的分类字段。
- 之后要接着导新记的行：游标用上一轮最后一行的 `log_id`，上界不给（或者给新的）。来源和窗口不变的话，上一轮导过的不会再导，之后新记、又落在这个选择里的行一行不漏。
- 这几个 `log_id` 是行号，不是原文，但能跟私有文件里的行对上，和元数据文件一样按受控追溯的规矩管。

```bash
# 第一页：记下报告里的 max_log_id 和 next_after_log_id。
.venv/bin/python scripts/export_query_log.py \
  --db-path /tmp/neu-compass-copy.sqlite3 --origin all --limit 1000 \
  --out data/raw/query_log_review/metadata-page-1.jsonl

# 第二页起：上界用第一页的 max_log_id，游标用上一页的 next_after_log_id（数字只是示例）。
.venv/bin/python scripts/export_query_log.py \
  --db-path /tmp/neu-compass-copy.sqlite3 --origin all --limit 1000 \
  --max-log-id 5234 --after-log-id 1043 \
  --out data/raw/query_log_review/metadata-page-2.jsonl
```

## 文件契约

每行由 strict 的 `QueryLogExportRow`（`schemas/query_log_export.py`）校验，多一个字段也会失败。

| 字段 | 含义与限制 |
|---|---|
| format_version、log_id | 格式版本 1 与原行 ID，仅用于受控追溯 |
| created_at、route | UTC 秒级时间；search 或 chat |
| traffic_kind、eval_run_sha256 | 来源分类；只有 eval 组给完整标记的 SHA-256，不导出原始 `user_id` |
| retrieval_mode | 已知模式之一，否则固定为 unknown，不回显未知字符串 |
| k、latency_ms | 请求的 k 和检索耗时；耗时不是聊天总耗时 |
| result_course_ids | 当时返回的课程 ID，不是正确的课程集合 |
| query_sha256 | 查询原文的 SHA-256。短查询靠猜就能对上，不是匿名化 |
| review_state、ground_truth | 固定 pending／false |
| review_requirements | 固定带 privacy_review_required、results_not_ground_truth、no_retrieval_snapshot、missing_request_context（query_log 不记筛选条件）；chat 加 missing_history_content（不记对话历史）；非 eval 加 unverified_traffic_origin；未知模式加 unknown_retrieval_mode |
| private_text | 默认 null；两个开关都给才有 `query` 和 `rejection_reason`。原文可能含 PII 或用户输入的秘密 |

元数据文件仍有行 ID、内容哈希、时间和课程线索，**不是公开或匿名数据**。

## 写入边界

- 先验证要写的全部行、检查 32 MiB 的总预算（按 UTF-8 字节算），之后才创建文件。
- 只接受新的 `.jsonl` 文件（后缀不分大小写），拒绝已有文件、symlink／hardlink、数据库路径，以及不存在或不是目录的父目录。
- 仓库内只允许 `data/raw/query_log_review/`（Git 和 Docker 都忽略 `data/raw/`）。旧的默认路径 `eval/query_log_export.jsonl` 和反馈导出的目录都会被拒绝。
  - 判断「在不在仓库里」时，既看路径文字，也看文件身份：WSL 的 `/mnt/<盘符>` 不分大小写，换个大小写或用 Windows 短文件名写的仓库路径，文字不同，其实是同一个目录。
  - 父目录按输入的写法和解析后的位置各查一次，经 symlink 进出仓库都会被发现。
  - 仓库外的路径由操作者负责私有目录、备份和清理。
- 同目录的私有临时文件 `.query-log-review-*.tmp` 写完、fsync 后，用**不覆盖的 hard link** 发布；文件系统不支持 hard link 时直接失败，不会退回到覆盖式写入。
- POSIX 文件系统上权限是 0600。WSL 的 `/mnt/<盘符>`（比如上面示例里的 `/mnt/h/neu-compass`）通常不保存 POSIX 权限，实际由 Windows ACL 决定；Windows 和共享盘的 ACL 都要人工核实。
- 发布后临时文件删不掉时报告 `temporary_cleanup_incomplete=true`，written 仍是 true；异常终止也可能留下临时文件，要纳入清理检查。

## Git 忽略与留存

- `.gitignore` 加了 `eval/query_log_export.jsonl`。新工具不再写这里，这一条只防止旧版本留下的副本被误提交；本地如果有这个文件，先确认还要不要，再按留存规则处理。
- Git 忽略只管提交，不是访问控制、脱敏或留存：被忽略的文件照样留在磁盘、备份和同步盘里。query_log 本身的保留期见下一节「到期清理」，见 [PII 边界](pii_redaction.md)。

## 到期清理（T 批，2026-10-21）

- **政策：** 用户 10-21 定的。提问原文留 90 天，到期以后 `query` 换成 `redacted:<16 位十六进制>:<字符数>`，这一行保留。
  - 哈希和字符数就是运行日志里的 `query_hash`、`query_len`（K，`api/query_fields.py`；派生方法在 `api/query_hash.py`），所以日志行和这一行仍然对得上。前提是 `SESSION_SECRET` 没换过：换了密钥（或者拿另一个密钥跑手动脚本）以后，之前的标记就和之后的日志对不上了，也没有东西检查这一点；
  - 同一次运行也把到期行里格式不对的评测标记（`user_id` 是 `eval:` 加一个不合上面「来源」那条格式的 label，含 NUL 或非 ASCII 字符的也算）换成 `eval:invalid`（N22），原文早先已经换过的行也换。合格式的标记、占位本身、NULL 和不是评测标记的值都不动，占位本身合格式，所以重跑不会再改。这一步也靠 `redact_expired`，没有 `SESSION_SECRET` 时跟换哈希一起跳过；
  - 别的列都不动，提问量、路由、命中方式照样能统计；
  - 换哈希不碰保存的回答和评价，它们另按同一期限删除，见下一条。
- **保存的回答：** 用户 10-21 也定了同样的 90 天。`chat_answers` 里 `created_at` 早于期限的回答，连同它们的评价（`answer_feedback`）一起删除（`db/query_log_retention.py` 的 `delete_expired_answers`）。
  - 先删评价，再删回答，在一个事务里，所以不靠外键级联也不会留下孤立的评价；
  - 回答可能复述问题，所以不能只换问题、不删回答；
  - 没有 v1.7 表的旧库跳过这一步。
- **谁来做：** API 进程自己做，启动时一次，之后每 24 小时一次（`api/query_log_retention_task.py`）。每次先换哈希，再删回答，最后做一次 WAL checkpoint（`TRUNCATE`）。
  - checkpoint 最多等 100 毫秒（`CHECKPOINT_WAIT_MS`）：它等旧快照上的读者（备份边车的复制、每周统计、导出）时，SQLite 会挡住所有新的写入，按连接默认的 5 秒等，API 的写入就会失败（A24 复核 LOW-R1）。
  - 等不到就放弃：WAL 里的旧帧留到下一次运行截断，或者最后一个连接关闭。SQLite 自己的自动 checkpoint 不截断文件，清不掉这些旧帧。在线备份复制的是库里最新的页，不受影响；
  - `QUERY_LOG_RETENTION_DAYS` 为 0（代码默认）时两样都关闭，compose 设为 90；
  - 没有 `SESSION_SECRET` 时只跳过换哈希：随机密钥算出的哈希什么也对不上，不能拿它毁掉原文。删回答不需要密钥，照常跑。启动时记一条 `query_log.retention_skipped` 警告，之后每次的 `query_log.retention` 里 `replaced` 是 null。生产一定有它（登录要用），上线时要核对；
  - 每次运行只记 `query_log.retention`（替换了几行、删了几条回答和几个评价、多少天），失败只记 `query_log.retention_failed` 和异常类型，下一次再试。
- **磁盘上的旧字节：** API 和手动脚本的连接（都走 `db/connection.py` 的 `connect`）都打开 `secure_delete`，删掉和换掉的内容用零覆盖，不留在空闲页里。不打开的话，备份边车按页复制，会把旧字节带进之后的每一份备份，「备份里最多再留约 14 天」就不成立了。很多 SQLite 的编译默认就打开，这里不依赖默认值。跑完的 checkpoint 让 WAL 里的旧版本也离开磁盘。代价：删改的时候多花一点 CPU 填零，离线脚本批量删除会多写一些 WAL；读和锁不受影响。
- **手动：** 在 API 所在的环境里运行 `scripts/redact_query_log.py`。
  - `--dry-run` 只数会换几行、会删几条回答和几个评价，不需要密钥；
  - 真跑需要 `SESSION_SECRET`（没有时整个拒绝，不像 API 那样只删回答），换哈希、删回答，最后 checkpoint；
  - `--days` 不给时用设置里的天数，设置为 0 时拒绝运行；
  - 只输出计数。
- **导出：** 换过的行照样导出，`query` 就是上面那个标记，不是原文。
- **判定：** 只有完全符合这个形状（前缀、16 位小写十六进制、冒号、一位以上数字）的文字才算已经换过。别的文字到期一律换掉，包括长得像但不完全一样的。SQLite 的 `length()`、`substr()`、`GLOB` 遇到 NUL 就停，所以还要求字节数等于字符数（标记全是 ASCII）；不然「标记＋NUL＋原文」会被当成已经换过，原文一直留着。
- **备份：** 每日备份保留 14 份，另一块盘上的可选副本按两边快照名的并集保留最新 14 份。正常轮换时，备份里的原文和保存的回答最多比 90 天再多留大约 14 天。清理不碰备份文件。副本盘离线期间无法删除旧副本，恢复后要核对备份日志，确认已经补齐并清掉过期副本。
- 只读连接不会冻结正在写入的 WAL 文件；需要稳定副本时，先按现有备份流程准备一致的副本。
- 导出期间有写入方时：
  - WAL 模式（生产库是这个模式）：读到的是开始读时已经提交的内容，不会等写入方，也看不到它没提交的改动；
  - 回滚日志模式：写入方持有锁时，导出最多等 5 秒，然后失败；导出读着的时候，写入方要提交得等导出读完，等不及就会报 database is locked。
- WAL 模式的库即使只读打开，SQLite 也会在库文件旁边建 `-wal`／`-shm` 两个辅助文件，关闭后可能留下；库文件本身不变。两个导出工具和每周统计（`scripts/weekly_stats.py`）都是这样。放在只读目录里、旁边又没有这两个文件的 WAL 副本读不了，导出会以固定的一行失败；把副本放在可写的目录里。
