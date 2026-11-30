#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
生物 / 化学竞赛文献精读流水线（v2）
------------------------------------
零依赖云端运行版：Europe PMC 检索 -> OA 全文解析 -> 免费模型翻译标注 -> 生成精读包

用法：
    python pipeline.py                    # 正常跑（需要 ZHIPU_API_KEY）
    python pipeline.py --dry-run          # 只跑检索+解析+分段，不调模型（验证链路）
    python pipeline.py --only 0           # 只处理第 1 个主题
    python pipeline.py --topic 糖酵解      # 按主题名模糊匹配，单主题调试
    python pipeline.py --max-papers 1     # 每个主题最多几篇
    python pipeline.py --fresh            # 清空逐段翻译缓存，全部重翻
    python pipeline.py --weekly           # 强制生成本周复盘页（平时周日自动生成）
    python pipeline.py --no-tts           # 不生成语音朗读

产物（单日产物自动归档到 docs/archive/{YYYY-MM}/，聚合页留在 docs/ 根）：
    docs/archive/{月份}/{subject}-YYYY-MM-DD.html  手机可读的精读页
    docs/archive/{月份}/{subject}-YYYY-MM-DD.md    可导入 ima 知识库 / Obsidian
    docs/archive/{月份}/{subject}-YYYY-MM-DD-audio.mp3  中文译文语音朗读
    docs/index.html  历史列表 · docs/coverage.md 考纲覆盖地图
    docs/terms-master.md 累积术语册 · docs/weekly-*.md 每周复盘
    docs/anki-extra.tsv  精读生词累积 Anki 卡（Tab 分隔，直接导入 Anki）
    terms/{月份}/terms-*.csv 单日卡片
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
    import yaml
except ImportError:
    sys.exit("缺少依赖：pip install requests pyyaml")

EUROPEPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
ZHIPU_ENDPOINT = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
MODEL = os.environ.get("LLM_MODEL", "glm-4.7-flash")
VLM_MODEL = os.environ.get("ZHIPU_VLM_MODEL", "glm-4.6v-flash")   # 免费看图模型：选插图用
TTS_VOICE = os.environ.get("TTS_VOICE", "zh-CN-XiaoxiaoNeural")   # 语音朗读音色
UA = {"User-Agent": "bio-chem-reading/2.0 (student research reader)"}
XLINK = "http://www.w3.org/1999/xlink"

GLOSSARY_BLOCK = ""   # 运行期由 main() 填充
GLOSSARY_MAP: dict[str, str] = {}   # 英文小写 -> 既定中文译名，用于一致性纠偏
GAO_KAO_WORDS: set[str] = set()     # 高考 3500 词表（小写），词卡打 gaokao3500 tag 用
USAGE = {"requests": 0, "input": 0, "output": 0, "vlm": 0, "fail": 0}  # 本次运行 token 用量


def make_session() -> "requests.Session":
    """带自动重试的会话。

    实测 Europe PMC 在高并发时会直接重置连接（RemoteDisconnected），
    不重试的话某一天就会整轮失败。
    """
    sess = requests.Session()
    retry = Retry(
        total=4, connect=4, read=4,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
    )
    adapter = HTTPAdapter(max_retries=retry, pool_maxsize=4)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    sess.headers.update(UA)
    return sess


SESSION = make_session()

# 教学向期刊：这些文章不讲"新发现"，而讲"这个概念该怎么理解"，
# 恰好覆盖竞赛里那些没有研究综述的考点（元素化学、晶胞、实验操作等）。
TEACHING_JOURNALS = [
    '"J Chem Educ"',
    '"Biochem Mol Biol Educ"',
    '"CBE Life Sci Educ"',
    '"Adv Physiol Educ"',
    '"J Biol Educ"',
]


def build_query(q: str, provider: str = "review") -> str:
    """按来源类型拼检索式。

    review   → 只要综述（研究前沿，知识密度最高）
    teaching → 只要教学期刊（讲清概念，适合教材型考点）
    both     → 两者都收
    """
    base = f"({q}) AND OPEN_ACCESS:Y"
    if provider == "teaching":
        j = " OR ".join(f"JOURNAL:{x}" for x in TEACHING_JOURNALS)
        return f"{base} AND ({j})"
    if provider == "both":
        j = " OR ".join(f"JOURNAL:{x}" for x in TEACHING_JOURNALS)
        return f'{base} AND (PUB_TYPE:"review" OR {j})'
    return base + ' AND PUB_TYPE:"review"'


# ----------------------------------------------------------------------------
# 数据结构
# ----------------------------------------------------------------------------


@dataclass
class Paper:
    title: str
    authors: str = ""
    journal: str = ""
    year: str = ""
    doi: str = ""
    pmcid: str = ""
    cited: int = 0
    abstract: str = ""
    sections: list[tuple[str, str]] = field(default_factory=list)  # (小标题, 段落)
    figures: list[tuple[str, str, str]] = field(default_factory=list)  # (fig_id, 图注, graphic href)
    from_abstract: bool = False   # True = 全文不可得，由摘要生成（页面标记提示）

    @property
    def citation(self) -> str:
        a = self.authors.split(",")[0].strip() if self.authors else "?"
        etal = " et al." if self.authors and "," in self.authors else ""
        return f"{a}{etal} ({self.year}) {self.journal}"


# ----------------------------------------------------------------------------
# 一、检索
# ----------------------------------------------------------------------------


def search_papers(query: str, provider: str = "review", size: int = 3) -> list[Paper]:
    """在 Europe PMC 检索开放获取论文。

    两层策略：
      ① 先用给定检索式（通常带 TITLE_ABS: 精确限定，命中 10~100 条但相关性高）
      ② 若命中不足，自动去掉 TITLE_ABS: 退回宽松检索，保证"一定有东西可读"

    排序：先按相关性取候选（不传 sort），再在本地按被引次数重排。
    直接用 sort=CITED desc 会让高被引但跑题的文章挤掉真正相关的（实测过）。
    """
    papers = _search_once(query, provider, size)
    if len(papers) >= max(1, size) or "TITLE_ABS" not in query:
        return papers
    print("    精确检索命中不足，退回宽松检索…")
    loose = query.replace("TITLE_ABS:", "").replace('("",', "(")
    got = _search_once(loose, provider, size)
    seen = {p.title for p in papers}
    return papers + [p for p in got if p.title not in seen]


def _search_once(query: str, provider: str, size: int) -> list[Paper]:
    q = build_query(query, provider)
    params = {
        "query": q,
        "format": "json",
        "pageSize": "30",          # 先多取候选，保证相关性
        "resultType": "core",
        "synonym": "false",        # 关键：关掉同义词扩展，否则关键词会被放大成无关结果
    }
    r = SESSION.get(f"{EUROPEPMC}/search", params=params, timeout=45)
    r.raise_for_status()
    out: list[Paper] = []
    for item in r.json().get("resultList", {}).get("result", []):
        pmcid = item.get("pmcid", "") or ""
        p = Paper(
            title=clean_text(item.get("title", "")),
            authors=item.get("authorString", "") or "",
            journal=item.get("journalInfo", {}).get("journal", {}).get("title", "")
            or item.get("bookOrReportDetails", {}).get("publisher", ""),
            year=str(item.get("pubYear", "")),
            doi=item.get("doi", "") or "",
            pmcid=pmcid,
            cited=int(item.get("citedByCount", 0) or 0),
            abstract=clean_text(item.get("abstractText", "") or ""),
        )
        if p.title:
            out.append(p)
    # 相关性优先：只在前 12 条候选里做"经典度"重排，避免跑题文章靠被引量挤进来
    head = out[:12]
    head.sort(key=lambda x: x.cited, reverse=True)
    return head[:size]


# ----------------------------------------------------------------------------
# 二、取全文（含插图元数据提取）
# ----------------------------------------------------------------------------


def fetch_fulltext(paper: Paper, max_chars: int = 24000) -> bool:
    """取 OA 全文 XML 并解析成 (小节标题, 段落) 列表。失败返回 False（调用方降级用 abstract）。

    v2.1 章节配额：不再"凑满 24000 字符硬截断"（长综述经常读到 Results 一半戛然而止），
    而是按章节类型加权分配——机制/结果/讨论（core）吃 75% 预算，Intro/背景压缩到 15%，
    Methods 压缩到 10%（竞赛读者用不上试剂浓度）。读的是完整逻辑而不是前半截。

    顺带提取 <fig> 里的插图元数据。注意：xlink:href 在全文里也出现在邮箱、许可证、
    PDF 链接等处（实测），必须限定在 fig 内部的 graphic 元素里取。
    """
    if not paper.pmcid:
        return False
    url = f"{EUROPEPMC}/{paper.pmcid}/fullTextXML"
    try:
        r = SESSION.get(url, timeout=60)
        if r.status_code != 200 or len(r.content) < 2000:
            return False
        root = ET.fromstring(r.content)
    except Exception:
        return False

    body = root.find(".//body")
    if body is None:
        return False

    for fig in root.findall(".//fig")[:4]:
        fid = fig.get("id") or ""
        cap_el = fig.find("caption")
        cap = clean_text("".join(cap_el.itertext())) if cap_el is not None else ""
        g = fig.find(".//graphic")
        href = (g.get(f"{{{XLINK}}}href") or "") if g is not None else ""
        if fid and href:
            paper.figures.append((fid, cap[:220], href))

    # 第一遍：按章节分组完整收集（含同名父子章节合并），不做截断
    grouped: list[tuple[str, str, list[str]]] = []   # (章节名, 类型, 段落)
    for sec in body.iter("sec"):
        title_el = sec.find("title")
        sec_title = clean_text("".join(title_el.itertext())) if title_el is not None else ""
        kind = classify_section(sec_title)
        paras = []
        for p in sec.findall("p"):
            text = clean_text("".join(p.itertext()))
            if len(text) < 120:      # 太短的句子/引导语跳过
                continue
            if is_boilerplate(text):
                continue
            paras.append(text)
        if not paras:
            continue
        if sec_title and grouped and grouped[-1][0] == sec_title and grouped[-1][1] == kind:
            grouped[-1][2].extend(paras)     # 同名章节（iter 先父后子）合并，避免小标题反复出现
        else:
            grouped.append((sec_title, kind, paras))
    if not grouped:
        return False

    # 第二遍：按类型预算分配（文档序即阅读序：Intro 在前、Results 居中、Methods 靠后）
    budget = {"core": max_chars * 0.75, "intro": max_chars * 0.15, "methods": max_chars * 0.10}
    used = {"core": 0, "intro": 0, "methods": 0}
    for sec_title, kind, paras in grouped:
        cap = budget[kind]
        for text in paras:
            if used[kind] + len(text) <= cap * 1.1:   # 允许 10% 溢出以保整段完整
                paper.sections.append((sec_title, text))
                used[kind] += len(text)
            else:
                break          # 该类型预算耗尽：本章剩余段丢弃，下一个同类章节重新尝试
    if any(used[k] >= budget[k] for k in ("core", "intro", "methods")):
        print(f"    章节配额：core {used['core']} / intro {used['intro']} / "
              f"methods {used['methods']} 字符（超配额章节已截）")
    return len(paper.sections) >= 3


