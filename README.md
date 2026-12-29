# NEU-Compass

> 用结构化检索 + LLM 抽取破除 Northeastern 研究生**选课信息黑箱**。
> Course RAG 做流量入口,Co-op 数据做留存飞轮。

**Status**: Weeks 1-10 工程主线 ship 完毕 + v3.1 RAG quality 3-layer 上线 · **991 tests / 19s on WSL2** · 全 NEU catalog **6469 课**已 ingested + indexed · **公网软启动**: `https://api.neu-compass.me` + `https://compass.neu-compass.me`(origin 已搬到 UGREEN DXP 6800 Pro NAS,PC 可关机)· 项目相位 = `operational + signal-driven`(active sprint:[PLAN v3.0](docs/PLAN_v3.0.md))。Week 9 加做 ONNX Runtime backend 实测,startup 70s → 6s(详见 [perf_week9_results.md](docs/perf_week9_results.md))。v3.1 把 chat 路径从"hybrid 凑合"升级成 alias → program ontology → hybrid+reranker+reject 三层 + chat_v2 prompt(详见 [v3_1_rag_quality.md](docs/v3_1_rag_quality.md))。Week 10 把整套 stack 容器化迁到 NAS + 接通 Iris Xe iGPU(`optimum-intel` 直接 OpenVINO IR 路径,NAS 上 /search p50 **8s → 2.3s**,api RAM **17GB → 4.9GB**)。
**Hardware tested on**: RTX 5090 + Ubuntu 24.04 + cu130 + torch 2.11
**English**: [README.en.md](README.en.md)

---

## 一句话现状

| 维度 | 实测数字 |
|---|---:|
| 测试套件 — ADR-0029 deep links 后 | **991 tests / ~19 s** |
| `/search` p50 latency — PyTorch baseline (实测 RTX 5090) | **43.82 ms** |
| `/search` p50 latency — ONNX + CUDA EP (实测 RTX 5090) ⭐ | **40.09 ms** (-8.5%) |
| `/search` p99 latency PyTorch / ONNX | 117.97 / **54.74 ms** (-53.6%) |
| Lifespan startup PyTorch / ONNX ⭐ | 70 s / **6 s** (-91%) |
| **`/search` p50 — NAS Iris Xe + optimum-intel OpenVINO IR** ⭐ | **~2310 ms** (10 query smoke,reranker on) |
| **`/search` p50 — NAS pool=10 + int8 reranker (ADR-0017, live-API n=42)** ⭐ | **849 ms** (p95 1167,R@5 无损,api RSS 4.9→3.5GB) |
| **Eval R@5 / MRR — 校准拒绝门控 (ADR-0018, live-API 生产路径)** ⭐ | **0.568 / 0.544** (误拒 4→1,adversarial 4/4 保持,延迟持平) |
| **Eval R@5 / MRR — test_set v0.3 (n=104) + 门控 v4 + HyDE rescue (ADR-0019)** ⭐ | **0.762 / 0.721** (误拒 **0**/92,adversarial 10/12,p50 893ms) |
| **Eval R@5 / MRR — + 词汇层 ADR-0020 (doc2query+中文BM25+缩写词表)** ⭐ | **0.778 / 0.723** (中文类 0.92,q093 CRM 歧义修复 top1 正解,p95 1.2s) |
| **Eval R@5 / MRR — + 凸组合融合 ADR-0022 (w=0.7, α=0.4 重确认)** ⭐ | **0.789 / 0.745** (中文类 **1.000**,误拒 0/92,p50 844ms) |
| **Eval R@5 / MRR — test_set v0.3.1 (n=116 +code_switched) + 瘦身镜像 (ADR-0023)** ⭐ | **0.799 / 0.743** (中英混合类 0.917 已覆盖,镜像 9GB→**2.59GB**) |
| **Eval R@5 / MRR — test_set v0.4 多标签口径 (ADR-0024, 同一系统)** ⭐ | **0.863 / 0.931** (104 道有答案的题里 93 道头一条就对,89.4%;R@5 的分母封顶 5,不封顶是 0.776,28 道题的答案多于 5 门;medium 0.644→0.762 证实评测假阴性;ColBERT 迁移否决) |
| **api 容器 RSS — NAS (reranker on + Iris Xe)** | **4.9 GB** (vs ONNX+CPU 17 GB) |
| **NAS 冷启 lifespan(OpenVINO compile cache 持久化)** | **13 s** (首次 ~50 s,缓存命中后 5 s) |
| Eval R@5 / MRR — `hybrid_with_alias` (α=1.0) | 0.601 / **0.603** |
| Eval R@5 / MRR — `+rerank` only (α=0.0) | **0.636** / 0.545 |
| **Eval R@5 / MRR — Z-score blend α=0.4** (ADR-0015 locked) | 0.621 / 0.575 |
| Adversarial rejection at T=0.05 sigmoid (ADR-0016) | **4/4** 命中,真 R@5 损失 -0.066 |
| Boundary queries hit rate (alias / slang / no-space code) | **6/6 = 1.000** |
| BM25 stopword-filter inversion gap | +0.001 → **+0.016** (16x) |
| WSL home vs H 盘 (SQLite write) | **77x faster** (ADR-0014) |
| Co-op seed records 入库 | **30 条 (12 quant / 8 big_tech / 5 biotech / 5 startup)** |
| Schema 版本 | 数据库 **1.7**;课程记录 1.1 |
| 测试套件 — Week 9 baseline | 679 tests / ~13 s |

