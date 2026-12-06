# 交付说明：讲义选译文随堂练习

日期：2026-12-06　工作目录：`/workspace`

## 1. 需求与交付结论

在现有“双语讲义对照排版”Flask + SQLite 应用上，新增了完整的**选译文随堂练习**功能：

1. 讲义页新增“随堂练习”卡片，老师可勾选原文句子，前端与服务端双重限制**最多 8 句**。
2. 每道题从本讲义译文句中取 **1 条正确译文 + 2 条干扰译文**，生成时随机打乱 A/B/C 顺序。
3. **相同文字的译文合并为同一个选项**；每种译文文字在**整套练习中最多出现一次**
   （跨题、跨角色均不可重复）。
4. 某译文文字只要存在**任意一条同文译句与题干有对照关系**，该选项对该题即判定为正确
   （重复译文句不影响正确性）。
5. 求解器在老师勾选的句子中求**题数最多的一套**（精确最优，非贪心），并在教师管理页
   **列出没用上的原文及原因**（无对照 / 干扰译文不足 / 选项冲突）。
6. 一道题也出不了时**不保存练习**，讲义页只返回具体原因。
7. 练习保存到 SQLite，生成随机分享令牌链接；老师在管理页复制链接、查看答案与交卷记录；
   学生打开链接作答，交卷后立即看到**得分与逐题解析**。
8. 练习以 **JSON 快照**（题干、选项顺序、答案键）持久化；讲义之后增删句子或对照，
   已发练习仍显示原题，并**按出题时的答案判分**（判分路径不回查讲义表）。
9. Docker Compose 配置沿用（端口 8000、`handout-data` 卷、`BILINGUAL_DB=/data/handout.db`），
   Dockerfile 增补 `COPY quiz.py seed_demo.py`，镜像可直接构建运行。

**验证结论**：`pytest` 全量 **115 项通过**（原有 43 项 + 新增 72 项）；
对运行中的 gunicorn（与 Docker CMD 相同的启动命令、相同的 8000 端口）做了
**49 项端到端 HTTP 检查，全部通过**，其中包含专门构造的“同文译文选项冲突”场景与
“改讲义后旧练习仍按原答案判分”场景。

## 2. 实现内容

### 2.1 新增/修改文件

| 文件 | 说明 |
| --- | --- |
| `quiz.py`（新增，409 行） | 纯标准库的出题引擎：`Stem`/`GeneratedQuestion`/`GenerationResult` 数据结构；容量最大流可行性判定；子集枚举求最大题数；诊断原因；快照判分函数。 |
| `app.py`（修改） | `SCHEMA` 新增 `quiz`、`quiz_submission` 两张表（`CREATE TABLE IF NOT EXISTS`，旧库启动自动升级）；导入 `quiz`；`_render_state` 附带本讲义已保存练习摘要；新增 `register_quiz_routes()` 与快照构建辅助函数（约 330 行）。 |
| `templates/handout.html`（修改） | 新增全宽“随堂练习”卡片：10 句以上原文复选框（带每句对照状态）、已选计数、8 句上限 JS 拦截、清空按钮、规则说明、已保存练习列表（学生链接/管理链接/题数/交卷数）；帮助区补充练习规则。 |
| `templates/quiz_take.html`（新增） | 学生作答页：姓名选填、题干（含生成时原文序号）、A/B/C 单选、必答校验、漏答时保留已选并以 400 重渲染。 |
| `templates/quiz_result.html`（新增） | 交卷成绩单：分数/正确率/评语、逐题选项（正确项绿、错选红）、再做一次。 |
| `templates/quiz_manage.html`（新增） | 教师管理页：分享链接 + 一键复制（含 `execCommand` 兜底）、未用原文及原因、交卷记录表与解析链接、锁定的原题与答案键、快照不变性说明。 |
| `seed_demo.py`（新增，178 行） | 可重复执行的演示种子（`--force` 重置），内置选项冲突夹具。 |
| `Dockerfile`（修改 1 行 COPY） | 把 `quiz.py`、`seed_demo.py` 拷入镜像（否则容器内 `import app` 会因缺少 `quiz` 失败）。 |
| `README.md`（重写扩充） | 练习规则、分享/判分/快照说明、Docker 与本地启动、种子用法、测试与文件清单。 |
| `tests/test_quiz.py`（新增，404 行，72 个用例） | 引擎最优性暴力对拍、冲突夹具、零题、容量上限、8 句性能、快照判分，以及 7 个 HTTP/持久化/不变性集成测试。 |
| `docs/e2e_实测记录.txt`、`docs/pytest_输出.txt`（新增） | 本次实测的原始记录。 |