# 章节分类：标题命中即归类；无标题/其他一律 core（宁可多读不可漏读）
SECTION_KINDS = [
    ("intro", re.compile(r"introduction|background|overview|prelude|opening remark", re.I)),
    ("methods", re.compile(r"methods|materials|experimental|procedure|protocol|study design|"
                           r"data availability|statistical analysis", re.I)),
]


def classify_section(title: str) -> str:
    t = (title or "").strip()
    if not t:
        return "core"
    for kind, pat in SECTION_KINDS:
        if pat.search(t):
            return kind
    return "core"


BOILER = re.compile(
    r"(this article is protected|all rights reserved|copyright ©|"
    r"downloaded from|terms and conditions|creative commons|"
    r"supplementary material|conflict of interest|funding source)",
    re.I,
)


def is_boilerplate(text: str) -> bool:
    return bool(BOILER.search(text))


def clean_text(t: str) -> str:
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


IMG_MAGIC = [(b"\xff\xd8", ".jpg"), (b"\x89PNG", ".png"), (b"RIFF", ".webp"), (b"GIF8", ".gif")]


def sniff_ext(data: bytes) -> str:
    for magic, ext in IMG_MAGIC:
        if data[:len(magic)] == magic:
            return ext
    return ""


def download_figure(paper: Paper, href: str) -> tuple[bytes, str] | None:
    """下载论文插图。多源尝试 + 魔数校验，全挂返回 None（不影响主流程）。

    实测：Europe PMC 的 /bin/ 端点对部分出版商返回 HTML 错误页 / NCBI 镜像返回 0 字节，
    所以每个 URL 的返回都必须做图片魔数校验，HTML 错误页当下载失败处理。
    """
    stem = re.sub(r"\.[a-zA-Z0-9]{2,5}$", "", href)
    candidates = []
    if paper.pmcid:
        for base in (EUROPEPMC, f"https://www.ncbi.nlm.nih.gov/pmc/articles"):
            candidates += [
                f"{base}/{paper.pmcid}/bin/{href}",
                f"{base}/{paper.pmcid}/bin/{stem}.jpg",
                f"{base}/{paper.pmcid}/bin/{stem}",
            ]
    for url in candidates:
        try:
            r = SESSION.get(url, timeout=30)
            data = r.content
            if r.status_code == 200 and len(data) > 1000:
                ext = sniff_ext(data)
                if ext:
                    return data, ext
        except Exception:
            continue
    return None


def vlm_pick_figure(cands: list[tuple[str, str, bytes]]) -> int:
    """用免费视觉模型（GLM-4.6V-Flash）从候选图里挑最适合精读的"机制示意图"。

    返回选中的下标。任何失败都回退 0（第一张）——选图只是锦上添花，不能拖垮主流程。
    """
    key = os.environ.get("ZHIPU_API_KEY", "").strip()
    if not key:
        return 0
    best, best_score = 0, -1.0
    for i, (_fname, _cap, data) in enumerate(cands[:4]):
        try:
            b64 = base64.b64encode(data).decode()
            r = SESSION.post(
                ZHIPU_ENDPOINT,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": VLM_MODEL,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "image_url",
                             "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                            {"type": "text",
                             "text": "这是学术论文插图。判断它的类型并打分（10 分制）："
                                     "mechanism=讲清原理/流程的示意图（8-10 分）；"
                                     "data=纯数据图表（4-7 分）；photo=显微照片/实物照片（0-3 分）。"
                                     '只输出 JSON：{"type":"...","score":数字}'},
                        ],
                    }],
                    "temperature": 0.2,
                    "max_tokens": 120,
                },
                timeout=60,
            )
            content = r.json()["choices"][0]["message"]["content"]
            u = r.json().get("usage") or {}
            USAGE["input"] += int(u.get("prompt_tokens", 0) or 0)
            USAGE["output"] += int(u.get("completion_tokens", 0) or 0)
            USAGE["vlm"] += 1
            m = re.search(r"\{[^{}]*\}", content)   # VLM 不一定服从 json_object，正则兜底
            score = float(json.loads(m.group(0)).get("score", 0)) if m else 0.0
            if score > best_score:
                best, best_score = i, score
        except Exception:
            continue
    print(f"    选图：VLM 得分 {best_score:.0f}/10")
    return best


# ----------------------------------------------------------------------------
# 三、分段
# ----------------------------------------------------------------------------


def split_long(text: str, limit: int = 900) -> list[str]:
    """把超长段落按句子切到 limit 字符以内。"""
    if len(text) <= limit:
        return [text]
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z(])", text)
    chunks, buf = [], ""
    for s in sents:
        if len(buf) + len(s) + 1 <= limit:
            buf = f"{buf} {s}".strip()
        else:
            if buf:
                chunks.append(buf)
            buf = s
    if buf:
        chunks.append(buf)
    return chunks


# ----------------------------------------------------------------------------
# 四、模型：翻译 + 三档标注
# ----------------------------------------------------------------------------

SYSTEM_PROMPT = """你是给中国高中生物/化学竞赛生做文献精读的助教。你的读者是高中生，英语能读但慢，学科基础扎实（已学完高中必修+部分竞赛内容），但没读过英文论文。

对给定英文段落，输出严格 JSON（不要任何解释、不要 markdown 代码块）：
{
  "zh": "完整中文译文，学术准确、语句通顺，专业术语用中文规范译名，首次出现可加英文原词",
  "terms": [{"en":"学科术语英文","zh":"中文规范译名","note":"一句话解释（是什么/干什么用）","syllabus":"关联的竞赛考纲模块，如 糖代谢·糖酵解调控；不确定则填 通用"}],
  "words": [{"en":"高中核心词汇","pos":"v./n./adj.","zh":"此语境下的准确中文","example":"原文中出现的短语片段"}],
  "chunks": [{"pattern":"学术句式","use":"作用，如 表因果/表让步/引出结论","hint":"仿写提示"}]
}

规则：
1. terms 只收真正的学科概念（酶名、通路名、化学机理、结构术语），每段 2~5 个，不要凑数。
2. words 收「高中及以上」词汇：常见高中词（如 by-product 副产物、algae 藻类、pigment 色素、drought 干旱、intensity 强度、potential 电位/势）和学术拓展词都要收；一词多义时必须给「该语境」的准确中文释义；每段 2~6 个。初中以下基础词（the/of/big/very 这类）不收。
3. chunks 每段 0~2 个，没有就给空数组。
4. 译文必须完整覆盖全段，不许省略、不许总结。
5. 严格输出 JSON。"""


def load_glossary(path: str = "glossary.yml") -> str:
    """读取用户自建术语表，拼进 system prompt。路径不存在就返回空串。

    同时填充 GLOSSARY_MAP（英文小写 -> 中文译名），供逐段结果做一致性纠偏：
    模型偶尔不理会 prompt 里的既定译名，与其重试整段，不如代码直接改成表里的名字。
    """
    p = Path(path)
    if not p.exists():
        return ""
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return ""
    g = data.get("glossary") or {}
    if not g:
        return ""
    lines = []
    for k, v in g.items():
        GLOSSARY_MAP[str(k).strip().lower()] = str(v).strip()
        lines.append(f"- {str(k).strip()} = {str(v).strip()}")
    return "\n\n【既定译名（必须优先采用，不要自行改写）】\n" + "\n".join(lines)


def fix_terms(res: dict | None) -> dict | None:
    """术语一致性纠偏：terms[].zh 与 glossary 冲突时，强制改成既定译名。"""
    if not res or not GLOSSARY_MAP:
        return res
    n = 0
    for t in res.get("terms", []):
        en = (t.get("en") or "").strip().lower()
        canonical = GLOSSARY_MAP.get(en)
        if canonical and (t.get("zh") or "").strip() != canonical:
            t["zh"] = canonical
            n += 1
    if n:
        print(f"    术语纠偏 {n} 处（按 glossary.yml）")
    return res