实测数字 + 决策依据:[docs/PLAN_v2.2.md](docs/PLAN_v2.2.md) (Week 7 sprint) + [docs/adr/0015-z-score-blending.md](docs/adr/0015-z-score-blending.md) (α 决策) + [docs/adr/0016-reranker-reject-threshold.md](docs/adr/0016-reranker-reject-threshold.md) (T 校准) + [docs/rag_smoke_results.md](docs/rag_smoke_results.md) + [docs/path_decision.md](docs/path_decision.md)。

## Week 7 ship 状态(KPI)

| KPI | 状态 | 备注 |
|---|---|---|
| 1. 公网 URL serving FastAPI | ✅ | api.neu-compass.me 200 / 6469 indexed |
| 2. ≥ 200 真 query | 🟡 | 等团队 traffic |
| 3. ≥ 5 contributors OAuth | 🟡 1/5 | OAuth round-trip 已通过(域白名单 + JWT verify + upsert)|
| 4. ADR-0015 α 决策 | ✅ | α=0.4 锁定 + ADR-0016 阈值 0.05 校准 |

## Week 8 ship 状态

| § | 交付 | 状态 |
|---|---|---|
| 3.3 | CS 5200 prompt v1.1 强约束 evidence_snippets + 12 测试 + live smoke | ✅ |
| 3.5 | google.genai SDK migrate(google.generativeai EOL 解除)+ dict-path schema bypass | ✅ |
| 3.7 | Portfolio packaging:postmortem · system arch · metrics · roadmap v3 · runbooks | ✅ |
| Path A | UX overhaul(hero / filters)+ 后端 reliability(N+1 / readiness / chat gate)+ structured error handler | ✅ |
| 3.4 | 16 课 enrich(需主授名,scope 决策跳过)| ⏭️ |
| 3.8 | OAuth secret rotate(项目寿命短,跳过)| ⏭️ |
| 3.1 / 3.2 / 3.6 / 3.9 / 3.10 | 等真 query log 触发 / 浏览器 F12 复测 | ⬜ |

详见 [docs/PLAN_v2.3.md](docs/PLAN_v2.3.md) + [docs/PLAN_v2_3_1.md](docs/PLAN_v2_3_1.md)(hardened review)。

## Week 9 ship 状态(perf 实测)

| § | 交付 | 状态 | 实测 |
|---|---|---|---|
| Day 1 | ONNX Runtime backend(rag/onnx_backend.py + export script + 13 测试 + runbook) | ✅ ship | startup 70s → 6s,p50 -8.5% (RTX 5090 + CUDA EP) |
| Day 2 | torch.compile + latency benchmark script + 5 测试 | ✅ ship | torch.compile path **不可用**(Blackwell + FlagEmbedding hang) |
| - | TensorRT EP 路径 | ⏭️ blocked | ORT 1.25 cu12 vs user cu130 ABI mismatch,等 ORT 1.26+ |

详见 [docs/perf_week9_results.md](docs/perf_week9_results.md)(完整对比 + 4 类发现 + 部署建议)。

**项目相位 → v3.0**:engineering 主线 ship 完毕,signal-driven 模式启动。Active sprint plan: [PLAN v3.0](docs/PLAN_v3.0.md)。

## v3.1 ship 状态(RAG quality 3-layer)

