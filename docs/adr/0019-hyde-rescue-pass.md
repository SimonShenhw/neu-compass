# ADR-0019: HyDE rescue pass — 门控拒绝后的 LLM 二审 + 检索重试

## 状态

Accepted - 2026-06-11 (生产启用 HYDE_RESCUE=true;与 ADR-0018 v4 门控配套)

## 背景

ADR-0018 v4 门控把误拒降到 2/92,但残留的两条是证据门控在原理上够不到的:

- q018 "VC dimension PAC learning theory" — cross-encoder 对"纯术语 query ×
  正确课程描述"打 0.005([Match Your Words, ECIR'22](https://arxiv.org/abs/2112.05662):
  神经 ranker 对训练中罕见的术语系统性失灵)
- q093 "CRM 认知偏差 团队决策" — embedding 把 CRM 读成客户关系管理
  (实际是 Crisis Resource Management,缩写歧义)

文献同时警告 HyDE **不能全局应用**([Weller et al., EACL'24](https://arxiv.org/abs/2309.08541):
扩写伤害强检索器,只在弱信号区间有收益;[SIGIR'25](https://arxiv.org/abs/2505.12694) /
[Not All Queries Need Rewriting](https://arxiv.org/html/2603.13301) 同向)。
被门控拒绝的查询恰好就是那个弱信号区间 → **rescue 只在拒绝后触发**,
主路径 847ms p50 一毫秒不涨。

## 设计 (rag/hyde.py `rescue_expand` + api/routes/common.py `attempt_hyde_rescue`)

门控拒绝后:

1. **确定性守卫(不问 LLM)**:query 含课程号形状 token(`query_has_code_pattern`)
   → 直接维持拒绝。到达门控 = alias 层已 miss = 课不存在;live 实测
   Gemini 会把 "AAI 9999" 判成合理查询并编出描述,守卫堵住该回归
2. **一次 Gemini 调用做二审**(temperature=0,判定必须确定;0.3 时
   "time travel paradox engineering" 的判决在多次运行间翻转):
   - 判定不是找课查询(乱码/作业/校务/闲聊/虚构主题)→ 输出 REJECT,
     维持拒绝 — 垃圾查询拿不到第二次机会
   - 是 → 输出假设课程描述(英文,按上下文展开缩写 — 同时打 q093 的
     缩写歧义和中文查询的跨语言对齐)
3. **重检索**:`原query\n\n描述` 进 hybrid(HyDE prepend-original 模式,
   embedder 看到分布对齐的扩写,BM25 看到展开的词汇)
4. **重排序用原始 query**(不是 HyDE 文本)— 返回排序仍反映用户真实所问;
   rejection 关闭(LLM 判决已替代证据门控回答"可答性")
5. 任何失败(LLM 错误/空检索)降级回原拒绝,绝不 500

成本:仅 would-be-rejected 查询(v0.3 实测 ~12% 流量)付 1 次 Flash 调用
+ 1 次检索,该类查询延迟 3-9s(原来是立即返回"无匹配"— 用户拿到结果
比拿到拒绝值得等)。

## v0.3 held-out 实测 (live API, eval/api_eval_v03_hyde_rescue.json)

| 指标 (n=104) | v4 门控 | +rescue |
|---|---:|---:|
| R@5 | 0.7563 | **0.7618** |
| MRR | 0.7105 | **0.7214** |
| 误拒(92 可答) | 2 | **0** ✅ |
| adversarial 捕获 (12) | 11/12 | 11/12* |
| p50 / p95 | 847/1120 ms | 893/2942 ms(p95 含 rescue 的 LLM 调用) |

更正（2026-12-28）：`eval/api_eval_v03_hyde_rescue.json` 中，+rescue 整套实测为 10/12，q100、q104 未拒。该列的 11/12 来自修改提示词后单独重测 q104，未重跑整套，也未留存单题重测结果。

q018 被救回且 **top-1 即正确课程**(RR=1.0);q093 救回但检索仍未中
(缩写歧义要靠检索侧解,见下一步)——用户至少看到候选而非被拒。

*已知泄漏:q100 "UCLA CS 188 reinforcement learning" 持续返回 NEU 自己的
RL 课(记录为合理产品行为,非缺陷)。q104 "time travel" 在 prompt 加
现实性约束(虚构/投机主题例示)后稳定拒绝。

## 回滚

`HYDE_RESCUE=false` 即回到 ADR-0018 纯门控行为;`REJECTION_MODE=threshold`
再退一级回 ADR-0016。三层独立开关。

## 下一步(调研 agent 排序的 top 杠杆,本 ADR 不含)

1. 门控加特征:IDF 加权词面覆盖率 + reranker 分数分布(std/top-gap)
   ([TMLR'24 abstention](https://arxiv.org/pdf/2402.12997)) — 数小时,零运行时成本
2. **离线 Gemini 批处理:doc2query 扩展 + 中文双语字段**,用自有 int8
   reranker 过滤幻觉([Doc2Query--](https://arxiv.org/abs/2301.03266)) —
   一次性成本,同时打 medium 0.61 天花板和中文词法静默,预期最大收益
3. 语料缩写词表 + 多义 union 检索([GLADIS](https://arxiv.org/abs/2302.01860)) —
   确定性解 q093 类,query 时零 LLM

## 补记(2026-12-26):带着时间、地点的找课问句

**现象**:「network security, no fridays pls」「想补下贝叶斯统计 周五不行」这类问句,
门控拿不准,送来二审,二审又把它当成校园杂事退掉。学生看到的是「没有匹配的课」。

**量法**:离线照生产的参数跑(calibrated 门控、pool 10、convex 0.7);本机的 ONNX
分数拿 `eval/rejection_calibration.json` 里当初在 NAS 上记下的 130 条对过,P 差的
中位数 0.003,判决翻了 4 条。二审真调 `gemini-3.5-flash-lite`。问句由别家模型照
学生口气出,看过分数的 280 句用来调;验收另用 180 句没看过的,别家模型和没参与改动的
会话各出一半(见下表和变更记录第 74 节)。

**原因**:280 句每句都问二审一遍。它的意图判断本身很准(不是找课的 90 句只放进 2 句),但原来的 prompt
没说时间、地点、上课方式只是附带条件。带这类条件的 120 句里它退掉 55 句,不带的
70 句里退掉 7 句。

**改动**(都在这条路上,门控的线 0.4 没动):

1. prompt 加一段「Judge only what they want to learn …」,并要求描述里别带这些条件(偶尔还会带)。
2. `rescue_min_probability` 0.08 → 0.05:时间、地点的字眼会压低真问句的 P,
   190 句找课的里有 11 句落在这一段,救回 10 句;多问的代价是不是找课的 90 句里多问 9 次,
   全被退掉。
3. 判决写成 `**REJECT**` 也认。以前只认开头就是 REJECT 的,带星号的会被当成课程描述,
   第二轮检索又关着门控,等于没人判断过就给出五门课(1,899 次里碰到 2 次)。

试过没用的:把门控的线放宽到 0.3(搜到的少,放错的从 3 句变 7 句);去掉时间地点的
字眼再搜一次(要养一份中英文字眼表,也不如改 prompt)。

**验收**(180 句,过线的标准事先写好,改完只开一次;新旧两份真代码、真 prompt 比):

| | 原来 | 改后 |
|---|---|---|
| 找课 120 句,搜得到 | 96 (80%) | **117 (98%)** |
| 其中带时间、地点的 60 句 | 42 | 58 |
| 前五门有对路的 | 95 | 116 |
| 不是找课 60 句,却给了课 | 4 | 4 |
| test_set v0.4 前五命中 / 对抗漏过 | 104/104 / 2/12 | 104/104 / 2/12 |

给错的 4 句都是门控直接放行的(P ≥ 0.4),不经过这一步。胡乱敲的 40 句各问两遍二审,全退掉;
同一句再问一遍,156 句里 2 句变卦(旧 prompt 5 句)。单次调用平均约 0.5 秒,没变。

**剩下的**:专门照新 prompt 的漏洞出的 80 句里,绕着弯说的找课 20 句仍有 9 句搜不到;
提到学科、其实在问别的 60 句,给了课的 8 句(原来 7 句),6 句是门控直接放行的。