def zh_density(en: str, zh: str) -> float:
    """译文密度：中文字符数 / 英文单词数。学术文本正常区间约 1.1~1.8。"""
    en_words = max(1, len(en.split()))
    zh_chars = len(re.sub(r"\s", "", zh))
    return zh_chars / en_words


def translation_ok(en: str, zh: str) -> bool:
    """漏译检测：短段不判；密度 < 0.45 视为疑似漏译（模型把长段总结成了两句话）。"""
    if len(en.split()) < 12:
        return True
    return zh_density(en, zh) >= 0.45


def call_llm(text: str, retries: int = 4, system: str | None = None) -> dict | None:
    key = os.environ.get("ZHIPU_API_KEY", "").strip()
    if not key:
        return None
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system",
             "content": system if system is not None else (SYSTEM_PROMPT + GLOSSARY_BLOCK)},
            {"role": "user", "content": text},
        ],
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
    }
    for attempt in range(retries):
        try:
            r = SESSION.post(
                ZHIPU_ENDPOINT,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
                timeout=120,
            )
            if r.status_code == 429:
                wait = 2 ** attempt
                print(f"    限流，{wait}s 后重试...")
                time.sleep(wait)
                continue
            r.raise_for_status()
            data = r.json()
            u = data.get("usage") or {}
            USAGE["input"] += int(u.get("prompt_tokens", 0) or 0)
            USAGE["output"] += int(u.get("completion_tokens", 0) or 0)
            USAGE["requests"] += 1
            return json.loads(data["choices"][0]["message"]["content"])
        except json.JSONDecodeError:
            USAGE["fail"] += 1
            print("    模型返回非 JSON，重试...")
            time.sleep(2)
        except Exception as e:
            USAGE["fail"] += 1
            print(f"    调用失败({e})，重试...")
            time.sleep(2 ** attempt)
    return None


def seg_cache_path(paper: Paper, idx: int, text: str, state_dir: Path) -> Path:
    """断点续跑的缓存文件：按论文标识分目录，文件名 = 段序号 + 段内容哈希。

    用内容哈希而不是纯序号，即使重跑时分段略有变化也能命中已完成的段。
    """
    ident = re.sub(r"[^\w]", "_", (paper.doi or paper.pmcid or paper.title[:40]).strip())[:60]
    h = hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
    return state_dir / "segcache" / ident / f"{idx:03d}-{h}.json"


# ----------------------------------------------------------------------------
# 五、组装输出
# ----------------------------------------------------------------------------


def build_paper_md(
    paper: Paper,
    results: list[tuple[str, str, dict | None]],
    series_line: str | None = None,
    figure: tuple[str, str] | None = None,
) -> tuple[str, list[list[str]], list[str]]:
    """组装单篇 md。返回 (md, 卡片行, 考纲模块列表)。"""
    lines = [f"## {paper.title}", ""]
    lines.append(f"> {paper.citation} ｜ 被引 {paper.cited} ｜ DOI: `{paper.doi or '—'}`")
    if paper.from_abstract:
        lines.append("> ⚠️ **本篇基于摘要**：全文不在开放获取子集，本篇由摘要生成，深度不及全文版。")
    if series_line:
        lines.append("> 📌 " + series_line)
    lines.append("")
    if figure:
        fname, cap = figure
        lines.append(f"![{cap}](img/{fname})")
        lines.append("")
    rows: list[list[str]] = []
    syllabus_seen: list[str] = []
    last_sec = None
    for sec, text, res in results:
        if sec and sec != last_sec:
            lines += [f"### {sec}", ""]
            last_sec = sec
        lines.append("> **原文**：" + text)
        if res:
            lines.append("> **译文**：" + res.get("zh", "（缺）"))
            if res.get("suspect"):
                lines.append("> ⚠️ 本段译文疑似不完整（自动检测：译文密度偏低），建议对照原文。")
            lines.append(">")
            for t in res.get("terms", []):
                syl = t.get("syllabus", "通用") or "通用"
                lines.append(
                    f"> 🔬 **{t.get('en','')}** {t.get('zh','')} —— {t.get('note','')}"
                    f"｜考纲：{syl}"
                )
                rows.append([t.get("en", ""), t.get("zh", ""), t.get("note", ""),
                             paper.title[:40], syl])
                if syl != "通用":
                    syllabus_seen.append(syl)
            for w in res.get("words", []):
                lines.append(
                    f"> ⭐ **{w.get('en','')}** *{w.get('pos','')}* {w.get('zh','')}"
                    f" — *{w.get('example','')}*"
                )
                rows.append([w.get("en", ""), w.get("zh", ""),
                             f"({w.get('pos','')}) {w.get('example','')}", paper.title[:40], ""])
            for c in res.get("chunks", []):
                lines.append(f"> 📐 **{c.get('pattern','')}** {c.get('use','')} — 仿写：{c.get('hint','')}")
        else:
            lines.append("> ⚠️ 本段标注失败（模型限流或超时），原文照常可读。")
        lines.append("")
    return "\n".join(lines), rows, syllabus_seen