| Layer | 交付 | 状态 |
|---|---|---|
| Layer 1 | [chat_v2 prompt](llm/prompts/chat_v2.py)(program-prefix discipline + foundational level)+ chat 路径加 reranker reject | ✅ ship |
| Layer 2 | [QueryFilters schema](schemas/query_filter.py) + [regex prefix extractor](llm/query_filter_extractor.py)(LLM hook ready)+ [retriever `primary_code_prefix` filter](rag/retriever.py)| ✅ ship |
| Layer 3 | schema v1.2(`programs` / `program_required_courses` / `course_prerequisites`)+ [ProgramRepository](db/program_repository.py) + [AAI MS PoC seed](data/program_seed/aai_ms.json)(23 课 + 10 prereq)+ chat 路径 program-aware shortcut | ✅ ship |
| 顺手 | `query_normalizer` re.ASCII(中文嵌入 NL 抓 course code)+ Streamlit 4 个 button bug + cross-lingual reject scoping | ✅ ship |

实测:`POST /chat "AAI 专业第一学期推荐"` → matched_via=program · 1.28ms 直查 · LLM 答出 5xxx foundational 序列(替换之前 chat_v1 路径返回的 ALY/ARTG/BINF 跨学科 noise)。详见 [docs/v3_1_rag_quality.md](docs/v3_1_rag_quality.md)。

## Week 10 ship 状态(NAS 生产部署 + Iris Xe GPU offload)

把整套 stack 从 PC(本来要 24/7 开机给域名站台)迁到 UGREEN DXP 6800 Pro NAS。**PC 终于可以关机**,公网走 Tailscale + NAS-local cloudflared,不再有"开发机当服务器"的拉扯。

| § | 交付 | 状态 | 实测 |
|---|---|---|---|
| 部署形态 | docker compose 三服务(api + ui + cloudflared)+ Cloudflare Tunnel connector 搬家到 NAS;PC 端 cloudflared 退役 | ✅ ship | 三容器 healthy, restart=0 |
| 硬件 | NAS 升 2×16GB DDR5 SODIMM 双通道(从笔记本拆装,边际成本接近零)| ✅ ship | 7.5GB → 32GB,reranker 可常驻 |
| 推理 backend | 第三条 inference path:`optimum-intel` 直接 OpenVINO IR + `OVModelForFeatureExtraction` / `OVModelForSequenceClassification`,target Iris Xe iGPU | ✅ ship | /search p50 **8s → 2.3s** (-71%) |
| 内存占用 | api 容器 RSS(OpenVINO CPU buffer → GPU)| ✅ ship | 17GB → **4.9GB** (-71%) |
| 启动 | OpenVINO GPU 编译缓存持久化 (`CACHE_DIR=/data/openvino_cache`)| ✅ ship | 冷启 70s → 13s |
| 自动化 | `scripts\deploy.ps1` 一键部署(tar-pipe 代码 + scp .env + 远程 `docker compose up -d --build` + Tailscale 健康探测)| ✅ ship | 增量 deploy ~30s |
| 拒绝层回归 | ADR-0016 (T=0.05) 在新 backend 上回归测试 | ✅ ship | gibberish query → matched_via=`rejected`, max_sigmoid 0.000 < 0.05 |

**踩坑链(完整 postmortem)**: 第一条尝试路径是 `ONNX → onnxruntime-openvino → Intel GPU plugin`,bge-m3 ONNX 里的 u8 `GatherND` 算子 Intel GPU 编译失败(`No layout format available for gathernd:bfyx, u8`)。HETERO 模式 plugin 谎报支持然后 runtime 炸;AUTO 模式启动 OK 但 reranker `score()` 命中 OpenVINO CPU plugin 的 shape-cache bug 返 500。**真正的解是绕开 ONNX 中间层** — 直接 `optimum-cli export openvino` 生成 OpenVINO IR(u8 索引在这条路径里以 int64 落地),用 optimum-intel 的 `OVModel*` 类加载,`device="GPU"` 一次过。新 backend 代码 [rag/openvino_backend.py](rag/openvino_backend.py) + 导出脚本 [scripts/export_openvino.py](scripts/export_openvino.py) + lifespan 分支 [api/main.py:`_build_openvino_stack`](api/main.py)。运行时部署 [Dockerfile](Dockerfile) + [docker-compose.yml](docker-compose.yml)。

