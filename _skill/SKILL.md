---
name: biochem-daily-reading
description: 生物/化学竞赛文献精读自动化系统：每天自动抓取开放获取综述，生成「英文原文+配图+生词夹注+中文译文+竞赛练习题」的精读文档，并搭建 GitHub Actions 每日定时运行。当用户提到"文献精读""每天自动读文献""生成精读包""生物化学竞赛学习资料""论文翻译标注""搭建每日文献系统"，或给出生物/化学竞赛考纲要求定制学习内容时触发。不适用于：纯翻译请求、通用论文写作、与竞赛学习无关的文献管理。
---

# 生物化学竞赛文献精读系统

为高中生（生物竞赛 CBO / 化学竞赛 CChO 方向）构建的自动化学习系统。核心价值：**把研究综述、教学论文转成"教材与真题之间的桥梁"**，每天一篇生物 + 一篇化学，零成本运行。

## 一、用户核心要求（不可协商项）

以下是用户在多轮对话中逐步确立的要求，**任何实现都必须满足**，冲突时以此为准：

1. **标注口径**：高中及以上、值得记的词都标（含 by-product、pigments、drought 这类高中词汇）；**只有初中及以下、一眼就懂的词不标**（如 light、sugar、energy）。用户曾明确纠正过"把高中词当基础词删掉"的错误。
2. **一词多义**：夹注只给**该语境的那个义项**，不罗列全义项；另附"一词多义对照表"（本文义 / 其他常见义 / 判断依据）。
3. **同词去重**：同一词全篇只在**首次出现**时标注。
4. **文档结构**（顺序固定）：英文原文（带原图、生词夹注）→ 强制分页 → 中文译文 → 练习题目 → **参考答案与解析（另起一页，与题目分离）** → 一词多义表 → 术语速查。
5. **配图必须准确**：用论文原图（CC BY 授权），不用 AI 生成示意图；图注节选必须标"（节选）"。
6. **练习题**：5 道原创题，按竞赛命题风格，每题标"考查点 + 难度（★）+ 答案 + 解析"。不直接转载真题（版权 + 网络版讹误），但要在文档里说明这一取舍。
7. **频率**：每天两篇，**生物一篇 + 化学一篇**，按日期轮值主题（不是每周）。原始文档若写"每周"必须改。
8. **交付格式**：docx **和** md 双格式；**每次交付必须同时给 zip 打包**；不包含示例/测试产物。
9. **零成本**：模型用智谱 GLM Flash 免费档（国内直连），运行用 GitHub Actions 公开仓库（不计分钟数），文献只走开放获取。
10. **来源多元**：不能只靠一个库——研究综述、教学期刊、开放教材三类资源各有分工（见 references/resources.md）。

## 二、三种任务模式

### 模式 A：搭建整套系统（从零到 GitHub）

1. **环境确认**：Python 3.12 + `pip install requests pyyaml`；确认用户已有 GitHub 账号
2. **部署代码**：把本 skill 的 `scripts/pipeline.py` + `assets/topics.yml`（36 个考纲模块）+ `assets/glossary.yml` 组成仓库，仓库根放 `push.bat`（**必须 CRLF**，见 references/pitfalls.md 坑 12）
3. **配置 API**：引导用户按 references/api-guide.md 走——注册智谱 → 拿 Key → 用 curl 实测（Key 错误码 1000=无效 / 1001=没带头）→ 写入 `.env`
4. **本地验证**：`python scripts/pipeline.py --dry-run --subject bio`，确认"全文：✅ N 段"
5. **上云**：`git init` → 推 GitHub（**public 仓库，分钟数不计费**）→ 配 Secret `ZHIPU_API_KEY`（可选配 `BARK_URL` / `SERVERCHAN_KEY`，失败推手机）→ 开 Pages（`main` + `/docs`）→ Actions 手动触发一次
6. **交付 zip**：目录结构 = `00_快速开始.md / 01_API从零开始.md / 02_完整方案.docx+md / 03_词汇.docx / 04_Anki.csv / bio-chem-reading/ / _制作源码/`
7. **workflow 要点（坑 34/38）**：cron `30 1 * * *`；`git add docs/ terms/ state/`（seen 不 commit 云端去重失效）；`state/segcache/` 进 .gitignore；独立 notify job `needs: [build]` + `if: failure()`，两个 Secret 都不配时静默跳过

