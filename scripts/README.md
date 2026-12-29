# 脚本索引（`scripts/` 和 `eval/`）

这份索引按用途分组，列出 `scripts/` 和 `eval/` 下的全部脚本。每个脚本一行：用途、怎么运行、会碰什么、现在的状态。底稿是 2026-10-17 的脚本盘点，2026-10-19 按当时的 main 更新。

## 先看这几条

- **怎么运行：** 在仓库根目录用 `uv run python scripts/<名字>.py --help` 看全部参数（`eval/` 下的换成 `eval/<名字>.py`）。表里只列主要参数。标「模块」的文件没有命令行入口，由别的脚本或测试导入。
- **写库的脚本大多要加 `--commit` 才真正写入。** 不加时只读，或者只打印将要做的改动。不传 `--db-path` 时用配置里的库（`config/settings.py` 的 `sqlite_path`，可以被 `.env` 的 `SQLITE_PATH` 覆盖），也就是本机的运行库。想在副本上跑，就把副本的路径传给 `--db-path`。
- **「会碰什么」一列的说法：**
  - 读库／写库：配置里的库，或者参数指定的库；
  - 联网：发 HTTP 请求（抓 NEU 目录、RMP，或者请求 API）；
  - 调模型：调 Gemini，要 API key，会产生费用；
  - 本地模型：在本机加载 bge-m3 或 reranker；
  - 写文件：写到参数指定的输出位置。
- **会碰线上的：**
  - `scripts/deploy.ps1` 会登录 NAS、上传代码、重启容器；
  - `eval_via_api.py`、`probe_inference_latency.py` 把 `--base-url` 指向线上地址时会请求线上的 /search，写进 query_log 的行带 `X-Eval-Run` 评测标记；
  - `eval_answers_live.py` 从 `--api-base` 读 `GET /course/{id}`，带 `--plan-questions` 时还读 `GET /programs/{program_id}`，请求都带评测标记。
- **测线上性能用 `scripts/eval_via_api.py`。** `eval/run_eval.py` 是进程内重建，不是生产路径。
- **状态：** 在用；发布工具（上线、演练、迁移时用）；数据管线（重建或补数据时用，不常跑）；历史（一次性的脚本，留作复现依据，不删）。
- 「会碰什么」是按代码写法静态整理的，可能有出入。不确定时，先读脚本开头的说明。

## 1. 线上服务、CI 和模型导出

