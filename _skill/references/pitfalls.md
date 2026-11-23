# 实测踩坑清单（20+ 条，全部真实发生）

> 每条都标注了现象、原因、修法。**写代码或生成文档前通读一遍**，能省大量调试时间。

## 一、Europe PMC 检索

**坑 1：同义词扩展导致跑题。**
现象：搜"enzyme kinetics allosteric regulation"，排名第一的是高被引的 cGAS-STING 通路综述（1959 引），完全无关。
原因：Europe PMC 默认 `synonym=true`，关键词被同义词放大。
修法：显式传 `"synonym": "false"`。

**坑 2：按被引排序挤掉相关文章。**
现象：`sort=CITED desc` 让高被引但跑题的文排第一。
修法：不传 sort（按相关性），取前 30 条候选后**本地按被引重排取前 N**。

**坑 3：匿名检索被暂停的是 OpenAlex，不是 Europe PMC。**
网上教程普遍写"OpenAlex 无需 key"，实测返回 `Anonymous search is paused`。要用需免费注册。Europe PMC 不受影响。

**坑 4：连接被直接重置。**
现象：`RemoteDisconnected('Remote end closed connection without response')`，某天整轮失败。
修法：`requests.Session + Retry(total=4, backoff_factor=1.5, status_forcelist=(429,500,502,503,504))`。

**坑 5：TITLE_ABS 精确检索命中不足。**
TITLE_ABSS 精确限定命中 10~100 条但相关性高；宽松检索命中数千但跑题。
修法：两级策略——先精确检索，命中 < size 时自动去掉 `TITLE_ABS:` 退回宽松并合并去重。

**坑 6：多义词的检索词拆分。**
`TITLE_ABS:("Gibbs free energy")` 整体加引号是短语匹配，太严。多词 AND 需要写成 `TITLE_ABS:"Gibbs free energy" AND TITLE_ABS:thermodynamics`。

## 二、文献全文与图片

**坑 7：europepmc.org 的图片直链 403。**
`europepmc.org/articles/PMC…/bin/xx.jpg` 被拒。pmc.ncbi.nlm.nih.gov 在部分网络不可达。
修法：改用**期刊官网 CDN**。如 Frontiers 的规则：
`https://www.frontiersin.org/files/Articles/{article_id}/{journal}-{vol}-{id}-HTML/image_m/{...}-g00{n}.jpg`
article_id 可从期刊文章页 HTML 里解析。PLOS 可用 `journals.plos.org/.../figure/image?size=large&id={DOI}.g001`。

**坑 8：curl 下载图片会静默截断。**
现象：PIL 报 `image file is truncated (4 bytes not processed)`，但文件"下载完成"（bytes < Content-Length）。
修法：用 `requests.get(stream=True)`，比对 `len(content) == headers["Content-Length"]`，不符重试；下载完 `Image.open().load()` 验证。

**坑 9：全文 XML 只有 PMC OA 子集有。**
`fullTextXML` 返回 500/404 说明该文不在 OA 子集。**降级用摘要**（250 词，配完整标注也够精读），不要去找盗版源。

**坑 10：Frontiers 的图是多面板超长图。**
如 3661×9483（A/B/C 三面板纵向拼接）。放 Word 前判断比例，主选正常比例的机制图（如 1200×1336 的电子传递链总图），而非数据曲线长图。

## 三、模型调用

**坑 11：模型名会变。**
`glm-4.7-flash` 可能不是你控制台里的名字（glm-4-flash / 4.5-flash / 4.6-flash…）。
修法：`LLM_MODEL` 做成环境变量可配，文档明示"以控制台实际列出为准"。

**坑 12：免费额度限流未公布。**
现象：429。修法：指数退避（`2**attempt`）重试 4 次；逐段调用时 `sleep(1.5)`；失败只跳过该段并在文档标注"⚠️ 本段标注失败"。

**坑 13：模型返回非 JSON。**
即使 `response_format: json_object` 也会偶发。修法：json.loads 失败时重试（2 秒后）。

**坑 14：智谱错误码要用实测的。**
- Key 无效 → `HTTP 401` + `{"error":{"code":"1000","message":"身份验证失败。"}}`
- 没带头 → `{"error":{"code":"1001","message":"Header中未收到Authorization参数…"}}`
- `Authorization` 必须是 `Bearer <Key>`（Bearer 后有空格）
- 少写 Bearer 前缀 = 没带 Key（返回 1001）

## 四、docx 生成（python-docx）

**坑 15：正文里写了 Markdown 的 `**加粗**` 字面量。**
现象：Word 里直接显示星号。
修法：`rich()` 里解析 `\*\*(.+?)\*\*` 渲染成真加粗（`_emit_plain`）。

**坑 16：emoji 在 LibreOffice/PDF 渲染成方块（☒）。**
🔬⭐📐 全变成乱码。
修法：用宋体自带的几何符号 ◆ ● ▸。

**坑 17：表格列宽总和超过页宽。**
A4 21cm − 边距 5cm = 16cm 可用。列宽总和超过会在渲染时被压缩，导致"单字成行"。
修法：写表格前把各列加起来验算；加 `cantSplit` 防止行被跨页切断。

