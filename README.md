# bio-chem-reading

生物 / 化学竞赛文献精读自动化。

每天自动从 Europe PMC 抓取开放获取综述，用免费模型（智谱 GLM-4.7-Flash）逐段翻译，
并标出「学科术语 / 高中核心词 / 学术句式」三层内容，生成手机可读的精读页 + Anki 卡片 + 语音朗读。

零花费：公开仓库的 GitHub Actions 不计分钟数，模型输入输出全免费，语音合成免费。

---

## 快速开始（本机）

```bash
# 1. 装依赖
pip install -r requirements.txt

# 2. 把 API Key 写进 .env（注意不要存成 .env.txt）
#    ZHIPU_API_KEY=你的密钥

# 3. 先空跑，只验证取数链路（不调模型）
python scripts/pipeline.py --dry-run --only 0

# 4. 正式跑一篇
python scripts/pipeline.py --only 0 --max-papers 1
```

产物：
- `docs/archive/{月份}/{subject}-YYYY-MM-DD.html` —— 手机可读的精读页（按月归档）
- `docs/archive/{月份}/...-audio.mp3` —— 中文译文语音朗读（通勤/睡前听）
- `docs/index.html` —— 全部历史文章列表（每天追加）
- `docs/coverage.md` —— 考纲覆盖地图（36 个模块各读了多少）
- `docs/terms-master.md` —— 累积术语册（按出现频次排序，每月 1 号自动快照）
- `docs/weekly-*.html` —— 每周复盘页（周日自动生成：本周文章 + 术语复习表）
- `docs/anki-extra.tsv` —— 精读生词累积卡（直接导入 Anki，见下）
- `terms/{月份}/terms-*.csv` —— 单日卡片明细
- `state/seen-*.json` —— 已读记录（防重复；workflow 会 commit 回仓库，云端也能去重）

## Anki 生词累积（每天自动长卡）

每篇精读的术语和高中核心词会自动追加进 `docs/anki-extra.tsv`（按「词 + 语境义」去重，
同一个词在不同语境的不同义项会各自成卡）：

- 术语卡：正面 = 术语；背面 = 中文译名 + 一句话解释
- 词汇卡：正面 = 单词 + 原文例句；背面 = 语境义 + 词性

导入 Anki：文件 → 导入 → 选 `anki-extra.tsv`，分隔符选 Tab，三列映射为
Front / Back / Tags。Anki 自动跳过已有的卡，每月导一次即可。

## 断点续跑

逐段翻译结果缓存在 `state/segcache/`。中途挂了（限流/超时/手动取消）直接重跑同一条命令，
已翻译的段落秒过，只补剩下的段。`--fresh` 可强制全部重翻。

## 质量自动校验

- **术语一致性**：模型输出与 `glossary.yml` 冲突时，代码直接改成既定译名（不重试，零成本纠偏）
- **漏译检测**：译文密度（中文字符/英文单词）异常低的段自动重试一次，仍异常就在文档里标 ⚠️ 提示对照原文

## 插图与选图

从全文 XML 提取原图（fig/graphic），下载后用免费的视觉模型（GLM-4.6V-Flash）打分挑选
「机制示意图」（数据图表 4-7 分、照片 0-3 分、机制图 8-10 分）。下载失败或未配 Key 自动
降级为无图，不影响正文。

## 失败通知（可选）

Action 挂了会推手机，不用翻日志。仓库 Settings → Secrets → Actions 配**任意一个**：

| Secret | 格式 | 通知方式 |
|---|---|---|
| `BARK_URL` | `https://api.day.app/你的key`（iOS 装 Bark 后复制） | iPhone 推送 |
| `SERVERCHAN_KEY` | Server酱的 SendKey（sct.ftqq.com 免费申请） | 微信推送 |

都不配则静默跳过。

## 上云（每天自动跑）

1. 建一个 **Public** 仓库（公开仓库 Actions 不计费）
2. 推上去
3. Settings → Secrets and variables → Actions → 新建 `ZHIPU_API_KEY`（可选：`BARK_URL` / `SERVERCHAN_KEY`）
4. Settings → Pages → main + `/docs`
5. Actions 页面点一次 Run workflow 验证

每天 UTC 1:30（北京 9:30 前后）自动跑：生物一篇 + 化学一篇。

## 常用参数

| 参数 | 作用 |
|---|---|
| `--dry-run` | 只跑检索+解析，不调模型（验证链路/调检索式时用） |
| `--only N` | 只跑第 N 个主题（从 0 开始） |
| `--topic 糖酵解` | 按主题名模糊匹配，单主题调试 |
| `--max-papers N` | 每个主题最多 N 篇 |
| `--subject bio` | 只跑生物 / 化学 |
| `--all` | 不做每日轮转，该学科所有主题都跑一遍 |
| `--fresh` | 清空翻译缓存全部重翻 |
| `--weekly` | 强制生成本周复盘页（平时周日自动） |
| `--no-tts` | 不生成语音朗读 |
| `--topics 路径` | 指定其他主题文件 |

## 改什么能让它更贴合你

- `topics.yml` —— 每天读什么（36 个考纲模块的检索式）
- `glossary.yml` —— 你的术语译名，模型强制采用 + 代码强制纠偏
- 环境变量 `TTS_VOICE` —— 换朗读音色（默认 `zh-CN-XiaoxiaoNeural`，另如 `zh-CN-YunjianNeural` 男声）
- 环境变量 `ZHIPU_VLM_MODEL` / `LLM_MODEL` —— 换模型

## 关于 `_skill/` 目录

这是本系统的 **agent 技能源文件**（SKILL.md + references/ + scripts/ + assets/），与仓库同源演进：

- 在 ima.copilot 里已注册为技能 `biochem-daily-reading`，对话里说"文献精读"即可触发
- 想迁移到其他 agent 平台：把 `_skill/` 目录按该平台的技能格式注册即可
- 运行流水线**不需要**这个目录（运行只依赖 `scripts/pipeline.py` + 根目录的 `topics.yml` / `glossary.yml` / `gaokao3500.txt`）；它是知识库和备份

## 注意

- `.env` 不要提交到仓库，`.gitignore` 已经排除
- 只用开放获取（OA）全文，不碰盗版源
- GitHub 的 cron 到点可能延迟几分钟到几十分钟，属正常
- 预印本未经同行评议；模型译文是人可校对的初稿

## Windows 一键推送

仓库根目录自带 `push.bat`：双击即可 commit + push（首次会询问用户名邮箱）。
```
push.bat update plant topics
```