这一组不要随便改：线上服务、CI 和部署都直接用到它们。

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/backup_daemon.py` | NAS 每日 SQLite 备份（Compose 的 backup 服务） | 当天已有快照时，`--once` 跳过新建，仍尝试同步副本。迁移前核对时间，按需另做一致备份 | `/data/backups` 留最新 14 份。异盘副本按两边合计最新的 14 份保留 | 在用（副本默认关闭） |
| `scripts/rehearse_recovery.py` | 恢复演练，默认用合成数据 | 可选 `--backup-dir <隔离目录>`、`--force-rebuild-index`、`--no-cleanup`、`--json` | 读指定快照，在临时目录演练。`--no-cleanup` 会留下副本，须私下保管并清理 | 在用（CI 每次都跑） |
| `scripts/export_openvino.py` | 把 bge-m3 和 reranker 导出成 OpenVINO IR | `--output --weight-format --only` | 本地模型、写文件 | 在用（线上后端） |
| `scripts/export_models_onnx.py` | 导出 ONNX 版本 | `--output --dtype --device` | 本地模型、写文件 | 在用（备选后端 `rag/onnx_backend.py` 要用） |
| `scripts/export_openapi.py` | 把 API 的接口文档写到 `web/openapi.json`，或核对它是不是最新的 | `--out --check` | 写文件（`--check` 不写）；不连库和模型 | 在用（CI 每次都跑 `--check`） |
| `eval/__init__.py` | 包标记 | 模块 | — | 在用 |

启用异盘副本前，确认另一设备上的专用目录可写，内有普通文件 `.neu-compass-mirror`。在宿主机为 Compose 设置 `BACKUP_MIRROR_HOST_DIR` 并重建 `backup` 服务。Compose 据此挂载目录并设置容器内的 `BACKUP_MIRROR_DIR`。同步失败可能被跳过，须核对异盘实际生成的快照。

用真实快照演练时，把选定时间戳的一致快照**复制**到隔离的私有目录，副本命名为 `courses.db`。需要验证索引时，把同代 `faiss_index` 也复制到那里。`--backup-dir` 指向这个目录，不要直接传 `/data/backups` 或活动 WAL 所在目录。演练重建用的是替身嵌入器，产物不能用作生产索引。

## 2. 发布与运维

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/release_preflight.py` | 对独立的库副本和存档做离线只读检查 | `--db-copy --plan-file` | 读库（副本，只读打开） | 发布工具 |
| `scripts/rehearse_release.py` | 在新建的临时目录里演练 v1.3–v1.7 的发布 | 无参数 | 只读写临时库 | 发布工具 |
| `scripts/release_rehearsal_fixtures.py` | 演练用的合成输入 | 模块 | 写临时目录 | 发布工具 |
| `scripts/verify_release_imports.py` | 核对存档和离线副本是否一致 | `--db-copy --catalog-file --plan-file` | 读库（副本） | 发布工具 |
| `scripts/verify_index_manifest.py` | 校验 FAISS 索引和 manifest 的哈希 | `--index-path --expected-model --verify-load --json` | 读索引文件 | 发布工具 |
| `scripts/rebuild_faiss.py` | 从 SQLite 重建 FAISS 索引（ADR-0013 灾难恢复） | `--db-path --index-path --all --incremental --status --trust-unlabeled-index` | 读库、本地模型、写索引文件 | 发布工具。⚠️ 库里已有建过索引的课时，`--status` 给 `indexed` 以外的值会被拒绝（返回 2），否则索引里只剩那一种课。加新课见下文。 |
| `scripts/repair_course_names.py` | 把被句子顶替的课名改回目录标题 | `--db-path --catalog-dir --use-catalog-title --commit` | 写库（要加 `--commit`） | 发布工具 |
| `scripts/sync_catalog_sources.py` | 从 JSONL 存档补目录来源 | `--db-path --catalog-dir --commit` | 写库（要加 `--commit`） | 发布工具 |
| `scripts/eval_via_api.py` | 对指定的 /search 跑固定标签评测；测线上性能用它 | `--base-url --test-set --k --label --out-json` | 联网（请求 `--base-url`；写带评测标记的 query_log，HyDE 可能调模型）、写文件 | 发布工具（每次上线后的评测） |
| `scripts/init_db.py` | 对配置的库执行 `db/init.sql`，可以重复执行 | `--path` | 写库 | 在用 |
| `scripts/migrate_answer_feedback.py` | v1.7 加表迁移 | `--db-path --commit` | 写库（不加 `--commit` 只读） | 发布工具（迁移） |
| `scripts/migrate_coop_submissions.py` | 私有 Co-op 投稿队列和贡献账本的迁移 | `--db-path --commit` | 写库（不加 `--commit` 只读） | 发布工具（迁移） |
| `scripts/migrate_add_query_log.py` | 给旧库加 query_log 表 | `--db-path --commit` | 写库 | 保留：重建旧库时可能要用 |
| `scripts/migrate_db_to_v1_1.py` | 旧库升到 1.1 | `--db-path --commit` | 写库 | 保留：重建旧库时可能要用 |
| `scripts/migrate_db_to_v1_2.py` | 升到 1.2 | `--db-path --commit` | 写库 | 保留：重建旧库时可能要用 |
| `scripts/migrate_schema.py` | 对 courses 全表套用 schema 迁移 | `--db-path --dry-run` | 写库（`--dry-run` 不写） | 保留：重建旧库时可能要用 |

**增量加课**用 `uv run python scripts/rebuild_faiss.py --all --incremental`，成功后再跑 `uv run python scripts/mark_pending_indexed.py`。只同步已入选的课时，用 `--incremental`，不要加 `--all`。

