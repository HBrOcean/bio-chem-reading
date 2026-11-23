#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""docx → Markdown 转换器（针对本项目生成的文档定制）。

只处理这套文档实际用到的结构：标题 / 正文 / 代码块 / 列表 / 表格 / 提示框。
pandoc 对自定义的 "Source Code" 样式识别不稳定，所以自己写。
"""
import re
import sys

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph


def iter_blocks(doc):
    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def runs_md(p) -> str:
    """把段落里的 run 转成行内 Markdown（保留加粗/斜体/颜色语义）。"""
    out = []
    for r in p.runs:
        t = r.text
        if not t:
            continue
        # 转义 Markdown 特殊字符（保留中文标点）
        t = t.replace("\\", "\\\\")
        bold = r.font.bold is True
        italic = r.font.italic is True
        if bold and italic:
            t = f"***{t}***"
        elif bold:
            t = f"**{t}**"
        elif italic:
            t = f"*{t}*"
        out.append(t)
    return "".join(out)


def clean(s: str) -> str:
    s = s.replace("\u3000", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def para_md(p) -> str:
    style = p.style.name if p.style is not None else "Normal"
    text = runs_md(p)
    if style.startswith("Heading"):
        tail = style.split()[-1]
        level = int(tail) if tail.isdigit() else 1
        return "#" * level + " " + clean(text)
    if style == "List Bullet":
        return "- " + clean(text)
    if style == "List Number":
        return "1. " + clean(text)
    return clean(text)


def table_md(t) -> str:
    rows = []
    for row in t.rows:
        cells = []
        for c in row.cells:
            v = " ".join(clean(x.text) for x in c.paragraphs if x.text.strip())
            cells.append(v.replace("|", "\\|"))
        rows.append(cells)
    if not rows:
        return ""
    ncol = max(len(r) for r in rows)
    if ncol == 1:
        # 单列表格 = 提示框 → 引用块
        body = "\n>\n> ".join(r[0] for r in rows if r[0])
        return "> " + body
    for r in rows:
        r += [""] * (ncol - len(r))
    head = "| " + " | ".join(rows[0]) + " |"
    sep = "|" + "|".join([" --- "] * ncol) + "|"
    body = ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join([head, sep] + body)


def convert(src: str, dst: str, title: str | None = None) -> None:
    doc = Document(src)
    out: list[str] = []
    if title:
        out += [title, ""]

    code_buf: list[str] = []

    def flush_code():
        nonlocal code_buf
        if code_buf:
            out.append("```")
            out.extend(code_buf)
            out.append("```")
            out.append("")
            code_buf = []

    for blk in iter_blocks(doc):
        if isinstance(blk, Paragraph):
            if blk.style is not None and blk.style.name == "Source Code":
                code_buf.append(blk.text.rstrip())
                continue
            flush_code()
            md = para_md(blk)
            if md:
                out.append(md)
                out.append("")
        else:
            flush_code()
            md = table_md(blk)
            if md:
                out.append(md)
                out.append("")
    flush_code()

    # 压缩多余空行
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    open(dst, "w", encoding="utf-8").write(text)
    print(f"{dst} | {len(text)} 字符 | 代码块 {text.count('```') // 2} 个 | 表格 {text.count('| --- ')} 个")


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