`docker-compose.yml`、`layout.py`、原有两个测试文件、`requirements.txt` 未改；
`requirements.txt` 只有 Flask 与 gunicorn，新功能仅用 Python 标准库（`json/random/secrets/sqlite3`
经 app 使用），无需新增依赖。

### 2.2 数据模型（新增两表）

```sql
CREATE TABLE quiz (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id INTEGER NOT NULL REFERENCES document(id) ON DELETE CASCADE,
  token TEXT NOT NULL UNIQUE,          -- secrets.token_urlsafe(16) 分享令牌
  title TEXT NOT NULL DEFAULT '',
  payload TEXT NOT NULL DEFAULT '{}',  -- 不可变题目快照（题干/选项顺序/正确标记）
  report TEXT NOT NULL DEFAULT '{}',   -- 生成报告：勾选、已用、未用+原因、译文种数
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE quiz_submission (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  quiz_id INTEGER NOT NULL REFERENCES quiz(id) ON DELETE CASCADE,
  student_name TEXT NOT NULL DEFAULT '',
  answers TEXT NOT NULL DEFAULT '{}',  -- {question_uid: option_uid}
  score INTEGER NOT NULL DEFAULT 0,
  total INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
```

快照 `payload.questions[]` 每项含 `uid`、`source_id`（仅溯源）、`source_position`、
`stem`（题干文字）、`options[{uid,text,correct}]`（**已是打乱后的展示顺序**）、
`correct_option_uid`。学生提交的是选项 `uid`，服务端只在快照上核对 `correct` 标志。

### 2.3 最大题数算法（`quiz.py`）

对一个候选句子子集，把“每题 1 正确 + 2 干扰、每个译文文字全套装只用一次”建成流网络：

- 源点 → 每句的正确槽（容量 1），正确槽 → 该句所有**对照译文文字**节点（每边容量 1）；
- 源点 → 每句的干扰槽（容量 2），干扰槽 → 所有**非其正确文字**的译文节点（每边容量 1）；
- 每个译文文字节点 → 汇点（容量 **1**，跨题全局唯一）。

最大流等于 `3k` 当且仅当该 `k` 句子集可行；流上的边流量直接还原每句选中的正确文字与
两条干扰文字。生成器按 `k = min(勾选数,8) … 1` 降序、`itertools.combinations`
字典序枚举子集，**第一个可行子集即题数最多且确定性优先保留讲义靠前句子的方案**。
勾选上限 8 ⇒ 最多 256 个子集、单次流需求 ≤ 24，运行毫秒级；
`test_eight_stems_large_pool_is_fast_and_valid` 用 8 句 × 80 种译文验证了规模。

每句的可行性诊断：无 `correct_texts` → `no_pair`；非正确文字不足 2 条 →
`too_few_distractors`；单句可独立成题但未进入最优集 → `conflict`（选项争抢）。
若全部勾选句都不可独立成题，则汇总原因返回“一道题也出不了……”，路由以 400 渲染
讲义页错误条，且不插入 `quiz` 行。

### 2.4 路由与页面流程

- `POST /doc/<id>/quiz/generate`（表单 `source_ids` 可重复）：解析去重 → 空/超 8 校验 →
  从当前库构建 `Stem`（正确文字按译文位置顺序去重，重复同文自然合并）→
  `generate_quiz()` → 成功则写 `quiz`（payload+report）并 302 到
  `/quiz/<token>/manage?created=1`；失败走既有 `_fail()` 在讲义页显示原因。
- `GET /quiz/<token>`：学生作答页（只含题干与选项，不含答案标记）。
- `POST /quiz/<token>/submit`：逐题校验选项 uid 归属；漏答返回 400 并重渲染、保留已选；
  否则按快照判分、写 `quiz_submission`，PRG 302 到成绩单。
- `GET /quiz/<token>/submission/<sid>`：成绩单 + 逐题解析（校验答卷属于该令牌练习）。
- `GET /quiz/<token>/manage`：教师页（分享 URL 取 `Host` 头拼接，局域网用 IP 打开即得
  可分享的 IP 链接；交卷表；未用原文；答案键）。
- 讲义页 `_render_state` 增加 `quizzes` 摘要（题数、交卷数、时间、令牌），
  卡片底部列出全部已保存练习。

## 3. 实测结果

### 3.1 自动化测试

- 命令：`PYTHONPATH=/tmp/pydeps python3 -m pytest tests -q`
  （沙箱内无系统 Flask/pytest，将 `Flask==3.1.3`、`gunicorn==23.0.0`、pytest
  装到 `/tmp/pydeps` 后以 `PYTHONPATH` 运行；版本与 `requirements.txt` 一致。）