旧清单里后端、设备、精度三个字段全缺，且能从建索引的记录确认三项都与本次一致时，才在重建命令后加一次 `--trust-unlabeled-index`。成功后清单会补齐三项。只缺一两项、已有记录不符或无法确认时，不要用这个参数。要重新计算，去掉 `--incremental`，保持原来的课程范围。

## 3. 数据管线

重建或补数据时用，平时不跑。

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/scrape_neu_catalog.py` | 抓 NEU 课程目录，写成 JSONL | `--dept --limit --out --overwrite --rate-limit-sec` | 联网、写文件 | 数据管线 |
| `scripts/ingest_neu_catalog.py` | 把 JSONL 写进库，加上跨列别名 | `--in --dept --dry-run` | 写库 | 数据管线 |
| `scripts/ingest_coop_seed.py` | 从整理好的 JSON 导入 Co-op 种子数据 | `--file --db-path --commit` | 写库 | 数据管线 |
| `scripts/load_slang_dict.py` | 把 `data/slang_dict.json` 写进 course_aliases | `--db-path --slang-path` | 写库 | 数据管线 |
| `scripts/mark_pending_indexed.py` | 索引里有向量、指纹和现在的 raw_text 一致的课，从 pending 改成 indexed | `--db-path --index-path` | 写库、读索引文件 | 数据管线（和 `rebuild_faiss.py` 配合用） |
| `scripts/backfill_prereq_edges.py` | 用抓到的先修课号补 course_prerequisites | `--db-path --commit` | 写库 | 数据管线 |
| `scripts/seed_program.py` | 从 `data/program_seed/` 把一个培养方案和它的必修课、先修写进运行库 | `--file --db-path --commit` | 写库 | 数据管线。和 `sync_program_plans.py` 分工不同：后者写的是经过来源核对的结构化方案文档 |
| `scripts/capture_course_requisites.py` | 抓官方院系页面上的先修条款（只存档，不推导资格） | `--dept --catalog-year --output-dir` | 联网、写文件 | 数据管线 |
| `scripts/capture_program_sources.py` | 抓培养方案的官方来源 | `--plan-file --output-dir` | 联网、写文件 | 数据管线 |
| `scripts/capture_program_policy_sources.py` | 抓政策章节 | `--request-file --output-dir` | 联网、写文件 | 数据管线 |
| `scripts/sync_course_requisites.py` | 把核过的存档条款导入已有的库 | `--db-path --manifest-file --source-dir --course-code --commit` | 写库（要加 `--commit`） | 数据管线 |
| `scripts/sync_program_plans.py` | 校验并写入结构化的方案文档（v1.5），默认只读 | `--db-path --plan-file --source-dir --commit --allow-downgrade` | 写库（要加 `--commit`） | 数据管线 |
| `scripts/generate_doc_expansion.py` | doc2query 扩写、中文关键词和缩写（ADR-0020） | `--db-path --out --limit` | 读库、调模型、写文件 | 数据管线（偶尔重跑） |
| `scripts/apply_doc_expansion.py` | 把扩写写进库，生成缩写表 | 子命令 `filter`、`apply`、`glossary`；`--jsonl --db-path --min-sigmoid --commit` | 写库、写文件；`filter` 用本地模型 | 数据管线 |
| `scripts/enrich_course_via_rmp.py` | 用 RMP 和 Gemini 补一门课的软字段 | `--course-id --professor --live --save` | 查 RMP 时联网；`--live` 才调模型（默认只打印提示词）；`--save` 和 `--live` 一起用才写库 | 数据管线 |
| `scripts/class_schedule.py` | 抓学校公开的课表，整理成网站读的文件（见 `docs/class-schedule.md`） | `fetch 学期… --raw-dir`；`build 当前学期 --raw-dir --out --allow-fewer` | `fetch` 联网；都写文件，不碰库 | 数据管线 |

## 4. 审查和导出

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/audit_data_coverage.py` | 数据覆盖、冲突和来源报告，只读离线副本 | `--db-copy --details --max-codes` | 读库（副本） | 在用 |
| `scripts/audit_course_requisites.py` | 选定课程的先修存档报告 | `--manifest-file --source-dir --course-code` | 只读存档文件 | 在用 |
| `scripts/audit_program_rule_sources.py` | 把方案规则和冻结的来源表对照 | `--plan-file --source-dir` | 只读存档文件 | 在用 |
| `scripts/audit_program_policy_sources.py` | 审查政策证据的精确范围 | `--bundle-file --plan-file --program-source-dir --policy-source-dir` | 只读存档文件 | 在用 |
| `scripts/export_query_log.py` | query_log 的私有导出，默认只出计数；能用游标和快照上界翻页 | `--db-path --out --origin --since --until --limit --after-log-id --max-log-id` | 读库、写文件 | 在用 |
| `scripts/export_answer_feedback.py` | 回答反馈候选的私有导出，默认只出计数；能用游标和快照上界翻页 | `--db-path --out --origin --since --until --limit --after-updated-at --after-answer-id --updated-before` | 读库、写文件 | 在用 |
| `scripts/private_export.py` | 两个导出共用的规则 | 模块 | 读库、写文件、删除自己写坏的输出 | 在用 |
| `scripts/redact_query_log.py` | 手动跑一次到期清理：query_log 原文换成带密钥的哈希，保存的回答连同评价删除（API 平时自己做） | `--db-path --days --dry-run` | 写库（`--dry-run` 只读） | 在用 |
| `scripts/weekly_stats.py` | 试用期每周的只读计数：提问量、检索方式、评价、账号、Co-op 队列、今天的模型调用；不输出原文、邮箱或 ID | `--db-path --days --today` | 只读 | 在用 |
| `scripts/review_coop.py` | 审核员离线审核 Co-op 投稿 | `--db-path --list --show --approve --reject --commit` | 写库（默认 dry-run） | 在用 |