**还能再压**(留作 signal-driven 触发):reranker 跑 20 个 query-doc pair × seq_len=512 是 p50 的 bottleneck — 三个 lever 都没拉:(a) hybrid pool 20→10 砍 ~50% 延迟,代价 recall 略降;(b) `OvReranker.reshape()` 静态 shape 编译;(c) `--weight-format int8` 量化 reranker。
**2026-06-11 更新**:lever (a) + (c) 已拉(ADR-0017)— live-API eval 实测 recall **零损失**(论文 arXiv:2411.11767 预测成立),p50 2019→**849ms**。lever (b) 仍未动;下一量级要换 late-interaction 架构,见 [docs/optimization_2026_06.md](docs/optimization_2026_06.md)。

---

## 架构

```
HTTP API (FastAPI)  · Public:  https://api.neu-compass.me
─────────────────────────────────────────────────────
  POST /search     认项目和课号 → 向量 + BM25 → 重排 → 拒答门 (见下)
  GET  /course/{id}  Course Pydantic dump
  POST /coop       只收进待审队列,不直接公开
  GET  /coop       列策展的种子,和审核后同一 (公司, 岗位, 学期) 凑到两个投稿人的投稿;细节按贡献解锁
  POST /chat       完整回答按 meta → tokens → done 输出 NDJSON
                   模型写到一半停、或到了时限，就停在最后一个 token，不发 error 或 done
  POST /auth/callback  Google OAuth code → JWT verify → upsert_login
  GET  /health, /ready

  ↓                                    ↑
  ↓  (web front end: web/, React)      ↑
  ↓  api/chatStream.ts reads the       ↑
  ↓  NDJSON stream; login is the       ↑
  ↓  API's HttpOnly cookie             ↑

查询路径 (照线上的设置画,写在 docker-compose.yml;跟代码默认值不同的,默认值写在 [ ] 里)
─────────────────────────────────────────────────────
  user query
    │
    ├─→ prepare_scope: 是不是在问某个项目的培养方案,有没有指定开课院系 (不调模型)
    │     能照方案列的   → 直接列方案里的课 (matched_via='program')
    │     指定了开课院系 → 只在这些院系里搜;说不要的就排除
    │     拿不准是哪个   → 409,让学生点一下
    │
    ├─→ query_normalizer → AliasRepository.resolve (v_course_lookup)
    │     认得的课号或简称 → 过得了筛选条件,就直接返回 (matched_via='alias')
    │
    └─→ HybridRetriever: 取 10 个候选 [20],要的条数更多就取那么多 (ADR-0017)
          ├── 向量: bge-m3 → FAISS IndexIDMap
          └── BM25: rank_bm25,滤停用词,中文按二元组切 (ADR-0020)
              ↓
            融合: 两路分数各自归一,0.7·向量 + 0.3·BM25 [RRF, k=60] (ADR-0022)
              ↓
            SQLite rehydrate (status='indexed' only)
              ↓
            bge-reranker-v2-m3 给候选打分
              ↓
            拒答门: 逻辑回归看重排分、向量分、BM25 分 (汉字过三成的问句不看,换成一个固定的补偿)、
              │     像不像不存在的课号 (ADR-0018) [只看重排的最高分,低于 0.05 就拒 (ADR-0016)]
              ├─→ P ≥ 0.4: 按 0.4·融合分 + 0.6·重排分 排序 (先做 Z-score,ADR-0015)
              │     → 前 k 门 (matched_via='hybrid')
              ├─→ 0.05 ≤ P < 0.4,又不像课号,当天还有模型次数: 请小模型看是不是在问课;是就补一段假想的
              │     课程描述,再搜一遍 [不看,直接拒] (ADR-0019)
              └─→ 其余: matched_via='rejected' + reason

  /chat 的搜索走同一条路,追问时可以直接接着上一轮的课 (matched_via='context')。再把搜到的课,
  和查得到的方案、先修规则、课表交给 Gemini 3.8 Flash 写回答;有几种问法只给固定的话,不调模型


数据路径 (ADR-0013: SQLite 是真相源)
─────────────────────────────────────────────────────
  scrapers/syllabus.py (PyMuPDF)        ─┐
  scrapers/neu_catalog.py (live)        ─┤  (232 dept, 6446 课)
  scrapers/rmp.py (live, GraphQL)       ─┤  (NEU school id verified)
  scrapers/reddit.py (PRAW, mock-only)  ─┘
                ↓
        scripts/ingest_neu_catalog.py / enrich_course_via_rmp.py
                ↓
          llm/prompts/: extract_v1_1.py (抽取) / chat_v4.py (回答,提示词 4.13)
                ↓
          Gemini 3.5 Flash-Lite (structured output) / 3.8 Flash (streamed answers)
                ↓
          CourseRepository.upsert() → status='pending'
                ↓
          rag/embedder.py (bge-m3, lazy load) + rag/index.py
                ↓
          mark_pending_indexed.py → status='indexed'
```