### 模式 B：生成一篇精读文档（repo 流水线版）

1. 确认学科（bio/chem）与主题；从 `assets/topics.yml` 选轮值主题（`--subject` 按日期取模轮转，`--topic 糖酵解` 按名模糊匹配单主题调试）
2. 检索：Europe PMC（`build_query()`，provider=review/teaching/both）→ **去重过滤**（state/seen-{subject}.json）→ **命中不足自动降级**（去掉 TITLE_ABS 宽松重试）
3. 取全文：fullTextXML（实测可取回 220KB）→ **v2.1 章节配额**（不硬截断：core 机制/结果/讨论吃 75% 预算、Intro 压缩 15%、Methods 压缩 10%，`classify_section` 按标题正则归类；坑 40）→ 无全文自动降级用摘要（`from_abstract=True`，页面标注"⚠️ 本篇基于摘要"）；顺带提取 `<fig>` 内 `<graphic>` 的插图元数据（坑 31）
4. 逐段调用模型（不整篇丢入）：SYSTEM_PROMPT 见 assets/system-prompt.txt，要求返回 JSON `{zh, terms[], words[], chunks[]}`；**断点续跑**：每段结果落盘 `state/segcache/{doi}/{序号}-{内容哈希}.json`，重跑跳过已完成段（`--fresh` 清空）
5. **质量校验（每段翻译后）**：`fix_terms` 术语纠偏（与 glossary 冲突直接改，坑 39）→ 漏译检测（译文密度 < 0.5 重试一次，仍低标 suspect 文档里 ⚠️，坑 37）
6. **插图**：多源下载（魔数校验，坑 30）→ 候选 ≥2 张时用 GLM-4.6V-Flash 按"机制示意图"打分选图（任何异常回退第一张，坑 32）→ 存 `archive/{月}/img/`
7. **学习闭环（每篇跑完）**：terms+words 追加 `docs/anki-extra.tsv`（TSV，(词,语境义) 去重，坑 33；词卡命中仓库自带 `gaokao3500.txt` 3903 词则加 `gaokao3500` tag，坑 41）→ `state/terms-master.json` 累积术语册（每月 1 号快照）→ `state/coverage.json` 考纲覆盖地图 → `state/series.json` 系列导读（同主题第 N 篇提示上一篇术语）→ `state/usage.json` token 用量按天记账（保留 90 天，监控免费额度，坑 42）
8. **输出**：单日产物进 `docs/archive/{YYYY-MM}/`（html + md + `-audio.mp3` 语音朗读，坑 36）；聚合页留 docs/ 根（index/coverage/terms-master/anki-extra/weekly）；`posts.json` 记录 file/md/audio 相对路径（**title 直接用 p.title，不能从 md_all 抽，坑 35**）；周日自动生成 `weekly-*.md/html` 复盘页 + **`weekly-*.docx` 可打印合订本**（python-docx，封面清单+每篇新页起+原文译文标注+插图 12cm 嵌入，图片路径相对 md 所在目录解析，坑 43；`--weekly` 强制）

另有 docx 精读文档版（练习题 + 夹注排版）：按 references/reading-doc-structure.md 的固定顺序用 scripts/build_reading.py 系列脚本生成，命名不用周数（同年同周会覆盖）。

### 模式 C：生成词汇资料

1. 词表来源：GitHub `pluto0x0/word3500`（MIT 许可，实测 3874→清洗 3797 条，全部含音标释义；解析器 `references/pitfalls.md` 坑 14）
2. 三部分：核心词表（两栏紧凑）→ 拓展词（学术动词/逻辑衔接/科研搭配/生科/化学/伪熟词六类）→ **多义词**（名动异读 20 条 + 语境优先义）
3. 同步导出 Anki CSV（utf-8-sig，含标签列）

## 三、硬性技术规范（实现时必须遵守）

以下全部来自实测踩坑，完整清单及原理见 references/pitfalls.md：

