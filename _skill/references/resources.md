# 文献来源矩阵与授权核实结果

> 全部经 2026-11 实测。三个原则：研究前沿型走综述，概念理解型走教学期刊，记忆计算型走开放教材。
> **任何一个库都不够用**——多源组合才能覆盖完整考纲。

## 一、源清单与实测状态

| 源 | 提供方 | 覆盖什么 | 授权 | 实测 |
|---|---|---|---|---|
| **Europe PMC** | EMBL-EBI（欧洲分子生物学实验室，政府间机构） | 研究综述 + **教学期刊**（JOURNAL 过滤）+ 三大预印本 | 开放接口 | ✅ 检索与全文 XML（220KB）均通 |
| PubMed E-utilities | NLM（美国国立医学图书馆） | 生物医学索引 | 开放 | ✅ |
| **NCBI Bookshelf** | NLM | **开放教材章节**（搜 glycolysis 命中 883） | 开放 | ✅ esearch 可用 |
| **OpenStax** | Rice University | Biology 2e / Chemistry 2e 全本免费 PDF | CC BY | ✅ 站点可达 |
| **LibreTexts** | 加州系统 | 化学/生物教科书库 | CC BY-NC-SA | ✅ 站点可达 |
| bioRxiv / medRxiv | Cold Spring Harbor Lab | 最新预印本 | 开放 | ✅ 5 天 1074 篇 |
| DOAJ | DOAJ 基金会 | 纯 OA 期刊文章 | 开放 | ✅ API 可用 |
| arXiv | Cornell | q-bio / 物理化学预印本 | 开放 | ✅ API 可用（用 https） |
| Semantic Scholar | AI2 | 语义检索 | ⚠️ 匿名限流（429） | ⚠️ 备用 |
| OpenAlex | OpenAlex | 引文网络 | ⚠️ **匿名检索已暂停**，需免费注册 key | ⚠️ 非必须 |
| chemRxiv | ACS/Cambridge | 化学预印本 | 开放 | ❌ API 403（网页可看） |
| Crossref | Crossref.org | DOI/期刊元数据 | 开放 | ⚠️ 偶发超时 |

## 二、教学期刊（覆盖"概念理解型"考点的关键）

在 Europe PMC 里用 `JOURNAL:"..."` 过滤，**实测命中数（OA 部分）**：

| 期刊缩写 | 命中 | 适合覆盖 |
|---|---|---|
| `J Chem Educ` | 673 | 元素化学、晶体、实验、化学键（概念讲解） |
| `Biochem Mol Biol Educ` | 1890 | 生化/分子概念教学 |
| `CBE Life Sci Educ` | 1555 | 生物教育研究 |
| `Adv Physiol Educ` | 2182 | 生理学教学（神经、内分泌） |
| `J Biol Educ` | 3 | 极少，忽略 |

构造教学检索式：`(概念词) AND OPEN_ACCESS:Y AND (JOURNAL:"J Chem Educ" OR JOURNAL:"Biochem Mol Biol Educ" OR ...)`

**边界**：教学期刊池子小（单主题命中 0~80 条），只适合点状补充，不能当主力。

## 三、生物 13 模块覆盖分级

| 模块 | 源 | 丰度 | 备注 |
|---|---|---|---|
| 生物化学 | review | ★★★ | 命中 2000+ |
| 分子生物学 | review | ★★★ | 命中 27000+ |
| 细胞生物学 | review | ★★★ | |
| 微生物学 | review + 教材 | ★★ | 形态偏教材 |
| 植物学（分类/解剖） | **teaching + 教材** | ★ | 分类学 TITLE_ABS 仅 9 条 |
| 植物生理学 | review | ★★★ | 激素 1143 |
| 动物学 | **teaching + 教材** | ★ | 形态解剖几乎无综述 |
| 动物生理学 | review | ★★★ | 免疫 12880 |
| 生态学 | review | ★★ | |
| 动物行为学 | review + 教材 | ★ | ethology 69 |
| 遗传学 | review | ★★ | 群体遗传 895；三点测交偏教材 |
| 演化生物学 | review | ★★★ | 686 |
| 生物信息学 | review + 工具文档 | ★★ | |

## 四、化学 16 模块覆盖分级

| 模块 | 源 | 丰度 | 备注 |
|---|---|---|---|
| 物理化学（热力学/电化学/动力学） | review | ★★★ | |
| 原子结构与周期律 | teaching | ★★ | |
| 化学键与分子结构 | teaching + 教材 | ★★ | VSEPR 适合教学论文 |
| 晶体结构 | **教材为主** | ★ | 几乎无综述 |
| 配位化学 | review | ★★ | |
| 元素化学 | teaching + 教材 | ★★ | |
| 分析化学 | teaching | ★★ | |
| 有机化学（机理/立体/合成/波谱） | review | ★★★ | |
| 反应机理·催化 | review | ★★★ | |
| 高分子 | review | ★★ | |
| 生物有机 | review | ★★ | |
| 超分子 | review | ★★ | |
| 药物化学 | review | ★★ | |
| 材料化学 | review | ★★★ | |
| 环境化学 | review | ★★ | |
| 实验化学 | **教材为主** | ★ | 纯操作知识 |

## 五、授权核实（合规证据）

| 事项 | 证据 |
|---|---|
| 论文全文与图可转载 | 原文 XML 里有 `<license>`：CC BY，"use, distribution or reproduction in other forums is permitted, provided the original…" |
| 词表可用 | GitHub API 确认 pluto0x0/word3500 为 **MIT License** |
| OpenStax/LibreTexts | CC BY 系许可，允许再分发（需署名） |
| 教学期刊文章 | Europe PMC 收录部分均为 OA |
| 竞赛真题 | **著作权归命题机构，不整题转载**；用原创题 + 标注考查点替代，文档里说明取舍 |

## 六、检索式模板（实测有效）

```text
研究综述：  (概念词) AND OPEN_ACCESS:Y AND PUB_TYPE:"review"
教学期刊：  (概念词) AND OPEN_ACCESS:Y AND (JOURNAL:"J Chem Educ" OR JOURNAL:"Biochem Mol Biol Educ" ...)
精确限定：  TITLE_ABS:"enzyme kinetics" AND TITLE_ABS:"allosteric"（命中少但相关）
双源混合：  (概念词) AND OPEN_ACCESS:Y AND (PUB_TYPE:"review" OR JOURNAL:"J Chem Educ" OR ...)
兜底：      精确检索命中不足时，自动去掉 TITLE_ABS: 退回宽松检索（代码已实现）
```

## 七、预印本使用规范

bioRxiv / medRxiv / chemRxiv 的内容**未经同行评议**，结论可能被推翻。精读文档引用时必须：
1. 在出处行标注"预印本（未经同行评议）"
2. 教学场景下优先选已发表综述；预印本只用于"追踪最新进展"场景