## 5. 评测和测量

`scripts/eval_answers_live.py` 的 `--api-base` 指定接口，`--out` 指定输出目录，`--eval-run` 设置评测标记。
`--questions` 读取题目 JSON。`--plan-questions` 改问方案题。`--class-schedule FILE` 读取网站格式的本地课表。
题目可用 `asked_codes` 列出目录里没有的课号，用 `asks_description` 标记是否问课程介绍。
`--runs` 指定每题次数，`--max-calls` 限制总调用次数。`--dry-run` 只取资料、生成提示词和报告。
`--rescore RESULTS_JSON --out DIR` 离线重评已有回答，输出目录必须是新目录。

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/eval_answers_live.py` | 按 /chat 方式检查回答 | 见上方参数 | 联网取课、核对所选方案、调模型、写文件。重评只读写文件 | 在用 |
| `eval/answer_checks.py` | /chat 回答的检查器 | 模块 | —（纯函数） | 在用 |
| `eval/run_eval.py` | 进程内重建的 Recall@K、MRR 评测 | `--test-set --mode --db-path --out-json --k --rerank` | 读库、本地模型、写文件 | 在用（离线）。⚠️ 测线上性能用 `eval_via_api.py` |
| `eval/ragas_runner.py` | Ragas 指标（Faithfulness、Context Precision／Recall） | 模块 | 读库；调用方传入 LLM 客户端时调模型 | 在用 |
| `eval/probe_contract.py` | 连线上的探针共用的 fail-closed 规则，包括评测标记 | 模块 | — | 在用 |
| `eval/latency_metrics.py` | 统一的最近秩延迟分位数 | 模块 | — | 在用 |
| `eval/profile_eval.py` | 按固定的查询顺序做可选的性能分析 | 模块 | — | 在用 |
| `eval/route_world.py` | 合成的 /chat 世界：真实的路由、FAISS 和 BM25，模型用脚本代替，库只在内存里 | 模块 | 只用合成的内存库和替身模型 | 在用 |
| `eval/route_eval.py` | 离线合成 /chat 评测：检索、流式和回答分开打分 | 模块 | 只用合成的内存库和替身模型 | 在用 |
| `eval/route_ui.py` | 离线评测每轮带的历史和上下文课程、请求失败时写进历史的那句话：原来 Streamlit 页的做法，R8 搬来，行为不变 | 模块 | —（纯函数） | 在用 |
| `eval/route_guard.py` | 离线评测期间的进程审计钩子，拦下真实库、索引、网络和子进程 | 模块 | — | 在用 |
| `scripts/eval_route_offline.py` | 跑固定的合成 /chat 用例（`eval/route_cases_v1.json`），把报告写进一个新文件 | `--out`（必须是仓库外、已存在目录里的新文件） | 只写 `--out`；不碰真实 API、模型和库 | 在用（改聊天链路时当回归跑） |
| `scripts/probe_inference_latency.py` | 对指定的 /search 测固定查询序列的延迟 | `--base-url --n --label --out-dir --warmup --timeout` | 联网（请求 `--base-url`，带评测标记）、写文件 | 在用 |
| `scripts/probe_latency.py` | 进程内的 /search，用本机的库、索引和模型 | `--test-set --warmup --iterations --k --rerank --label` | 读库、本地模型 | 在用 |
| `scripts/profile_offline_search.py` | 只分析固定的合成内核 | `--trace` | 只用合成的内存库，不碰真实库和模型 | 在用 |
| `eval/n4_program_scope.py` | 用固定题目评「问的是哪个项目」的判定（`schemas/program_scope.py`），下面两个脚本共用 | 模块 | 只读仓库里的题目 | 在用 |
| `scripts/eval_n4_program_scope.py` | 跑上面的判定，跟改前的报告逐条比 | `--before --out-dir`（都要给；输出目录必须在仓库外） | 写文件 | 在用 |
| `scripts/eval_unlisted_program.py` | 离线核对「本站没有这个项目」的提示 | 可选 `--blind <文件>`。人工豁免一条多余提示用 `--redundant <题号>`，须配 `--blind` | 默认读仓库题目，另可读指定的 40 题盲评 JSON | 在用 |

## 6. 历史

一次性的脚本，留作复现依据，不删。

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/generate_test_set_v03.py` | 生成 v0.3 测试集（ADR-0015、0016） | `--db-path --base --out --seed --no-llm` | 读库、调模型、写文件 | 历史（v0.3 是 v0.4 的来源） |
| `scripts/augment_test_set_mixed.py` | 加 code_switched 类，做成 v0.3.1 | `--db-path --base --out --count` | 读库、调模型、写文件 | 历史 |
| `scripts/build_test_set_v04.py` | 用 pooling 和 LLM 判定做 v0.4 的多标签真值 | `--base-url --db-path --test-set --out --pool-k` | 联网、调模型、写文件 | 历史（重建 v0.4 时才用） |
| `scripts/validate_test_set.py` | 检查 v0.1 的 `eval/test_set.json` | 无参数 | 读库 | 历史（只管 v0.1） |
| `scripts/calibrate_rejection.py` | 标定 ADR-0018 的拒答门 | `--out --n-answerable` | 读库、调模型、本地模型、写文件 | 历史（结果在 `eval/rejection_calibration.json`，重新标定时才用） |
| `scripts/sweep_fusion_v03.py` | RRF 和凸组合的对比（ADR-0022） | `--test-set --out` | 读库、本地模型、写文件 | 历史 |
| `eval/sweep_blend_alpha.py` | α 网格搜索（KPI 4） | `--test-set --out-json --alphas --db-path` | 读库、本地模型、写文件 | 历史（`blend_alpha=0.4` 已经定了）。分位数的算法和 `latency_metrics.py` 不同 |
| `eval/sweep_reject_threshold.py` | 拒答阈值的 ROC 扫描 | `--test-set --out-json --thresholds --db-path` | 读库、本地模型、写文件 | 历史（阈值 0.05 已经定了） |
| `eval/compare_prompts.py` | 两份课程抽取结果的逐字段对比 | `--reference` | — | 历史（抽取提示词 v1、v1.1 那时用的） |
| `scripts/bench_path.py` | 比较 Windows H: 和 WSL2 家目录的 I/O | `--paths --blob-mb --write-decision` | 临时文件读写、删除 | 历史（结论见 ADR-0014：代码放 H:，运行数据放 WSL 家目录） |
| `scripts/probe_rmp.py` | 一次性的 RMP GraphQL 探测 | `--teacher --save --out-dir` | 联网、写文件（默认写到不进 git 的 `data/raw/rmp_probe/`） | 历史 |
| `scripts/smoke_hybrid_compare.py` | 早期纯向量和 hybrid 的对比冒烟 | 无参数 | 读库 | 历史 |
| `scripts/smoke_rag_query.py` | 早期的 RAG 冒烟 | 无参数 | 读库 | 历史 |
| `scripts/seed_aai6600.py` | 第一门 ground-truth 课 | `--db-path --output-dir` | 写库、写文件 | 历史，但测试还在用，不能删 |
| `scripts/seed_synthetic_courses.py` | 6 门合成课，用于排序实验 | 无参数 | 写库、删除 | 历史，但测试还在用，不能删 |