- **检索**：`synonym=false`（关同义词扩展，否则关键词被放大跑题）；**不要** `sort=CITED desc`（高被引跑题文会挤掉相关文），先按相关性取 30 条再本地按被引重排；教学期刊用 `JOURNAL:"J Chem Educ" OR "Biochem Mol Biol Educ" OR "CBE Life Sci Educ" OR "Adv Physiol Educ"` 过滤
- **网络**：Europe PMC 会直接重置连接（RemoteDisconnected），必须用 `requests.Session + Retry(total=4, backoff_factor=1.5)`；图片下载必须魔数校验（坑 30/8：HTML 错误页、静默截断都伪装成"下载成功"）
- **模型调用**：逐段调用、段间 `sleep(1.5)`、指数退避重试 4 次、`response_format: json_object`（VLM 不服从，正则兜底）、Key 从环境变量读（绝不写进代码）；译文输出后必过 fix_terms + 漏译检测两道校验
- **断点续跑**：逐段缓存 `state/segcache/{标识}/{序号}-{内容哈希}.json`；内容哈希而非纯序号，重跑分段略变也能命中
- **学习闭环三件套**：anki-extra.tsv（TSV 去重规则见坑 33）、terms-master（月快照）、coverage（模块记账）；这些是聚合页放 docs/ 根，单日产物放 docs/archive/{月}/
- **docx 渲染**：正文用 `rich()` 解析 `[[t:]][[w:]][[c:]]` 与 `**加粗**`（不解析会留字面星号——已踩过）；记号用 ◆●▸ 而非 emoji（emoji 在 PDF 渲染成方块）；表格列宽总和 ≤ 16cm（页宽 21 − 边距 5）；分页用 `page_break_before`（不用 add_page_break，会产生空白页）；代码块用 "Source Code" 样式（pandoc 识别不了，转 md 用 scripts/docx2md.py）
- **文件管理**：`/tmp` 会被清空，下载的图和数据必须存 workspace；测试产物（docs/terms/state）不进交付包；requirements 必须锁版本（`requests==2.32.4 PyYAML==6.0.3 edge-tts==7.3.1` 实测组合）

## 四、考纲覆盖（36 个模块已内置）

生物 20 + 化学 16 模块的完整检索清单在 `assets/topics.yml`。**关键认知**（用户考纲验证后确立）：

| 考点类型 | 例子 | 正确资源 |
|---|---|---|
| 研究前沿型 | 酶动力学、信号转导、演化 | review 综述 |
| 概念理解型 | 元素化学、晶胞、化学键 | **teaching 教学期刊** |
| 记忆计算型 | 命名法规、齿式、有效数字、实验操作 | 开放教材（OpenStax / Bookshelf / LibreTexts） |

标 ★ 的模块（植物分类、动物解剖、晶体结构、实验化学）**本来就没有综述**，必须告知用户配 OpenStax 教材——不要试图"用 AI 覆盖一切"。教学期刊在 Europe PMC 可检索（JCE 673 / BAMBED 1890 / CBE 1555 / APE 2182 篇 OA）。

## 五、交付清单

| 场景 | 必须交付 |
|---|---|
| 模式 A | `00_快速开始.md`、`01_API从零开始.md`、`02_完整方案.docx+md`、`03_词汇.docx`、`04_Anki.csv`、`bio-chem-reading/`（含 push.bat）、`_制作源码/` + **总 zip** |
| 模式 B | 精读 docx + md（不含示例进 zip）+ **总 zip** |
| 模式 C | 词汇 docx + Anki CSV + **总 zip** |

参考文件（按需读取）：
- `references/user-requirements.md` — 用户要求全集（判断任何取舍时先读）
- `references/pitfalls.md` — 20+ 条实测踩坑清单（写代码/生成文档前读）
- `references/reading-doc-structure.md` — 精读文档章节模板与夹注示例
- `references/resources.md` — 文献源矩阵与授权核实结果
- `references/api-guide.md` — 智谱 API 完整指南（含实测错误码 1000/1001）
- `scripts/pipeline.py` — 完整可运行的流水线 v2（检索/去重/降级/轮值 + 断点续跑/术语纠偏/漏译检测/Anki 累积/周报/覆盖地图/术语册/系列导读/TTS/VLM 选图/月归档，全部带降级路径）
- `scripts/docx2md.py` — docx→md 转换器（处理 Source Code 样式）