---

## 快速开始

命令在 WSL2 的 Ubuntu、Linux 和 macOS(Apple 芯片,14 以上)里都一样,每块可以整块贴进终端。Windows 上除了头一步,都在 WSL2 里跑。网页要 Node 24。

### 一次性环境配置

**1. 系统工具**

- **Windows**:在管理员 PowerShell 里跑 `wsl --install -d Ubuntu-24.04`。第一次打开 Ubuntu 时设用户名和密码。有 NVIDIA 显卡的,在 Ubuntu 里跑 `nvidia-smi` 应该看得到它。
- **macOS**:跑 `xcode-select --install`,装苹果的命令行工具:git 在里面,有几个小包也要用它现场编译。

**2. uv**(装在自己的用户目录,不用 sudo),装完重开一个终端:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**3. 代码和依赖**。Linux 上第一次约 6 分钟,主要是 PyTorch 和 CUDA 的库;Mac 上要下的少得多。Python 写明 3.12:不写的话,电脑上没有合适的 Python 时 uv 会去拿最新的,锁定的 PyTorch 没有给它的包。

```bash
git clone https://github.com/SimonShenhw/neu-compass.git
cd neu-compass
uv venv --python 3.12
uv sync --extra dev
```

**4. 测试**(七千多条,CI 上约 5 分钟)。要在建 `.env` 以前跑:离线评测那几组旁边有 `.env` 就拒绝跑。

```bash
GEMINI_API_KEY=placeholder uv run pytest tests/
```

**5. 先看一眼网页**,不要显卡、模型和密钥:用编的数据起一个本机接口,

```bash
GEMINI_API_KEY=placeholder uv run python -m tests.support.dev_api
```

另开一个终端,在 `neu-compass` 的上一级文件夹里起网页,再打开 `http://127.0.0.1:5173/`。详见 [web/README.md](web/README.md)。

```bash
cd neu-compass/web
npm ci
npm run dev
```

看完把接口按 Ctrl+C 停掉:真的接口也用 8000 端口。网页可以留着。下面几步接着在第一个终端里做,位置是仓库根目录。

**6. 配置**

```bash
cp .env.example .env
```

打开 `.env` 填 `GEMINI_API_KEY`;要登录,再填 `GOOGLE_OAUTH_CLIENT_ID`、`GOOGLE_OAUTH_CLIENT_SECRET` 和 `SESSION_SECRET`;本机的网页要连这个接口,把最后一行 `WEB_ORIGINS` 前面的 `#` 去掉。代码放在 Windows 盘上(`/mnt/` 底下)的,把 `SQLITE_PATH`、`FAISS_INDEX_PATH` 改到 WSL 的家目录里,SQLite 写入实测快 77 倍([ADR-0014](docs/adr/0014-h-drive-code-wsl-data.md))。这两个设置可以写完整路径，也可以用 `~` 或 `~/` 开头的路径指向当前用户的家目录，示例见 [docs/wsl2_setup.md](docs/wsl2_setup.md) 第 3 节。别的情况用默认的 `./data` 就好。

### 端到端跑通整个 catalog (Week 7 后的标准路径)

跑模型的设备自己挑:有 NVIDIA 显卡用它,Mac 用苹果显卡,都没有就用 CPU,慢得多。第一次用到时会自动下载两个模型,共约 7 GB。

建库建表(新装必须先跑;可以重复跑),抓全 NEU catalog(约 25 分钟,每秒一个请求,断了再跑会接着抓),入库 SQLite 并自动连上 cross-list aliases:

```bash
uv run python scripts/init_db.py
uv run python scripts/scrape_neu_catalog.py
uv run python scripts/ingest_neu_catalog.py
```

重建 FAISS(整个 catalog 连加载模型:RTX 5090 上约 85 秒,其中推理约 25 秒;M5 Ultra 的苹果显卡上 28 秒,只用它的 CPU 要 4 分多钟;普通台式机的 CPU 估计 20 分钟上下),把 status 翻成 'indexed',加载 slang 字典(39 条,对应 7 门课):