HTML_TPL = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{--fg:#1f2328;--dim:#656d76;--line:#e5e7eb;--bg:#fbfaf8;--accent:#0d6efd}}
*{{box-sizing:border-box}}
body{{margin:0;padding:16px 14px 60px;background:var(--bg);color:var(--fg);
font:16px/1.75 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:860px;margin:0 auto}}
h1{{font-size:22px;line-height:1.4;margin:8px 0 4px}}
h2{{font-size:19px;margin:32px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--line)}}
h3{{font-size:16px;margin:22px 0 8px;color:var(--dim)}}
.meta{{color:var(--dim);font-size:13px;margin-bottom:18px}}
.para{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:14px 0}}
.en{{color:#3b4252;font-size:15px;font-style:italic}}
.zh{{margin-top:10px;padding-top:10px;border-top:1px dashed var(--line)}}
.tag{{display:block;margin:6px 0;font-size:14px;line-height:1.6;padding-left:2px}}
.t{{color:#0b5cad}} .w{{color:#8a4b00}} .c{{color:#0a7a4a}}
.warn{{color:#b45309;background:#fef3c7;border-radius:6px;padding:4px 8px}}
figure{{margin:16px 0;text-align:center}}
figure img{{max-width:100%;height:auto;border:1px solid var(--line);border-radius:8px;background:#fff}}
figcaption{{font-size:12.5px;color:var(--dim);margin-top:6px;text-align:left}}
audio{{width:100%;margin:8px 0}}
.nav{{position:sticky;bottom:0;background:rgba(251,250,248,.95);backdrop-filter:blur(6px);
border-top:1px solid var(--line);padding:8px 0;font-size:13px;color:var(--dim)}}
</style></head><body>{body}</body></html>"""


def split_marker(body: str, marker: str = "：") -> str:
    """从 '**原文**：xxx' 里取出 xxx。
    坑：不能写 body[8:]，因为 '**原文**：' 只有 7 个字符，会吃掉首字。"""
    return body.split(marker, 1)[1] if marker in body else body


def inline_md(s: str) -> str:
    """轻量行内 Markdown：`code`、**粗体**、*斜体*。先转义再替换，避免注入。"""
    s = html.escape(s, quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", s)
    return s


def md_to_html(md_lines: list[str], title: str) -> str:
    """极简 Markdown -> HTML（只处理本篇用到的语法），并把 > 引用块转成卡片。

    坑：build_paper_md 会输出裸 ">" 行（引用块续行），若当普通文本处理，
    页面上每个段落卡之间都会漏出一个多余的 ">" 字符。
    """
    out, in_quote = [], False
    for ln in md_lines:
        s = ln.rstrip()
        if s.startswith("> ") or s == ">":
            body = s[2:] if len(s) > 1 else ""
            if not in_quote:
                out.append('<div class="para">')
                in_quote = True
            if not body.strip() or body.strip() == ">":
                continue                      # 裸 ">" / 空引用行：卡片继续，不输出任何内容
            if body.startswith("**原文**"):
                out.append(f'<div class="en">{inline_md(split_marker(body))}</div>')
            elif body.startswith("**译文**"):
                out.append(f'<div class="zh">{inline_md(split_marker(body))}</div>')
            elif body.startswith("🎧"):
                m2 = re.search(r"\(([^)]+\.mp3)\)", body)
                if m2:
                    out.append(
                        f'<span class="tag">🎧 语音朗读 <audio controls preload="none" '
                        f'src="{html.escape(m2.group(1))}"></audio></span>'
                    )
                else:
                    out.append(f'<span class="tag">{inline_md(body)}</span>')
            elif body.startswith("🔬"):
                out.append(f'<span class="tag t">{inline_md(body)}</span>')
            elif body.startswith("⭐"):
                out.append(f'<span class="tag w">{inline_md(body)}</span>')
            elif body.startswith("📐"):
                out.append(f'<span class="tag c">{inline_md(body)}</span>')
            elif body.startswith("⚠️"):
                out.append(f'<span class="tag warn">{inline_md(body)}</span>')
            else:
                out.append(f'<span class="tag">{inline_md(body)}</span>')
        else:
            if in_quote:
                out.append("</div>")
                in_quote = False
            m = re.match(r"!\[(.*?)\]\(([^)]+)\)", s.strip())
            if m:
                out.append(
                    f'<figure><img src="{html.escape(m.group(2))}" alt="figure" '
                    f'style="max-width:100%;height:auto"><figcaption>{inline_md(m.group(1))}</figcaption></figure>'
                )
            elif s.startswith("## "):
                out.append(f"<h2>{inline_md(s[3:])}</h2>")
            elif s.startswith("### "):
                out.append(f"<h3>{inline_md(s[4:])}</h3>")
            elif s.startswith("# "):
                out.append(f"<h1>{inline_md(s[2:])}</h1>")
            elif s.strip() == "---":
                out.append("<hr>")
            elif s.startswith("> "):
                pass
            elif s.strip():
                out.append(inline_md(s.strip()))
    if in_quote:
        out.append("</div>")
    return HTML_TPL.format(title=html.escape(title), body="\n".join(out))


# ----------------------------------------------------------------------------
# 六、学习闭环：Anki 累积 / 术语册 / 覆盖地图 / 每周复盘 / 系列导读
# ----------------------------------------------------------------------------


def append_anki(items: list[tuple[str, dict]], subject: str, path: Path) -> int:
    """把本篇的 terms + words 追加进累积 Anki 卡片（TSV：Front / Back / Tags）。

    去重键 = (英文词, 中文义)：同一个英文词在不同语境义项不同，两个义项都值得一张卡。
    卡面用 <br> 而不是换行——Anki 的 TSV 导入一行一张卡，HTML 换行由 Anki 渲染。
    """
    if not items:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: set[tuple[str, str]] = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) >= 2:
                existing.add((parts[0].split("<br>")[0].strip(), parts[1].split("<br>")[0].strip()))
    subj = subject or "all"
    added = 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        if not existing:
            w.writerow(["Front", "Back", "Tags"])
        for kind, it in items:
            en = re.sub(r"[\t\r\n]+", " ", str(it.get("en", ""))).strip()
            zh = re.sub(r"[\t\r\n]+", " ", str(it.get("zh", ""))).strip()
            if not en or not zh or (en, zh) in existing:
                continue
            existing.add((en, zh))
            if kind == "term":
                note = re.sub(r"[\t\r\n]+", " ", str(it.get("note", ""))).strip()
                front, back, tag = en, f"{zh}<br>{note}", f"biochem {subj} term"
            else:
                ex = re.sub(r"[\t\r\n]+", " ", str(it.get("example", ""))).strip()
                pos = str(it.get("pos", "")).strip()
                front = f"{en}<br>{ex}" if ex else en
                # 词性放 <br> 之后，保证 back 首段恒为中文义——读回去重时按 (en, zh) 匹配
                back = f"{zh}<br>({pos})" if pos else zh
                tag = f"biochem {subj} word"
                if GAO_KAO_WORDS and en.lower() in GAO_KAO_WORDS:
                    tag += " gaokao3500"    # 词表交集：Anki 里按 tag 优先复习高考词
            w.writerow([front, back, tag])
            added += 1
    return added


def update_terms_master(items: list[tuple[str, str, str, str]], state_dir: Path,
                        out_dir: Path, today: str) -> None:
    """累积术语册：state/terms-master.json 记全量，docs/terms-master.md 是可读版。

    每月 1 号自动快照一份 terms-master-YYYY-MM.md，方便按月回顾。
    """
    master_path = state_dir / "terms-master.json"
    try:
        master = json.loads(master_path.read_text(encoding="utf-8"))
    except Exception:
        master = {}
    for en, zh, note, syl in items:
        en = (en or "").strip()
        if not en:
            continue
        rec = master.setdefault(en.lower(), {"en": en})
        rec["zh"] = zh or rec.get("zh", "")
        if note and not rec.get("note"):
            rec["note"] = note
        if syl and syl != "通用":
            rec["syllabus"] = syl
        rec["count"] = rec.get("count", 0) + 1
        rec["last"] = today
    master_path.parent.mkdir(parents=True, exist_ok=True)
    master_path.write_text(json.dumps(master, ensure_ascii=False, indent=1), encoding="utf-8")

    ranked = sorted(master.values(), key=lambda r: (-r.get("count", 0), r["en"]))
    lines = [
        f"# 竞赛累积术语册（{len(ranked)} 个术语）",
        "",
        f"> 由每日精读自动累积，按出现频次排序。最后更新：{today}。每月 1 号生成当月快照。",
        "",
        "| 术语 | 中文 | 说明 | 考纲 | 次数 | 最近 |",
        "|---|---|---|---|---|---|",
    ]
    for r in ranked:
        lines.append(
            f"| {r['en']} | {r.get('zh','')} | {r.get('note','')} "
            f"| {r.get('syllabus','通用')} | {r.get('count',0)} | {r.get('last','')} |"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "terms-master.md").write_text("\n".join(lines), encoding="utf-8")
    if today.endswith("-01"):     # 每月 1 号快照
        (out_dir / f"terms-master-{today[:7]}.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"术语册累积：{len(ranked)} 个术语")


def update_coverage(counts: Counter, state_dir: Path, out_dir: Path, today: str) -> None:
    """考纲覆盖地图：模块 -> 累计卡片数 + 最近一次日期，生成 docs/coverage.md。"""
    cov_path = state_dir / "coverage.json"
    try:
        cov = json.loads(cov_path.read_text(encoding="utf-8"))
    except Exception:
        cov = {}
    for module, n in counts.items():
        rec = cov.setdefault(module, {"count": 0, "last": ""})
        rec["count"] += int(n)
        rec["last"] = today
    cov_path.parent.mkdir(parents=True, exist_ok=True)
    cov_path.write_text(json.dumps(cov, ensure_ascii=False, indent=1), encoding="utf-8")

    ranked = sorted(cov.items(), key=lambda kv: -kv[1]["count"])
    max_n = max((v["count"] for _, v in ranked), default=1)
    lines = [
        "# 考纲覆盖地图",
        "",
        f"> 每段精读标注的术语都按「考纲模块」记账。覆盖越薄的模块就是下一步该读的方向。",
        f"> 最后更新：{today}。",
        "",
        "| 考纲模块 | 累计卡片 | 最近一次 | 覆盖 |",
        "|---|---|---|---|",
    ]
    for module, v in ranked:
        bar = "█" * max(1, round(v["count"] * 24 / max_n))
        lines.append(f"| {module} | {v['count']} | {v['last']} | {bar} |")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "coverage.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"覆盖地图：{len(cov)} 个模块")


def load_series(state_dir: Path, topic: str) -> list[dict]:
    try:
        return json.loads((state_dir / "series.json").read_text(encoding="utf-8")).get(topic, [])
    except Exception:
        return []


def build_series_line(hist: list[dict], topic: str) -> str | None:
    """系列导读：同主题第 N 篇时，提示上一篇内容和它的核心术语。"""
    if not hist:
        return None
    last = hist[-1]
    terms = "、".join(last.get("terms", [])[:3])
    line = f"**系列阅读**：「{topic}」主题的第 {len(hist) + 1} 篇。"
    line += f"上次（{last.get('date','')}）读了《{last.get('title','')}》"
    if terms:
        line += f"，先回顾它的核心术语：{terms}"
    return line


def record_series(state_dir: Path, topic: str, today: str, title: str, top_terms: list[str]) -> None:
    path = state_dir / "series.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    hist = data.setdefault(topic, [])
    hist.append({"date": today, "title": title[:80], "terms": top_terms})
    data[topic] = hist[-20:]        # 每主题只留最近 20 条
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def build_weekly(out_dir: Path, today: str, subject: str | None) -> bool:
    """每周复盘页：本周文章清单 + 本周术语合并复习表。周日自动触发（或 --weekly）。"""
    posts_path = out_dir / "posts.json"
    try:
        posts = json.loads(posts_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    d = datetime.strptime(today, "%Y-%m-%d")
    week_start = (d - timedelta(days=6)).strftime("%Y-%m-%d")
    recent = [p for p in posts if p.get("date", "") >= week_start]
    if not recent:
        return False

    term_counter: Counter = Counter()
    term_meta: dict[str, tuple[str, str]] = {}
    for p in recent:
        mdp = out_dir / str(p.get("md", ""))
        if not p.get("md") or not mdp.exists():
            continue
        for ln in mdp.read_text(encoding="utf-8").splitlines():
            m = re.match(r"> 🔬 \*\*(.+?)\*\* (.+?) —— (.+?)(?:｜考纲：(.+))?$", ln.strip())
            if m:
                key = f"{m.group(1)}｜{m.group(2)}"
                term_counter[key] += 1
                term_meta.setdefault(key, (m.group(3), m.group(4) or "通用"))

    iso = d.isocalendar()
    lines = [
        f"# 每周复盘 {iso.year}-W{iso.week:02d}（{week_start} ~ {today}）",
        "",
        f"本周读了 **{len(recent)}** 个批次，累计标注 **{sum(p.get('terms',0) for p in recent)}** 张卡片。",
        "",
        "## 本周文章",
        "",
    ]
    for p in sorted(recent, key=lambda x: x["date"], reverse=True):
        badge = "🧬" if p["subject"] == "bio" else ("⚗️" if p["subject"] == "chem" else "📄")
        lines.append(f"- {p['date']} {badge} [{p['title'][:60]}]({p.get('file','')})（{p.get('terms',0)} 卡）")
    lines += ["", "## 本周术语复习（按出现次数排序，考完就扔的只留高频）", ""]
    top = term_counter.most_common(40)
    if top:
        lines += ["| 术语 | 说明 | 考纲 | 次数 |", "|---|---|---|---|"]
        for key, n in top:
            en, zh = key.split("｜", 1)
            note, syl = term_meta.get(key, ("", "通用"))
            lines.append(f"| **{en}** {zh} | {note} | {syl} | {n} |")
    else:
        lines.append("（本周无术语记录）")

    name = f"weekly-{iso.year}-W{iso.week:02d}"
    if subject:
        name += f"-{subject}"
    (out_dir / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / f"{name}.html").write_text(
        md_to_html("\n".join(lines).splitlines(), f"每周复盘 W{iso.week:02d}"), encoding="utf-8"
    )
    print(f"每周复盘已生成：docs/{name}.html")
    return True


def load_gaokao_words(path: str = "gaokao3500.txt") -> set[str]:
    """加载高考 3500 词表（仓库自带，MIT 许可的社区整理版），词卡打交集 tag 用。

    词表缺失/为空 → 空 set，tag 功能静默关闭，不影响主流程。
    """
    p = Path(path)
    if not p.exists():
        print("（未找到 gaokao3500.txt，词卡不打词表 tag）")
        return set()
    try:
        words = {
            ln.strip().lower()
            for ln in p.read_text(encoding="utf-8-sig").splitlines()
            if ln.strip() and ln.strip().isascii()
        }
        print(f"已加载高考词表 {len(words)} 词（词卡将打 gaokao3500 tag）")
        return words
    except Exception:
        return set()


def save_usage(state_dir: Path, today: str) -> None:
    """把本次运行的 token 用量累计进 state/usage.json（按天一行，保留 90 天）。

    免费额度监控用：智谱 Flash 免费档不收费，但记录输入/输出 token 与失败次数，
    哪天额度收紧或某天失败激增，一眼能看出。
    """
    path = state_dir / "usage.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    rec = data.setdefault(today, {"requests": 0, "input": 0, "output": 0, "vlm": 0, "fail": 0})
    for k, v in USAGE.items():
        rec[k] = rec.get(k, 0) + v
    data = {k: data[k] for k in sorted(data)[-90:]}   # 只留最近 90 天
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Token 用量：输入 {USAGE['input']} / 输出 {USAGE['output']} / "
          f"VLM {USAGE['vlm']} 次 / 失败 {USAGE['fail']} 次（历史按天见 state/usage.json）")


def build_weekly_docx(out_dir: Path, today: str, subject: str | None) -> bool:
    """周合订本：本周 7 天的精读合并成一个可打印 docx（周日自动 / --weekly）。

    与网页版同源数据（posts.json + archive 的 md），排版规则：
    封面清单 -> 每篇从新页开始 -> 原文/译文/标注分段 -> 插图按 12cm 嵌入。
    python-docx 缺失则跳过，不影响网页版周报。
    """
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor
    except ImportError:
        print("    周合订本跳过（pip install python-docx）")
        return False

    posts_path = out_dir / "posts.json"
    try:
        posts = json.loads(posts_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    d = datetime.strptime(today, "%Y-%m-%d")
    week_start = (d - timedelta(days=6)).strftime("%Y-%m-%d")
    recent = [p for p in posts if p.get("date", "") >= week_start]
    if not recent:
        return False

    C_TERM, C_WORD, C_CHUNK = (RGBColor(0x14, 0x40, 0x7C), RGBColor(0x8A, 0x4B, 0x00),
                               RGBColor(0x0A, 0x7A, 0x4A))

    def set_font(run, cn="宋体", en="Times New Roman", size=None, color=None, bold=None):
        run.font.name = en
        rPr = run._element.get_or_add_rPr()
        rFonts = rPr.find(qn("w:rFonts"))
        if rFonts is None:
            rFonts = OxmlElement("w:rFonts")
            rPr.insert(0, rFonts)
        rFonts.set(qn("w:eastAsia"), cn)
        rFonts.set(qn("w:ascii"), en)
        rFonts.set(qn("w:hAnsi"), en)
        if size is not None:
            run.font.size = Pt(size)
        if bold is not None:
            run.font.bold = bold
        if color is not None:
            run.font.color.rgb = color

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = sec.bottom_margin = Cm(2.0)
        sec.left_margin = sec.right_margin = Cm(2.4)
    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(10.5)
    rPr = normal.element.get_or_add_rPr()
    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:eastAsia"), "宋体")
    rPr.insert(0, rFonts)

    iso = d.isocalendar()
    title = doc.add_heading(f"每周精读合订本 {iso.year}-W{iso.week:02d}", level=0)
    set_font(title.runs[0], cn="黑体", size=20)
    p0 = doc.add_paragraph(f"{week_start} ~ {today} ｜ 共 {len(recent)} 个批次 ｜ "
                           f"累计 {sum(pp.get('terms', 0) for pp in recent)} 张卡片")
    set_font(p0.runs[0], size=10.5)
    for pp in sorted(recent, key=lambda x: x["date"]):
        li = doc.add_paragraph(f"• {pp['date']}  {pp['title'][:60]}")
        set_font(li.runs[0], size=10.5)

    def add_note_line(body: str, color) -> None:
        para = doc.add_paragraph()
        clean = re.sub(r"\*\*|\*", "", body)
        if "｜考纲：" in clean:            # 只有术语行带考纲，才补右括号（避免每行多出一个孤立"）"）
            clean = clean.replace("｜考纲：", "（考纲：") + "）"
        run = para.add_run(clean)
        set_font(run, size=9.5, color=color)
        para.paragraph_format.space_after = Pt(2)

    first = True
    for pp in sorted(recent, key=lambda x: x["date"]):
        mdp = out_dir / str(pp.get("md", ""))
        if not pp.get("md") or not mdp.exists():
            continue
        if not first:
            doc.add_page_break()
        first = False
        for ln in mdp.read_text(encoding="utf-8").splitlines():
            s = ln.rstrip()
            if s.startswith("> 🎧"):
                continue    # docx 无音频，跳过
            if s.startswith("## "):
                h1 = doc.add_heading(s[3:], level=1)
                set_font(h1.runs[0], cn="黑体", size=15)
            elif s.startswith("### "):
                h2 = doc.add_heading(s[4:], level=2)
                set_font(h2.runs[0], cn="黑体", size=12)
            elif s.startswith("> **原文**："):
                para = doc.add_paragraph(split_marker(s[2:]))
                set_font(para.runs[0], size=10.5)
            elif s.startswith("> **译文**："):
                para = doc.add_paragraph(split_marker(s[2:]))
                set_font(para.runs[0], size=10.5)
                para.paragraph_format.space_before = Pt(4)
            elif s.startswith("> 🔬"):
                add_note_line(s[2:], C_TERM)
            elif s.startswith("> ⭐"):
                add_note_line(s[2:], C_WORD)
            elif s.startswith("> 📐"):
                add_note_line(s[2:], C_CHUNK)
            elif s.startswith("> ") and s.strip() != ">":
                para = doc.add_paragraph(re.sub(r"\*\*|\*", "", s[2:]))
                set_font(para.runs[0], size=9.5)
            else:
                m = re.match(r"!\[(.*?)\]\((img/[^)]+)\)", s.strip())
                if m:
                    img = mdp.parent / m.group(2)   # 相对路径基于 md 所在目录（archive/{月}/）
                    if img.exists():
                        try:
                            doc.add_picture(str(img), width=Cm(12))
                            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                            cap = doc.add_paragraph(m.group(1))
                            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                            set_font(cap.runs[0], size=8.5)
                        except Exception:
                            pass

    name = f"weekly-{iso.year}-W{iso.week:02d}" + (f"-{subject}" if subject else "")
    out = out_dir / f"{name}.docx"
    doc.save(str(out))
    print(f"周合订本已生成：{out.name}")
    return True


def tts_zh(text: str, out_path: Path) -> bool:
    """把中文译文 TTS 成 mp3（edge-tts 免费、国内可用）。失败只警告，不影响主流程。"""
    text = text.strip()[:28000]
    if len(text) < 80:
        return False
    try:
        import asyncio
        import edge_tts

        async def run():
            c = edge_tts.Communicate(text, TTS_VOICE)
            await c.save(str(out_path))

        asyncio.run(run())
        return True
    except Exception as e:
        print(f"    TTS 跳过：{type(e).__name__}: {str(e)[:80]}")
        return False


# ----------------------------------------------------------------------------
# 六点五、竞赛风格出题 + 每篇 Word 文档
# ----------------------------------------------------------------------------


QUESTION_SYSTEM_PROMPT = """你是生物/化学竞赛教练，基于文献精读内容出课后练习题。

【真题风格要点】
{style}

对给定文献概要，输出严格 JSON（不要任何解释、不要 markdown 代码块）：
{{
  "questions": [
    {{"type": "单选", "difficulty": "基础", "syllabus": "考纲模块",
      "q": "题干", "options": ["A. ", "B. ", "C. ", "D. "],
      "answer": "B", "explain": "正确项推导过程 + 每个错误项错在哪"}}
  ]
}}

规则：
1. 出 4 道题：2 道单选 + 1 道多选（answer 写全部正确选项字母，如 "ABD"）+ 1 道简答（options 给空数组，answer 给要点文本）。
2. 题干优先取材文献里的术语、机理与结论，模仿上面的真题风格；禁止编造真题出处。
3. 每题标注难度（基础/进阶/竞赛）与考纲模块（参考概要里的主题模块）。
4. 严格输出 JSON。"""


def load_style(subject: str) -> str:
    """读取真题风格库 questions/style-{subject}.md（省赛/联赛/国赛出题要点），缺失返回空串。"""
    p = Path("questions") / f"style-{subject or 'bio'}.md"
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def make_questions(paper: Paper, results, subject: str, topic_name: str,
                   state_dir: Path) -> list | None:
    """基于本篇文献概要出 4 道竞赛风格练习题。

    缓存在 state/qcache/（断点续跑不重复出题）。风格库来自 questions/style-*.md。
    无 API Key 或出题失败返回 None，文档里只影响习题部分，不影响正文。
    """
    ident = re.sub(r"[^\w]", "_", (paper.doi or paper.pmcid or paper.title[:40]).strip())[:60]
    cache = state_dir / "qcache" / f"{ident}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8")).get("questions") or None
        except Exception:
            pass
    if not os.environ.get("ZHIPU_API_KEY", "").strip():
        return None
    secs, terms = [], []
    for sec, _t, res in results:
        if sec and (not secs or secs[-1] != sec):
            secs.append(sec)
        if res:
            for t in res.get("terms", []):
                en = (t.get("en") or "").strip()
                if en:
                    terms.append(f"{en} = {t.get('zh', '')}（{t.get('note', '')}）")
    summary = (f"主题模块：{topic_name}\n标题：{paper.title}\n"
               f"章节：{'、'.join(secs[:12]) or '—'}\n"
               f"核心术语：{'；'.join(terms[:15]) or '—'}")
    res = call_llm(summary, system=QUESTION_SYSTEM_PROMPT.format(style=load_style(subject)))
    qs = res.get("questions") if isinstance(res, dict) else None
    if qs:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"questions": qs}, ensure_ascii=False), encoding="utf-8")
        print(f"    习题：{len(qs)} 道（仿竞赛风格）")
        return qs
    print("    习题生成失败（不影响正文）")
    return None


def _set_docx_font(run, cn: str = "宋体", en: str = "Times New Roman", size=None,
                   color=None, bold=None, italic=None) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    run.font.name = en
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:eastAsia"), cn)
    rFonts.set(qn("w:ascii"), en)
    rFonts.set(qn("w:hAnsi"), en)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    if color is not None:
        run.font.color.rgb = color


def _mark_english(para, text: str, terms: list, words: list) -> None:
    """英文段内标注：专有名词 = 粗体深蓝；高中/拓展生词 = 斜体橙 + [语境中文]。

    长匹配优先（electron transport chain 不会被 transport 抢走）、
    只标首次出现、互不重叠，避免嵌套替换。
    """
    from docx.shared import RGBColor
    c_term, c_word, c_br = (RGBColor(0x0B, 0x5C, 0xAD), RGBColor(0x8A, 0x4B, 0x00),
                            RGBColor(0x80, 0x80, 0x80))
    spans, seen = [], set()
    for kind, items in (("term", terms), ("word", words)):
        for it in items:
            en = (it.get("en") or "").strip()
            low = en.lower()
            if not en or low in seen:
                continue
            try:
                pat = re.compile(r"(?<![A-Za-z])" + re.escape(en) + r"(?![A-Za-z])", re.I)
            except re.error:
                continue
            m = pat.search(text)
            if m:
                seen.add(low)
                spans.append((m.start(), m.end(), kind, it))
    spans.sort(key=lambda s: (-(s[1] - s[0]), s[0]))     # 长匹配优先
    picked, used = [], []
    for st, ed, kind, it in spans:
        if any(st < b and ed > a for a, b in used):
            continue
        used.append((st, ed))
        picked.append((st, ed, kind, it))
    picked.sort(key=lambda s: s[0])
    pos = 0
    for st, ed, kind, it in picked:
        if st > pos:
            _set_docx_font(para.add_run(text[pos:st]), size=10.5)
        if kind == "term":
            _set_docx_font(para.add_run(text[st:ed]), size=10.5, bold=True, color=c_term)
        else:
            _set_docx_font(para.add_run(text[st:ed]), size=10.5, italic=True, color=c_word)
            zh = (it.get("zh") or "").strip()
            if zh:
                _set_docx_font(para.add_run(f" [{zh}]"), size=9.5, color=c_br)
        pos = ed
    if pos < len(text):
        _set_docx_font(para.add_run(text[pos:]), size=10.5)


def build_paper_docx(parts: list, out_path: Path) -> bool:
    """每日精读 Word 文档（一天一份，含当日全部文章）：

    一、英文原文（原文配图；专有名词粗体标蓝，高考/拓展生词斜体标橙并括注语境中文）
    二、中文翻译（另起一页）
    三、课后习题（仿竞赛风格）
    四、答案与解析（另起一页，与题目分开）
    五、高考3500 词汇与拓展词汇表（另起一页，按语境释义，一词多义各义项分行）

    parts: [(paper, results, figure, questions, topic_name), ...]
    figure: (图片路径, 图注) 或 None
    """
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, RGBColor
    except ImportError:
        print("Word 文档跳过（pip install python-docx）")
        return False

    c_dim, c_ans = RGBColor(0x60, 0x60, 0x60), RGBColor(0x0B, 0x5C, 0xAD)

    def heading(d, text, level, size=None):
        h = d.add_heading(text, level=level)
        if h.runs:
            _set_docx_font(h.runs[0], cn="黑体", size=size)
        return h

    def note(d, text, color=c_dim, size=9):
        p = d.add_paragraph()
        _set_docx_font(p.add_run(text), size=size, color=color)
        return p

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = sec.bottom_margin = Cm(2.0)
        sec.left_margin = sec.right_margin = Cm(2.4)

    for pi, (paper, results, figure, questions, topic_name) in enumerate(parts):
        if pi:
            doc.add_page_break()
        heading(doc, paper.title, level=1, size=16)
        meta = doc.add_paragraph()
        _set_docx_font(meta.add_run(
            f"{paper.citation} ｜ 被引 {paper.cited} ｜ DOI: {paper.doi or '—'}"
            f" ｜ 考纲模块：{topic_name}"
            + (" ｜ ⚠️ 本篇由摘要生成" if paper.from_abstract else "")),
            size=9, color=c_dim)

        # ---- 一、英文原文（配图 + 生词标注）----
        heading(doc, "一、英文原文（专有名词加粗标蓝，生词斜体标橙并括注语境中文）",
                level=2, size=13)
        if figure:
            fpath, cap = figure
            try:
                doc.add_picture(str(fpath), width=Cm(12))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                cp = doc.add_paragraph()
                cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
                _set_docx_font(cp.add_run(cap), size=8.5, color=c_dim)
            except Exception:
                pass
        last_sec = None
        for sec, text, res in results:
            terms = res.get("terms", []) if res else []
            words = res.get("words", []) if res else []
            if sec and sec != last_sec:
                heading(doc, sec, level=3, size=11)
                last_sec = sec
            para = doc.add_paragraph()
            if res:
                _mark_english(para, text, terms, words)
            else:
                _set_docx_font(para.add_run(text), size=10.5)

        # ---- 二、中文翻译（另起一页）----
        doc.add_page_break()
        heading(doc, "二、中文翻译", level=2, size=13)
        last_sec = None
        for sec, text, res in results:
            zh = (res or {}).get("zh", "")
            if not zh:
                continue
            if sec and sec != last_sec:
                heading(doc, sec, level=3, size=11)
                last_sec = sec
            para = doc.add_paragraph()
            _set_docx_font(para.add_run(zh), size=10.5)
            if res.get("suspect"):
                note(doc, "⚠️ 本段译文疑似不完整（自动检测），建议对照原文。")

        # ---- 三、课后习题 ----
        doc.add_page_break()
        heading(doc, "三、课后习题（仿竞赛风格）", level=2, size=13)
        if questions:
            for i, q in enumerate(questions, 1):
                note(doc, f"第 {i} 题 ｜ {q.get('type', '单选')} ｜ "
                          f"难度：{q.get('difficulty', '')} ｜ 考纲：{q.get('syllabus', '')}")
                qp = doc.add_paragraph()
                _set_docx_font(qp.add_run(str(q.get("q", ""))), size=10.5, bold=True)
                for opt in q.get("options") or []:
                    op = doc.add_paragraph()
                    op.paragraph_format.left_indent = Cm(0.6)
                    _set_docx_font(op.add_run(str(opt)), size=10.5)
        else:
            note(doc, "（习题未生成：配置 ZHIPU_API_KEY 后重跑同一天即可自动补上）")

        # ---- 四、答案与解析（与题目分开，另起一页）----
        doc.add_page_break()
        heading(doc, "四、答案与解析", level=2, size=13)
        if questions:
            for i, q in enumerate(questions, 1):
                ap = doc.add_paragraph()
                _set_docx_font(ap.add_run(f"第 {i} 题答案：{q.get('answer', '')}"),
                               size=10.5, bold=True, color=c_ans)
                ep = doc.add_paragraph()
                _set_docx_font(ep.add_run(str(q.get("explain", ""))), size=10)

        # ---- 五、高考3500 词汇与拓展词汇表（另起一页）----
        doc.add_page_break()
        heading(doc, "五、高考3500 词汇与拓展词汇（语境释义）", level=2, size=13)
        seen_t, seen_w = set(), set()
        term_rows, word_rows = [], []
        for _sec, _text, res in results:
            if not res:
                continue
            for t in res.get("terms", []):
                en = (t.get("en") or "").strip()
                key = (en.lower(), (t.get("zh") or "").strip())
                if en and key not in seen_t:
                    seen_t.add(key)
                    term_rows.append([en, t.get("zh", ""), t.get("note", ""),
                                      t.get("syllabus", "通用") or "通用"])
            for w in res.get("words", []):
                en = (w.get("en") or "").strip()
                zh = (w.get("zh") or "").strip()
                key = (en.lower(), zh)
                if en and zh and key not in seen_w:
                    seen_w.add(key)
                    cat = "高考3500" if (GAO_KAO_WORDS and en.lower() in GAO_KAO_WORDS) else "拓展词"
                    word_rows.append([en, w.get("pos", ""), zh, w.get("example", ""), cat])
        if term_rows:
            heading(doc, "术语速查", level=3, size=11)
            tbl = doc.add_table(rows=1, cols=4)
            tbl.style = "Table Grid"
            for j, htxt in enumerate(["术语", "中文", "说明", "考纲"]):
                _set_docx_font(tbl.rows[0].cells[j].paragraphs[0].add_run(htxt),
                               size=9.5, bold=True)
            for row in term_rows[:40]:
                cells = tbl.add_row().cells
                for j, val in enumerate(row):
                    _set_docx_font(cells[j].paragraphs[0].add_run(str(val)), size=9)
        if word_rows:
            heading(doc, "词汇表（一词多义按语境分行）", level=3, size=11)
            tbl = doc.add_table(rows=1, cols=5)
            tbl.style = "Table Grid"
            for j, htxt in enumerate(["词汇", "词性", "本语境释义", "原文例句", "词表"]):
                _set_docx_font(tbl.rows[0].cells[j].paragraphs[0].add_run(htxt),
                               size=9.5, bold=True)
            for row in word_rows[:60]:
                cells = tbl.add_row().cells
                for j, val in enumerate(row):
                    _set_docx_font(cells[j].paragraphs[0].add_run(str(val)), size=9)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    print(f"Word 文档已生成：{out_path.name}")
    return True


# ----------------------------------------------------------------------------
# 七、主流程
# ----------------------------------------------------------------------------


def load_topics(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("topics", [])


def load_dotenv(path: str = ".env") -> None:
    """读取同目录下的 .env，把里面的 KEY=VALUE 注入环境变量。

    不依赖 python-dotenv，手写解析即可。
    注意：Windows 上用记事本保存 .env 很容易变成 .env.txt，这里一并兜住。
    """
    for name in (path, path + ".txt"):
        p = Path(name)
        if not p.exists():
            continue
        try:
            for raw in p.read_text(encoding="utf-8-sig").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and not os.environ.get(k):
                    os.environ[k] = v
            return
        except Exception as e:
            print(f"读取 {name} 失败：{e}")


def main() -> None:
    load_dotenv()
    global GLOSSARY_BLOCK, MODEL, GAO_KAO_WORDS
    MODEL = os.environ.get("LLM_MODEL", MODEL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--topics", default="topics.yml")
    ap.add_argument("--dry-run", action="store_true", help="只跑检索+解析，不调模型")
    ap.add_argument("--only", type=int, default=None, help="只跑第 N 个主题（从 0 开始）")
    ap.add_argument("--topic", default=None, help='按主题名模糊匹配，如 --topic "糖酵解"')
    ap.add_argument("--subject", default=None, help="按学科过滤：bio / chem（对应 topics.yml 的 subject 字段）")
    ap.add_argument("--all", action="store_true", help="不做每日轮转，把该学科所有主题都跑一遍")
    ap.add_argument("--max-papers", type=int, default=2)
    ap.add_argument("--out", default="docs")
    ap.add_argument("--terms", default="terms")
    ap.add_argument("--fresh", action="store_true", help="清空逐段翻译缓存，全部重翻")
    ap.add_argument("--weekly", action="store_true", help="强制生成本周复盘页")
    ap.add_argument("--no-tts", action="store_true", help="不生成语音朗读 mp3")
    args = ap.parse_args()

    GLOSSARY_BLOCK = load_glossary()
    if GLOSSARY_BLOCK:
        print(f"已加载自定义术语表（{GLOSSARY_BLOCK.count(chr(10))-1} 条，将用于一致性纠偏）")
    GAO_KAO_WORDS = load_gaokao_words()

    topics = load_topics(Path(args.topics))
    if args.subject:
        topics = [t for t in topics if (t.get("subject") or "").lower() == args.subject.lower()]
        if not topics:
            sys.exit(f"topics.yml 里没有 subject={args.subject} 的条目")
    if args.topic:
        matched = [t for t in topics if args.topic.lower() in str(t.get("name") or "").lower()]
        if not matched:
            names = "、".join(str(t.get("name")) for t in topics)
            sys.exit(f"没有匹配「{args.topic}」的主题。可用：{names}")
        topics = matched
        print(f"指定主题：{topics[0].get('name')}")
    elif args.only is not None:
        if not 0 <= args.only < len(topics):
            sys.exit(f"--only {args.only} 超出范围：共 {len(topics)} 个主题（0 ~ {len(topics)-1}）")
        topics = [topics[args.only]]
    elif not args.all and len(topics) > 1:
        # 每日轮值：按年内第几天取模，每天自动换一个方向，轮完一圈再循环
        pick = datetime.now().toordinal() % len(topics)
        topics = [topics[pick]]
        print(f"今日轮值主题：{topics[0].get('name')}")

    now = datetime.now().strftime("%Y-%m-%d")
    month = now[:7]
    prefix = f"{args.subject}-{now}" if args.subject else now
    state_dir = Path("state")
    state_dir.mkdir(exist_ok=True)
    if args.fresh:
        shutil.rmtree(state_dir / "segcache", ignore_errors=True)
        print("已清空逐段翻译缓存（--fresh）")

    # 单日产物进 archive/{月份}/，聚合页留 docs/ 根
    root_out = Path(args.out)
    root_out.mkdir(parents=True, exist_ok=True)
    rel_dir = f"archive/{month}"
    out_dir = root_out / rel_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    subj_cn = "生物" if (args.subject or "") == "bio" else (
              "化学" if (args.subject or "") == "chem" else "精读")
    md_all = [f"# 每日精读（{subj_cn}）｜ {now}", ""]
    all_rows: list[list[str]] = []
    anki_items: list[tuple[str, dict]] = []
    syllabus_counter: Counter = Counter()
    master_items: list[tuple[str, str, str, str]] = []
    zh_audio_parts: list[str] = []
    docx_parts: list = []       # (paper, results, figure, questions, topic_name) → 每日 Word
    used_papers = 0
    first_paper_title = ""   # 索引用：md_all 里存的是整篇多行字符串块，不能从中抽标题（会吞全文）

    for i, t in enumerate(topics):
        topic_name = str(t.get("name") or f"topic{i}")
        print(f"\n[{i+1}/{len(topics)}] {topic_name}  ← {t.get('query')}")
        papers = search_papers(t["query"], t.get("provider") or t.get("type") or "review",
                               t.get("max", args.max_papers))
        if not papers:
            print("  没搜到，跳过")
            continue

        # 去重：优先选没用过的；全部用过则取未被最近 30 天用过的，实在没有就用第一个
        seen_path = state_dir / f"seen-{args.subject or 'all'}.json"
        try:
            seen = set(json.load(open(seen_path, encoding="utf-8")))
        except Exception:
            seen = set()
        fresh = [p for p in papers if p.title not in seen]
        if fresh:
            papers = fresh
        else:
            print("    （本主题近期文章都读过了，从候选里挑最新的）")
            papers = papers[:1]
        seen |= {p.title for p in papers}
        seen = sorted(seen)[-500:]           # 只留最近 500 条，防止无限膨胀
        if not args.dry_run:                 # dry-run 不写已读记录，否则正式跑会跳过这些论文
            json.dump(seen, open(seen_path, "w", encoding="utf-8"), ensure_ascii=False)
        series_hist = load_series(state_dir, topic_name)
        series_line = build_series_line(series_hist, topic_name)
        if series_line:
            print(f"    系列阅读：{series_line[:60]}...")

        for p in papers:
            print(f"  · {p.title[:70]}... (被引 {p.cited})")
            if not first_paper_title:
                first_paper_title = p.title
            got = fetch_fulltext(p)
            print(f"    全文：{'✅ ' + str(len(p.sections)) + ' 段' if got else '❌ 降级用摘要'}"
                  + (f"，发现插图 {len(p.figures)} 张" if p.figures else ""))
            if not got:
                if p.abstract:
                    p.sections = [(t.get("name", "Summary"), s) for s in split_long(p.abstract, 900)]
                    p.from_abstract = True
                    print("    ⚠️ 摘要降级：页面会标注\"本篇基于摘要\"")
                else:
                    print("    摘要也没有，跳过")
                    continue

            # 全文段落常超过 1000 字符，统一切到 900 以内：模型更稳、限流更少
            p.sections = [
                (sec, chunk) for sec, txt in p.sections for chunk in split_long(txt, 900)
            ]

            # ---- 插图：下载候选图 -> VLM 选最合适的机制示意图（失败自动降级为无图）----
            figure = None
            if not args.dry_run and p.figures:
                cands = []
                for fid, cap, href in p.figures[:4]:
                    dl = download_figure(p, href)
                    if dl:
                        cands.append((f"{fid}{dl[1]}", cap, dl[0]))
                if cands:
                    idx = vlm_pick_figure(cands) if len(cands) > 1 else 0
                    fname, cap, data = cands[idx]
                    (out_dir / "img").mkdir(exist_ok=True)
                    (out_dir / "img" / fname).write_bytes(data)
                    figure = (fname, cap)
                    print(f"    插图：{fname}（候选 {len(cands)} 张）")
                else:
                    print("    插图：下载失败，本篇无图（不影响正文）")

            results = []
            for j, (sec, text) in enumerate(p.sections):
                if args.dry_run:
                    results.append((sec, text, None))
                    continue
                # 断点续跑：翻译过的段直接读缓存，中途挂了重跑只补剩下的段
                cp = seg_cache_path(p, j, text, state_dir)
                res = None
                if cp.exists():
                    try:
                        res = json.loads(cp.read_text(encoding="utf-8"))
                    except Exception:
                        res = None
                if res is None:
                    print(f"    翻译 {j+1}/{len(p.sections)} ...", end="\r")
                    res = call_llm(text)
                    if res:
                        res = fix_terms(res)
                        # 漏译检测：密度过低重试一次，仍低则标 suspect（文档里提示对照原文）
                        if not translation_ok(text, res.get("zh", "")) and zh_density(text, res.get("zh", "")) < 0.5:
                            print("\n    ⚠️ 疑似漏译，重试一次...")
                            res2 = fix_terms(call_llm(text))
                            if res2 and translation_ok(text, res2.get("zh", "")):
                                res = res2
                            else:
                                res["suspect"] = True
                        cp.parent.mkdir(parents=True, exist_ok=True)
                        cp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
                    time.sleep(1.5)  # 温柔限速，避免触发免费额度风控
                results.append((sec, text, res))
            print(" " * 40, end="\r")

            md, rows, syl_list = build_paper_md(p, results, series_line=series_line, figure=figure)
            md_all.append(md)
            md_all.append("---\n")
            all_rows += rows
            syllabus_counter.update(syl_list)
            used_papers += 1

            for _, _, res in results:
                if not res:
                    continue
                for tt in res.get("terms", []):
                    anki_items.append(("term", tt))
                    master_items.append((tt.get("en", ""), tt.get("zh", ""),
                                         tt.get("note", ""), tt.get("syllabus", "通用")))
                for ww in res.get("words", []):
                    anki_items.append(("word", ww))
                zh_audio_parts.append(res.get("zh", ""))
            series_top = [tt.get("en", "") for _, _, res in results if res
                          for tt in res.get("terms", [])][:3]
            questions = None
            fig = (str(out_dir / "img" / figure[0]), figure[1]) if figure else None
            if not args.dry_run:
                # ---- 竞赛风格习题（缓存续跑）+ 收集 Word 组装材料 ----
                questions = make_questions(p, results, (args.subject or "all"),
                                           topic_name, state_dir)
                record_series(state_dir, topic_name, now, p.title, series_top)
            docx_parts.append((p, results, fig, questions, topic_name))

    if used_papers == 0:
        print("\n没有产出新精读，跳过后续步骤")
        return

    # ---- 写单日产物（md / html）----
    md_text = "\n".join(md_all)
    page_title = f"每日精读 · {args.subject or 'bio-chem'} · {now}"
    (out_dir / f"{prefix}.md").write_text(md_text, encoding="utf-8")
    (out_dir / f"{prefix}.html").write_text(
        md_to_html(md_text.splitlines(), page_title), encoding="utf-8"
    )

    # ---- 语音朗读（全部译文串读）----
    audio_rel = ""
    if not args.dry_run and not args.no_tts and zh_audio_parts:
        zh_text = "。".join(zh_audio_parts)
        mp3 = out_dir / f"{prefix}-audio.mp3"
        if tts_zh(zh_text, mp3):
            minutes = max(1, round(len(zh_text) / 250))
            audio_rel = f"{rel_dir}/{prefix}-audio.mp3"
            print(f"语音朗读已生成：{mp3.name}（约 {minutes} 分钟）")
            audio_line = f"> 🎧 语音朗读：[点这里听]({audio_rel})（约 {minutes} 分钟）"
            md_text = md_text.replace("\n---\n", f"\n{audio_line}\n---\n", 1)
            (out_dir / f"{prefix}.md").write_text(md_text, encoding="utf-8")
            (out_dir / f"{prefix}.html").write_text(
                md_to_html(md_text.splitlines(), page_title), encoding="utf-8"
            )

    # ---- 每日 Word 文档（英文标注原文 → 中文翻译 → 习题 → 答案 → 词汇表）----
    docx_rel = ""
    if not args.dry_run and docx_parts:
        if build_paper_docx(docx_parts, out_dir / f"{prefix}.docx"):
            docx_rel = f"{rel_dir}/{prefix}.docx"

    # ---- 索引（posts.json / index.html）：dry-run 只出预览页，不动聚合产物 ----
    if not args.dry_run:
        import html as _html
        posts_path = root_out / "posts.json"
        try:
            posts = json.load(open(posts_path, encoding="utf-8"))
        except Exception:
            posts = []
        # 同一天同一学科重跑：覆盖旧条目而不是追加，避免索引出现重复文章
        subj_key = args.subject or "all"
        posts = [p for p in posts
                 if not (p.get("date") == now and p.get("subject") == subj_key)]
        posts.append({
            "date": now,
            "subject": subj_key,
            "topic": str(topics[0].get("name") or ""),
            "title": first_paper_title or f"{args.subject or 'reading'} {now}",
            "file": f"{rel_dir}/{prefix}.html",
            "md": f"{rel_dir}/{prefix}.md",
            "docx": docx_rel,
            "audio": audio_rel,
            "terms": len(all_rows),
        })
        posts = sorted(posts, key=lambda x: x["date"], reverse=True)[:400]
        json.dump(posts, open(posts_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

        badges = {"bio": "🧬 生物", "chem": "⚗️ 化学"}
        cards = []
        for it in posts:
            badge = badges.get(it.get("subject"), "📄 精读")
            audio = (f'<a href="{_html.escape(str(it["audio"]))}">🎧 听朗读</a>'
                     if it.get("audio") else "")
            md_link = (f'· <a href="{_html.escape(str(it.get("md")))}" download>Markdown</a>'
                       if it.get("md") else "")
            word_link = (f'· <a href="{_html.escape(str(it.get("docx")))}" download>Word</a>'
                         if it.get("docx") else "")
            cards.append(
                f'<li><div class="top"><span class="b">{badge}</span>'
                f'<span class="tp">{_html.escape(str(it.get("topic") or ""))}</span>'
                f'<span class="d">{_html.escape(str(it.get("date") or ""))}</span></div>'
                f'<a class="ti" href="{_html.escape(str(it.get("file") or ""))}">'
                f'{_html.escape(str(it.get("title") or "")[:80])}</a>'
                f'<div class="m">{it.get("terms", 0)} 张卡片 ｜ {audio} {md_link} {word_link}</div></li>'
            )
        n_terms = sum(p.get("terms", 0) for p in posts)
        n_audio = sum(1 for p in posts if p.get("audio"))
        index = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>每日精读 · 文章列表</title><style>
:root{{--fg:#1f2328;--dim:#656d76;--line:#e5e7eb;--bg:#fbfaf8}}
*{{box-sizing:border-box}}
body{{margin:0;padding:24px 14px 60px;background:var(--bg);color:var(--fg);
font:16px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:760px;margin:0 auto}}
h1{{font-size:22px;margin:0 0 4px}}
.sub{{color:var(--dim);font-size:14px;margin:0 0 14px}}
.sub a{{color:#0d6efd;text-decoration:none;margin-right:10px}}
.stats{{display:flex;gap:10px;margin:0 0 18px}}
.stats div{{flex:1;background:#fff;border:1px solid var(--line);border-radius:10px;
padding:10px 12px;text-align:center}}
.stats b{{font-size:20px;display:block}}
.stats span{{font-size:12px;color:var(--dim)}}
ul{{list-style:none;padding:0;margin:0}}
li{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}}
.top{{display:flex;align-items:center;gap:8px;font-size:12.5px;color:var(--dim);margin-bottom:4px}}
.b{{background:#eef4ff;border-radius:99px;padding:1px 8px;color:#0b5cad}}
.tp{{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.ti{{display:block;color:var(--fg);text-decoration:none;font-weight:600;font-size:15px;line-height:1.5}}
.ti:hover{{color:#0d6efd}}
.m{{font-size:12.5px;color:var(--dim);margin-top:6px}}
.m a{{color:#0d6efd;text-decoration:none;margin-right:8px}}
</style></head><body>
<h1>每日精读 · 文章列表</h1>
<p class="sub">每天自动精读一篇生物 + 一篇化学。<a href="coverage.md">考纲覆盖地图</a>
<a href="terms-master.md">累积术语册</a><a href="anki-extra.tsv" download>Anki 生词卡</a></p>
<div class="stats">
<div><b>{len(posts)}</b><span>文章</span></div>
<div><b>{n_terms}</b><span>术语/词汇卡</span></div>
<div><b>{n_audio}</b><span>语音朗读</span></div>
</div>
<ul>{''.join(cards)}</ul>
</body></html>"""
        (root_out / "index.html").write_text(index, encoding="utf-8")

        # ---- 单日卡片 CSV ----
        terms_dir = Path(args.terms) / month
        terms_dir.mkdir(parents=True, exist_ok=True)
        with open(terms_dir / f"terms-{prefix}.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["术语", "中文", "解释/例句", "出处", "考纲"])
            w.writerows(all_rows)

    # ---- 学习闭环（dry-run 不写）----
    if not args.dry_run:
        n = append_anki(anki_items, args.subject, root_out / "anki-extra.tsv")
        print(f"Anki 累积：新增 {n} 张（docs/anki-extra.tsv）")
        update_terms_master(master_items, state_dir, root_out, now)
        update_coverage(syllabus_counter, state_dir, root_out, now)

    # ---- 每周复盘：周日自动跑（或 --weekly 强制）----
    if not args.dry_run and (args.weekly or datetime.strptime(now, "%Y-%m-%d").weekday() == 6):
        build_weekly(root_out, now, args.subject)
        build_weekly_docx(root_out, now, args.subject)   # 可打印 docx 合订本

    # ---- token 用量（免费额度监控，dry-run 也记录检索消耗外的不算）----
    if not args.dry_run:
        save_usage(state_dir, now)

    print(f"\n完成：{out_dir / (prefix + '.html')} ｜ {len(all_rows)} 张卡片")


if __name__ == "__main__":
    main()