- 结果：**115 passed**：`test_layout.py` 36、`test_app.py` 7（原有全部保持通过）、
  `test_quiz.py` 72（新增）。原始输出见 `docs/pytest_输出.txt`。
- 其中 `test_solver_is_optimal_against_brute_force[0..59]` 对 60 组随机小实例
  （≤4 句、≤6 种译文）用独立暴力 DFS 枚举所有“跳过/选题三元组”方案，
  断言求解器题数等于暴力最大值，并校验所得方案满足全部约束。
- 集成测试覆盖了题目要求的两条核心实测：
  - `test_conflict_fixture_picks_five_and_reports_unused`（引擎层选项冲突）；
  - `test_published_quiz_keeps_original_questions_and_grades_by_snapshot_after_handout_edits`
    （HTTP 层：发布后删除正确译文句〔级联删对照〕、删除另一题对照、再新增句子与对照，
    旧练习页面仍含全部原题/原选项，按快照答案交卷仍 `2/2` 满分；并断言被删译文已不在
    讲义页，证明确实与当前数据脱钩）。

> 开发中曾发现并修复一个真实缺陷：流网络中“译文文字→汇点（容量 1）”的边最初在
> 每个句子的循环内重复添加，导致同一文字的全局容量变成 `k`，冲突夹具错误地产出 7 题且
> A 文被两题共用。修复为每文字只加一条汇边后，结果恢复为正确的 5 题；该约束随后被
> 全局唯一性断言与暴力对拍锁定。

### 3.2 网页端到端实测（真实 HTTP + gunicorn）

沙箱内没有 Docker CLI/守护进程且当前用户非 root、无 user namespace，无法执行
`docker compose`；因此用 **Dockerfile 的同一启动命令**
`python3 -m gunicorn --bind 0.0.0.0:8000 --workers 2 app:app`
（`BILINGUAL_DB=/workspace/instance/handout.db`，依赖版本同 requirements）在 8000 端口
起服务，用仅依赖标准库的驱动 `/tmp/demo_e2e.py` 走完整网页流程。
演示数据由 `seed_demo.py --force` 写入（10 原文 / 26 译文句 / 24 种文字 / 9 对照；
A、B 各有两条同文译句，分别配对第 1、2 句与第 3、4 句；第 8 句无对照）。

完整 49 项检查记录见 `docs/e2e_实测记录.txt`（最终代码复跑，**49 PASS / 0 FAIL**，
当次令牌 `Rjt9RIcgCMW-cbrCstB6Zw`）。关键实测链：

**选项冲突（出题阶段）**

- 老师勾选原文第 1–8 句 → `POST /doc/1/quiz/generate` 返回 302 到管理页。
- 求解结果 **5 题**，实际采用题干位置 **1、3、5、6、7**；快照 15 个选项文字全局唯一、
  每题恰 1 个正确项。
- 管理页明确列出未用上的 3 句：
  - 原文第 2 句：原因“与其他题目争抢同一译文选项……”（与第 1 句共享同文 A，
    按字典序保留更靠前的第 1 句）；
  - 原文第 4 句：同上（与第 3 句共享同文 B）；
  - 原文第 8 句：“该原文在讲义中没有任何对照译文，无法确定正确选项。”
- 报告 JSON 中 `unused` 代码为 `conflict/conflict/no_pair`，与设计一致。
- 反向边界：只勾第 8 句 → HTTP 400，页面含“一道题也出不了……没有对照译文”，
  且 `quiz` 表仍只有 1 行（零题不落库）；勾 9 句 → 400“最多勾选 8 句”；
  空提交 → 400 提示；未知令牌 → 404。

**答题与得分**

- 学生页 200，含 5 个题干、15 个 radio，HTML 中无“正确答案”泄漏。
- 用快照答案全对交卷（学生“演示学生-全对”）→ 302 成绩单：`score-big` 显示 **5**、
  “满分！全部答对。”、5 条“回答正确”。
- 另一学生把第 1 题故意选错、其余全对 → 成绩单 **4/5**，出现“回答错误”和
  “你的选择”红标解析；漏答提交 → 400 且不产生交卷记录。
- 管理页交卷表显示“交卷记录（3 份）”及学生姓名。

**改讲义后的判分（快照不变性）**

- 发布后通过网页接口：删除第 1 题正确译文文字 A 的第一条译文句（级联删除
  第 1 句↔A 的对照）；删除第 2 题（第 3 句↔B）的对照；新增“讲义新增的原文句/译文句”
  并建立对照。
- 再次 GET 旧学生链接：仍 200，**5 个原题干与全部 15 个原选项文字都在**，
  新增句子未串入旧练习。