```bash
uv run python scripts/rebuild_faiss.py --all
uv run python scripts/mark_pending_indexed.py
uv run python scripts/load_slang_dict.py
```

Co-op 种子可选:整理好的 curated.json 不进仓库,格式见 `data/coop_seed/template.example.json`,用 `uv run python scripts/ingest_coop_seed.py --file data/coop_seed/curated.json --commit` 入库。

验真实 query 跑通。在本机照代码默认值跑(RRF + α=0.4 + T=0.05),不是线上那套设置:

```bash
uv run python eval/run_eval.py --mode hybrid_with_alias --rerank --with-rejection
```

另外三个:ADR-0015 的 9 个 α、ADR-0016 的 9 个 T、延迟(p50 约 40ms,只算 hybrid):

```bash
uv run python eval/sweep_blend_alpha.py
uv run python eval/sweep_reject_threshold.py
uv run python scripts/probe_latency.py
```

### 起 API

**一键启动(Windows + WSL2,v3.1 加)**。仓库和数据的位置写死在 `scripts/start_stack.ps1` 开头(`$ProjectRoot`、`$WslProject`、`$DataDir`),别的机器先改那几行,或者用下面的手动启动。不带参数的那条还要先导出 ONNX 模型(见 [docs/tensorrt_runbook.md](docs/tensorrt_runbook.md)),并配好 cloudflared:

```cmd
scripts\start_stack.bat              # uvicorn + cloudflared
scripts\start_stack.bat -Local       # 本地 only(skip cloudflared)
scripts\start_stack.bat -Pytorch     # 用 PyTorch backend(~70s 而非 ~6s)
scripts\start_stack.bat -ApiOnly     # 只起 uvicorn

scripts\stop_stack.bat               # 全停(含关 spawned -NoExit 窗口)
```

启动器会做 pre-flight check(.env / WSL distro / SQLite + FAISS / ONNX 模型 / cloudflared / 端口冲突),起两个新 PowerShell 窗口分别跑各 service,window title 用 `neu-compass : <service>` 一眼区分,uvicorn `/ready` 200 才起 cloudflared(避免 startup race 满屏红)。⚠️ 线上已经在 NAS 上跑这两个域名,在 PC 上请加 `-Local`。详见 [scripts/start_stack.ps1](scripts/start_stack.ps1) 注释。

**手动**(debug 用;Linux、macOS 用这个)。启动时预热约 70 秒,加载 bge-m3 和 bge-reranker:

```bash
uv run uvicorn api.main:app --host 0.0.0.0 --port 8000
```

前端是 `web/` 里的 React 新前端,本地开发见 [web/README.md](web/README.md)(Streamlit 版 R8 删了)。

要从公网访问,另开一个终端起 Cloudflare Tunnel,详见 [docs/cloudflare_tunnel.md](docs/cloudflare_tunnel.md) §11(实测部署:Windows 边 cloudflared,api.* + compass.* 双子域映射):

```bash
cloudflared tunnel run neu-compass
```

### 公网入口

| URL | 用途 |
|---|---|
| `https://api.neu-compass.me` | FastAPI canonical (Andy 前端 / curl 调) |
| `https://compass.neu-compass.me` | 学生用的网站:React 新前端(`web/`),2026-11-02 起;之前的 Streamlit 版 R8 删了 |

Origin 自 Week 10 起跑在 NAS(Tailscale 内网 + cloudflared 容器),PC 不需要常开。NAS-side stack 在 [docker-compose.yml](docker-compose.yml),改完代码 `scripts\deploy.ps1` 一键推送 + 重建 + 健康探测。

---

## 项目结构