**坑 18：`doc.add_page_break()` 产生空白页。**
如果前一页内容恰好写满，插入的分页符段落会占一个空页。
修法：用 `heading.paragraph_format.page_break_before = True`。

**坑 19：黄色底纹（w:shd）在渲染时太淡。**
浅黄底在 PDF/投影里几乎不可见。
修法：重点词汇用 `WD_COLOR_INDEX.YELLOW` 原生高亮（饱和度足够）；专有名词用 w:shd 浅蓝底。

**坑 20：中文字体必须双设。**
`font.name` 只管西文，中文要 XML 层 `w:eastAsia`，否则中文回退成默认字体。用 `style_font()` 辅助函数统一处理。

## 五、docx → md 转换

**坑 21：pandoc 不识别自定义 "Source Code" 样式。**
代码块全部变成普通段落，YAML 缩进丢失。
修法：自己写 `docx2md.py`（遍历段落/表格，Source Code 段落包 ```，表格转 md 管道语法，单列表格转引用块）。

**坑 22：pandoc 把高亮转成 `<span class="mark">`。**
md 里残留 HTML。修法：后处理 `re.sub(r'<span class="mark">(.*?)</span>', r'**\1**', s)`。

## 六、词表处理

**坑 23：3500.txt 格式不齐，朴素解析错位 752 条。**
部分词条缺音标行或缺释义行，把释义行当成词头（如 "(用于否定句或短语后)也" 变成词条）。
修法：三重判定——`[...]` 开头=音标；词性缩写开头（n./v./a./ad./prep.…）=释义；**含中文=释义**；其余=词头。清洗掉词头含中文、词头过长、无释义的条目。

**坑 24：词表实际是 3874 条不是 3500。**
多出的来自短语（according to）、派生词、同形词。**口径事实**：新课标官方 3000 词（含义务教育 1500），3500 是 2003 旧课标口径被教辅沿用。文档里要如实说明。

## 七、文件与环境

**坑 25：`/tmp` 会被清空。**
下载的图片、解析好的 JSON 在下一个会话就没了。
修法：全部存 `/sandbox/workspace/`（如 assets/ 目录）。

**坑 26：bat 文件必须 CRLF。**
LF 换行的 bat 在含 `if (...)` 块时会解析错位。
修法：python 写入后 `.replace(b'\n', b'\r\n')`，或加 UTF-8 BOM + CRLF。

**坑 27：GitHub cron 用 UTC。**
`0 1 * * *` = UTC 01:00 = 北京 09:00。写错时区会导致"到点没跑"。

**坑 28：doc.add_page_break 的空白页**（同坑 18，高频踩）。

**坑 29：pkill / ps | grep 误杀自身 shell。**
命令行里含同样字符串。修法：`pgrep -f` 或按进程名 kill。

## 八、v2 流水线优化实测（2026-11-22，全部真机验证）

**坑 30：EBI 官方 /bin/ 图片端点返回的是 HTML 错误页，不是 403。**
`europepmc.webservices/rest/{pmcid}/bin/{href}.webp` 返回 200 + 190 字节 HTML（`<html><head><t…`）；
NCBI 镜像 `ncbi.nlm.nih.gov/pmc/articles/{pmcid}/bin/...` 返回 0 字节。**必须做图片魔数校验**
（JPEG=FFD8 / PNG=89504E47 / WEBP=RIFF / GIF=GIF8），HTML 错误页一律当下载失败处理。
修法（pipeline.download_figure）：EBI + NCBI 双源各试 `{href}` / `{去扩展名}.jpg` 共 6 个 URL，
全部失败则本篇无图，不阻塞主流程。坑 7 的期刊官网 CDN 规则仍是更可靠的替代。

**坑 31：全文 XML 里的 xlink:href 混杂邮箱、许可证链接、PDF 链接。**
实测一篇文章的 href 列表里有 `gov@illinois.edu`、`creativecommons.org/...`、`xxx.pdf`、`xxx-g001.webp`。
全局正则抓 href 会拿到垃圾。修法：只取 `<fig>` 元素内部的 `<graphic>` 的 href
（注意 lxml/ElementTree 命名空间写法 `{http://www.w3.org/1999/xlink}href`）。

**坑 32：VLM（glm-4.6v-flash）不服从 response_format: json_object。**
选图 prompt 要求输出 JSON，模型可能带前后缀文本。修法：不传 response_format，
用 `re.search(r"\{[^{}]*\}", content)` 兜底解析，解析失败按 0 分处理。
选图逻辑必须"任何异常回退第一张"——选图是锦上添花，不能拖垮主流程。

**坑 33：Anki TSV 去重键不一致（word 卡）。**
词卡背面写 `f"{pos} {zh}"`（如 "n. 产率"），读回去重时 split 得到 "n. 产率"，
与新增键 ("yield","产率") 不匹配 → 重复灌卡。修法：词性放 `<br>` 之后
（back = `f"{zh}<br>({pos})"`），保证 back 首段恒为中文义。TSV 一行一张卡，
卡内换行必须用 `<br>`（Anki 渲染），不能写真实换行符。去重键 = (英文词, 中文义)——
同词异义各自成卡是 feature 不是 bug。

**坑 34：state 目录必须 commit 回仓库，否则云端去重失效。**
workflow 只 `git add docs/ terms/` 的话，`state/seen-{subject}.json` 每天都是空的
（runner 全新 checkout），同一篇会反复读。修法：`git add state/` 一并提交；
但 `state/segcache/`（逐段翻译缓存）加进 .gitignore——缓存只对"当天重跑"有价值，
跨天提交只会让仓库膨胀（每天约 100KB）。

**坑 35：从 md_all 抽标题会吞进整篇正文。**
`md_all.append(md)` 存的是整篇多行字符串块，`for ln in md_all: if ln.startswith("## ")`
命中的是整个块，`ln[3:]` 就是全文。修法：循环里直接记录 `first_paper_title = p.title`。

**坑 36：edge-tts 7.3.1 可用（2026-11-22 实测，沙箱直连微软语音服务成功）。**
同步 pipeline 里用 `asyncio.run(Communicate(text, voice).save(path))` 包一层。
注意Communicate 单次长文本没问题（内部自动分段），但超过 28000 字截断保护。
失败只警告跳过，绝不能让 TTS 挂掉主流程。requirements 必须锁 `edge-tts==7.3.1`。

**坑 37：漏译检测的密度阈值。**
译文密度 = 中文字符数 / 英文单词数，学术文本正常 1.1~1.8（实测值）。
< 0.45 判"疑似漏译"，< 0.5 触发重试一次，重试后仍 < 0.45 标 `suspect` 字段，
文档里显示 ⚠️ 提示对照原文——不直接丢弃（模型偶尔就是这段难，人工看一眼比丢弃好）。

**坑 38：workflow 的 notify job 写法。**
`notify: needs: [build]` + `if: failure()` 独立 job。Bark 用 POST JSON 到
`$BARK_URL/push`（BARK_URL 形如 `https://api.day.app/{key}`，中文走 JSON body 不用 URL 编码）；
Server酱用 GET `https://sctapi.ftqq.com/{key}.send` + `--data-urlencode`。两个 Secret 都
不配时 job 必须静默跳过（echo 提示），不能报错红叉。

**坑 39：术语一致性的正确解法是"纠偏"不是"重试"。**
模型偶尔不理会 system prompt 里的既定译名。发现 terms[].zh 与 glossary.yml 冲突时，
代码直接替换成表里的译名（fix_terms），比重试整段省一次调用且 100% 生效。
glossary 键统一 lower() 匹配（模型输出 "ATP Synthase" 大小写不定）。

## 九、v2.1 优化实测（2026-11-23，单测 32/32 通过）

**坑 40：章节配额的正确实现是"两遍法"，不能边收边截。**
旧逻辑凑满 24000 字符就 return，长综述读到 Results 一半戛然而止。正确做法：
第一遍按 sec 完整分组收集（同名父子章节合并——`body.iter("sec")` 会先父后子，
父 sec 的直属 p 与子 sec 分开，同名相邻组合并避免小标题反复出现）；
第二遍按类型预算分配：core（机制/结果/讨论）75%、intro 15%、methods 10%，
每章开头重新判断剩余预算（章内 break、下一章重试），允许 10% 溢出保整段完整。
分类正则必须大小写不敏感；标题为空一律 core（宁可多读不可漏读）。
注意 conclusion 不是 intro——只匹配 introduction/background/overview。

**坑 41：3500 词表交集 tag 的实现要点。**
词表直接打包进仓库（`gaokao3500.txt`，3903 行纯单词，从已制作的 Anki CSV 单词列提取）
——不要运行时去 CDN 下载再解析（3500.txt 的行格式复杂：音标行/词性行/释义行混排）。
匹配用 lower() 全串；词表缺失返回空 set 静默降级（无 tag，不报错）。
只有词卡（words）打 tag，术语卡不打。

**坑 42：token 用量记录的采集点。**
智谱返回 `usage.prompt_tokens / completion_tokens`；VLM 响应同样有 usage 字段。
失败计入 fail 计数。按天聚合进 state/usage.json，滚动保留 90 天
（`{k: data[k] for k in sorted(data)[-90:]}`）。dry-run 不记（无模型调用）。

**坑 43：周合订本 docx 的两个坑。**
① 图片路径必须相对 **md 文件所在目录** 解析（`mdp.parent / img/xxx`），
不能用 out_dir 根——md 在 archive/{月}/ 子目录里，图片也在那里（单测抓出过）。
② 中文字体必须手动设置 `w:eastAsia`（run.font.name 只设 ascii/hAnsi，
中文会退回宋体外的默认体）；Normal 样式的 rPr 用 OxmlElement 插入。
③ 手工构造 PNG 测试图容易漏 IDAT 的 CRC 导致 python-docx 解析失败——
测试直接用 PIL 生成合法图，别手拼字节。