## 7. 其他脚本（非 Python）

| 文件 | 用途 | 怎么运行 | 会碰什么 | 状态 |
|---|---|---|---|---|
| `scripts/deploy.ps1` | 从 PC 把代码推到 NAS：上传代码和 `.env`、`docker compose up -d`、核对健康 | PowerShell，参数见文件开头 | **会碰 NAS**：登录、上传文件、重启容器 | 发布工具（`tests/test_deploy_script.py`） |
| `scripts/backup.sh` | 旧 PC 的 SQLite 和 FAISS 快照，缺项会跳过，不含模型和原始归档 | 先核对专用目录和获准的私有远端前缀，再按文件开头设置 | 上传并清理本地和远端旧文件。禁止上传用户数据到未经审定的网盘。保留原目录，在隔离目录恢复，验完整性、外键、索引映射和依赖 | 旧 PC 栈，NAS 用 `backup_daemon.py` |
| `scripts/enrich_week8_batch.sh` | 对固定的 15 门课逐个跑 `enrich_course_via_rmp.py --live --save`，最后重建 FAISS | `bash scripts/enrich_week8_batch.sh` | 联网、调模型、写库、重建索引 | 数据管线 |
| `scripts/start_stack.ps1` | 在 PC 上开两个窗口：uvicorn、cloudflared | `scripts\start_stack.ps1 -Local`；`-Pytorch`、`-ApiOnly` 见文件开头 | 读本机的库和索引、本地模型；**不加 `-Local` 时会起 cloudflared 隧道 `neu-compass`，接公网域名** | 本机开发栈。⚠️ 线上已经在 NAS 上跑这两个域名，在 PC 上请加 `-Local`，除非确定要让 PC 接公网流量 |
| `scripts/start_stack.bat` | 转发给 `start_stack.ps1`，绕开执行策略 | 双击，或在 cmd 里跑；参数原样转发 | 同 `start_stack.ps1` | 本机开发栈 |
| `scripts/stop_stack.ps1` | 停掉上面两个服务 | `scripts\stop_stack.ps1`；`-KeepCloudflared` 只停 WSL 里的 uvicorn | 结束本机进程 | 本机开发栈 |
| `scripts/stop_stack.bat` | 转发给 `stop_stack.ps1` | 双击，或在 cmd 里跑 | 同 `stop_stack.ps1` | 本机开发栈 |

## 不是脚本的文件

`eval/` 下的 `*.json` 是测试集、离线用例和历史评测结果，这里不逐个列。离线评测的用例在 `eval/route_cases_v1.json`。

## 删掉的脚本

2026-10-19 删掉了两个一次性的调试脚本：`scripts/debug_aai_lookup.py`（查 AAI 6640 为什么走不到别名路径）和 `scripts/debug_print_chat.py`（打印一份写死路径的 /chat 响应）。它们没有调用方，也没有测试；需要时可以在 git 历史里找回。