```
neu-compass/
├── schemas/        Pydantic models (course v1.1, alias, coop, user, program v3.1, query_filter v3.1)
├── db/             SQLite repositories (course, alias, coop, user, program v3.1) + connection
├── scrapers/       syllabus + neu_catalog (live) + rmp (live) + reddit (PRAW, mock-tested)
├── llm/            Gemini client (+ stream) + formatter + prompts/{extract_v1, extract_v1_1, chat_v2, chat_v3, chat_v4 (在用)} + query_filter_extractor (v3.1) + alias_detector + review_enrichment
├── rag/            embedder (bge-m3) + FAISS index + retriever + hybrid (BM25+RRF + stopwords) + hyde + reranker (bge-reranker-v2-m3) + onnx_backend (ORT EP) + openvino_backend (optimum-intel direct IR, Week 10)
├── eval/           test_set v0.2 (42 q) + run_eval (4 modes) + Ragas + compare_prompts
├── api/            FastAPI: main + dependencies + models + logging + routes/{health,search,course,coop,chat,auth}
├── web/            React 新前端(Vite + TypeScript),compass 2026-11-02 起用它;见 web/README.md
├── scripts/        init_db / seed / load_slang / scrape / ingest / rebuild_faiss / mark_indexed / probe_rmp / probe_latency / enrich_course_via_rmp / validate_test_set / export_models_onnx / export_openvino (Week 10) / start_stack / stop_stack / deploy (Week 10)
├── data/           slang_dict.json + ground_truth/ (gitignored)
├── docs/           PLAN_v1.3 / v2.0 / v2.1 + ADRs + annotation_guide + pii_redaction + cloudflare_tunnel
├── tests/          601 tests / fixtures/ (real NEU + RMP HTML/JSON snapshots)
├── Dockerfile      Week 10 — multi-stage prod image, base bookworm + intel-opencl-icd for Iris Xe
├── docker-compose.yml  api + web + backup + cloudflared, /dev/dri 直通 + render/video group_add
└── .dockerignore   Week 10 — build context exclusions
```

---

## 关键决策 (ADRs)

- **[ADR-0001](docs/adr/0001-sqlite-faiss-vs-milvus.md)** SQLite + FAISS 而非 Milvus
- **[ADR-0013](docs/adr/0013-sqlite-as-source-of-truth.md)** SQLite 是真相源, FAISS 可重建
- **[ADR-0014](docs/adr/0014-h-drive-code-wsl-data.md)** 代码 H 盘 + 运行时数据 WSL home (77x 实测)
- **[ADR-0015](docs/adr/0015-z-score-blending.md)** Z-score 混合 RRF + reranker (α=0.4) — Week 7
- **[ADR-0016](docs/adr/0016-reranker-reject-threshold.md)** Reranker 拒绝阈值 0.05 (数据校准,从 spec 0.4 下调) — Week 7
- **[ADR-0017](docs/adr/0017-nas-rerank-pool-int8.md)** NAS rerank pool 20→10 + int8 reranker (live-API 实测 p50 -58% 质量无损) — 2026-06
- **[ADR-0018](docs/adr/0018-calibrated-rejection-gate.md)** 校准拒绝门控 (sigmoid+BM25+vec+code-miss 逻辑回归,R@5 +7.5%,误拒 -75%) — 2026-06
- **[ADR-0019](docs/adr/0019-hyde-rescue-pass.md)** HyDE rescue pass (拒绝后 LLM 二审 + 检索重试,误拒归零,主路径零开销) — 2026-06
- **[ADR-0020](docs/adr/0020-doc-expansion-vocabulary-layer.md)** 词汇层 (doc2query 扩展 + CJK bigram 中文 BM25 + 520 词条缩写词表,R@5 0.762→0.778) — 2026-06
- **[ADR-0021](docs/adr/0021-session-token-auth.md)** 签名 session token 鉴权 (itsdangerous Bearer + OAuth state CSRF,X-User-Id stub 退役) — 2026-06
- **[ADR-0022](docs/adr/0022-convex-fusion.md)** 凸组合融合替代 RRF (w=0.7,MRR +3%,中文类满分;α=0.4 v0.3 重确认) — 2026-06
- **[ADR-0023](docs/adr/0023-image-slim-and-code-switched.md)** 镜像瘦身 9GB→2.6GB (uv.lock 零改动) + 中英混合查询实测已覆盖 (0.917) — 2026-06
- **[ADR-0024](docs/adr/0024-multilabel-eval-colbert-verdict.md)** 多标签评测 v0.4 (池化+UMBRELA 标注,MRR 0.931) + ColBERT 迁移否决 — 2026-06

完整 ADR: [docs/adr/](docs/adr/)

---

## 主要文档