- 用**原快照答案**再次交卷（“改讲义后再交卷”）→ 成绩单仍为 **5/5 满分**；
  数据库交卷记录为 `(quiz=1, 全对, 5,5)`、`(错一题, 4,5)`、`(改讲义后, 5,5)`。
- 讲义页 `/doc/1` 仍列出旧练习链接与“5 题”徽标；被删译文 A 已不出现在讲义页
  （证明旧练习判分确实只依赖快照）。
- 改动后用同样 8 句再次生成，得到另一令牌的新练习（仍 5 题，此时冲突结构随对照变化
  而改为采用第 2、4、5、6、7 句），新旧令牌不同、互不影响。

### 3.3 Docker Compose 复现方式（交付环境执行）

本沙箱无 Docker 运行时，以下命令在具备 Docker 的交付/评审环境可直接复现，
应用代码与依赖已按容器方式核对（Dockerfile 语法与 COPY 清单、Compose 端口/卷/环境变量
均保持原结构）：

```bash
cd /workspace
docker compose up --build            # 浏览器打开 http://localhost:8000
docker compose exec web python seed_demo.py --force   # 可选：写入冲突演示数据
# 网页：讲义页勾选“原文第 1–8 句” → 生成选译文练习
# 教师管理页复制学生链接 → 无痕窗口/另一浏览器作答交卷 → 查看得分
# 回到讲义页删除/修改若干句子或对照 → 打开旧学生链接再次交卷，分数仍按原答案
```

本地等价验证（已在本沙箱完成）：`pip install -r requirements.txt pytest` 后
`python seed_demo.py --force`，再用
`gunicorn --bind 0.0.0.0:8000 --workers 2 app:app` 启动，运行
`python /tmp/demo_e2e.py`（驱动脚本在沙箱 `/tmp`，其断言已固化进
`tests/test_quiz.py` 的 HTTP 用例，仓库内可直接 `pytest` 复现同等覆盖）。

## 4. 核对改动时的其他检查

- 全部 Python 文件 `py_compile` 通过；`app` 可导入，Flask 路由表新增 5 个 quiz 路由
  （generate/take/submit/result/manage）。
- 所有新模板均被测试客户端与真实 gunicorn 实际渲染过（200/400/404 路径都有）。
- 原有 43 个测试未修改且全部仍通过；原有排版/分页/对照行为无回归。
- `.dockerignore` 排除 `instance`、`tests`、`.git`，本地带演示数据的
  `instance/handout.db` 不会进入镜像；容器使用命名卷 `/data/handout.db`，
  新表由启动时 `CREATE TABLE IF NOT EXISTS` 自动建立。
- 未执行 git commit（用户未要求）；工作区保留了平台归档初始的索引状态
  （HEAD 中文件在索引里为 staged-delete、工作区为未跟踪新文件），所有改动均在工作树。

## 5. 余项与已知限制

1. **本沙箱未能真正运行 Docker**（无 `docker`/`dockerd`、无 `/var/run/docker.sock`、
   非 root 且 `unshare -U` 被拒）。已用与 Docker CMD 完全相同的 gunicorn 命令、
   相同依赖版本完成 HTTP 实测；`docker compose up --build` 的端到端容器验证需在
   有 Docker 的环境按 3.3 执行。
2. **无登录/权限体系**（与原应用一致）：持有分享链接者即可作答，同一学生可多次提交；
   教师管理页可见全部交卷。课堂场景够用；若要防重复/记名强制，可后续加简单口令或
   浏览器指纹/提交约束。
3. **无浏览器自动化截图**（环境无 Chromium/Firefox/Playwright）；网页演示证据为
   HTTP 状态、渲染 HTML 关键内容断言与 49 项 E2E 检查，视觉样式未经截图核对
   （CSS 沿用原讲义页配色并为三个新页面写了自包含样式）。
4. 分享链接的主机名取自请求 `Host`：老师用 `localhost:8000` 打开则链接为 localhost；
   若要发给局域网学生，需用主机 IP（如 `http://192.168.x.x:8000`）打开管理页再复制；
   后续可加 `PUBLIC_BASE_URL` 环境变量固定外链前缀。
5. 求解器对“老师勾选的句子”作为候选集；未勾选的原文不参与本次出题（符合勾选语义）。
   题数最优在“每句最多出一题、每个选项文字整套一次”的模型下为精确最优；
   同题数方案按讲义顺序字典序确定性取舍，选项展示顺序则每次随机。
6. SQLite 默认日志模式 + 2 个 gunicorn worker 足以支撑单课堂规模；未做 WAL/压测调优。
7. `docs/` 下实测记录与本报告为交付说明材料，不参与镜像构建（Dockerfile 仅 COPY
   指定 py 文件与 templates）。