| 文档 | 内容 |
|---|---|
| [docs/PLAN_v3.0.md](docs/PLAN_v3.0.md) | **当前 sprint** (Week 9+ operational + signal-driven phase) |
| [docs/v3_1_rag_quality.md](docs/v3_1_rag_quality.md) | **v3.1 closeout**:chat 路径 3-layer (alias → program ontology → hybrid) 重构 + 4 个 frontend bugfix |
| [docs/perf_week9_results.md](docs/perf_week9_results.md) | Week 9 perf 实测 report(ONNX/TRT/torch.compile 4 类路径实战) |
| [docs/PLAN_v2.3.md](docs/PLAN_v2.3.md) | Week 8 sprint(shipped — 见 §10 closeout)|
| [docs/PLAN_v2_3_1.md](docs/PLAN_v2_3_1.md) | Week 8 sprint hardened review(shipped partial — 见 §10 closeout)|
| [docs/postmortem_week7.md](docs/postmortem_week7.md) | Week 7 部署 8 类踩坑 + 共同主题(portfolio 用)|
| [docs/system_architecture.md](docs/system_architecture.md) | 系统架构 5 张 mermaid 图(topology · query · data · auth · modules)|
| [docs/portfolio_metrics.md](docs/portfolio_metrics.md) | Canonical metrics cheatsheet(latency · quality · scale · cost)|
| [docs/roadmap_v3.md](docs/roadmap_v3.md) | v3.0+ roadmap(社交层 · learnable blending · ColBERT · 移动端)|
| [docs/oauth_secret_rotation.md](docs/oauth_secret_rotation.md) | OAuth client_secret rotate runbook(5 min)|
| [docs/tensorrt_runbook.md](docs/tensorrt_runbook.md) | ONNX Runtime / TensorRT 加速 runbook(47ms → ~17ms RTX 5090,350ms → ~80ms NAS Iris Xe)|
| [docs/PLAN_v2.2.md](docs/PLAN_v2.2.md) | Week 7 sprint (shipped — 见 §9 closeout) |
| [docs/PLAN_v2.1.md](docs/PLAN_v2.1.md) | Week 6 checkpoint (ship state) |
| [docs/PLAN_v2.0.md](docs/PLAN_v2.0.md) | Week 5 checkpoint (历史) |
| [docs/PLAN_v1.3.md](docs/PLAN_v1.3.md) | 8 周原始规划 |
| [docs/api_contract.md](docs/api_contract.md) | **HTTP API 契约** (curl + 响应 shape, 前端使用) |
| [docs/cloudflare_tunnel.md](docs/cloudflare_tunnel.md) | Cloudflare Tunnel 部署 runbook (含 Windows/WSL2 §11 实测路径) |
| [docs/wsl2_setup.md](docs/wsl2_setup.md) | WSL2 + uv + GPU 配置实测路径 |
| [docs/annotation_guide.md](docs/annotation_guide.md) | 双盲标注 SOP |
| [docs/pii_redaction.md](docs/pii_redaction.md) | PII 脱敏 380 行操作指南 |
| [docs/rag_smoke_results.md](docs/rag_smoke_results.md) | 端到端 RAG 实测 (Week 4-5) |
| [docs/path_decision.md](docs/path_decision.md) | ADR-0014 实测证据 (77x) |

---

## 红线 (合规 + 安全)

- **非商业**: 不商业化, 不收款, 不接受投资 (PLAN §9 红线)
- **个人 API key 独立**: 不共享, 不进对话/Slack/邮件/截图
- **pre-commit detect-secrets 严格模式**: 任何 secret 入 commit 直接 fail
- **PII k-anonymity 强制**: `POST /coop` 只收进待审队列 (201),不直接公开;人工脱敏审核,审核后的三元组 (company, role, term) 凑到至少两个不同的投稿人才公开,server-side 强制(见 [docs/coop-moderation.md](docs/coop-moderation.md))
- **OAuth 域名白名单**: `is_email_allowed` 走 split-on-`@` 精确匹配,**禁止子串攻击** (`attacker@husky.neu.edu.evil.com` 必拒)
- **API 鉴权 (ADR-0021)**: `POST /coop` 等写路径要登录:`Authorization: Bearer <session_token>`,没带这个头就认 API 的 HttpOnly 会话 cookie(网页用的是它,写请求另查来源,防 CSRF)。两种都是 itsdangerous 签名,仅 `POST /auth/callback` 经 Google OAuth 后签发;OAuth 回调带 `state` CSRF 一次性核销

详见 [docs/pii_redaction.md](docs/pii_redaction.md) + [PLAN v2.1 §3](docs/PLAN_v2.1.md)

---

## License

暂不授权：MVP 阶段不发布 license，保留所有权利；暂不接受外部 contribution PR。
