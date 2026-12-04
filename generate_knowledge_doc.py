"""Generate comprehensive knowledge guide Word document from markdown source."""

import os
import re
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn


def set_run_font(run, name_ascii="Consolas", name_east_asia="微软雅黑", size=None):
    """Set font for a run with proper CJK support."""
    run.font.name = name_ascii
    rpr = run._element.get_or_add_rPr()
    ea = rpr.find(qn("w:rFonts"))
    if ea is None:
        ea = run._element.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, ea)
    ea.set(qn("w:eastAsia"), name_east_asia)
    if size:
        run.font.size = Pt(size)


def add_code_block(doc, code_text):
    """Add a formatted code block to the document."""
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.3)
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(4)
    # Add shading via XML
    shd = p._element.makeelement(qn("w:shd"), {
        qn("w:val"): "clear",
        qn("w:color"): "auto",
        qn("w:fill"): "F5F5F5",
    })
    p._element.get_or_add_pPr().append(shd)
    
    run = p.add_run(code_text)
    set_run_font(run, "Consolas", "Consolas", 9)
    run.font.color.rgb = RGBColor(0x33, 0x33, 0x33)


def add_table_from_rows(doc, header, rows):
    """Add a formatted table."""
    ncols = len(header)
    if ncols == 0:
        return
    # Filter rows to match header column count
    valid_rows = [r[:ncols] for r in rows if len(r) >= ncols]
    if not valid_rows:
        valid_rows = [[r[ci] if ci < len(r) else "" for ci in range(ncols)] for r in rows]
    table = doc.add_table(rows=1 + len(valid_rows), cols=ncols)
    table.style = "Light Grid Accent 1"
    
    # Header row
    for i, h in enumerate(header):
        cell = table.rows[0].cells[i]
        cell.text = ""
        run = cell.paragraphs[0].add_run(h)
        run.bold = True
        set_run_font(run, "Calibri", "微软雅黑", 10)
    
    # Data rows
    for ri, row in enumerate(valid_rows):
        for ci in range(ncols):
            val = row[ci] if ci < len(row) else ""
            cell = table.rows[ri + 1].cells[ci]
            cell.text = ""
            run = cell.paragraphs[0].add_run(str(val))
            set_run_font(run, "Calibri", "微软雅黑", 9)


def parse_and_build(md_path, docx_path):
    """Parse markdown and build Word document."""
    with open(md_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    
    doc = Document()
    
    # Set default font
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)
    style._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    
    # Configure heading styles
    for level in range(1, 5):
        hs = doc.styles[f"Heading {level}"]
        hs.font.name = "Calibri"
        hs._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        hs.font.color.rgb = RGBColor(0x1A, 0x47, 0x8A)
    
    in_code_block = False
    code_buffer = []
    in_table = False
    table_header = []
    table_rows = []
    
    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\n")
        
        # Code block toggle
        if line.strip().startswith("```"):
            if in_code_block:
                # End code block - flush
                add_code_block(doc, "\n".join(code_buffer))
                code_buffer = []
                in_code_block = False
            else:
                # Flush any pending table
                if in_table and table_header:
                    add_table_from_rows(doc, table_header, table_rows)
                    in_table = False
                    table_header = []
                    table_rows = []
                in_code_block = True
            i += 1
            continue
        
        if in_code_block:
            code_buffer.append(line)
            i += 1
            continue
        
        # Table detection
        if "|" in line and line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            # Check if separator row
            if all(re.match(r"^[-:]+$", c) for c in cells):
                i += 1
                continue
            if not in_table:
                in_table = True
                table_header = cells
            else:
                table_rows.append(cells)
            i += 1
            continue
        else:
            if in_table and table_header:
                add_table_from_rows(doc, table_header, table_rows)
                in_table = False
                table_header = []
                table_rows = []
        
        # Skip horizontal rules
        if line.strip() == "---":
            i += 1
            continue
        
        # Headings
        heading_match = re.match(r"^(#{1,4})\s+(.*)", line)
        if heading_match:
            level = len(heading_match.group(1))
            text = heading_match.group(2).strip()
            # Remove markdown links/bold from heading
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
            p = doc.add_heading(text, level=min(level, 4))
            i += 1
            continue
        
        # Blockquote
        if line.strip().startswith(">"):
            text = re.sub(r"^>\s*", "", line.strip())
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
            text = re.sub(r"`([^`]+)`", r"\1", text)
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.3)
            run = p.add_run(text)
            set_run_font(run, "Calibri", "微软雅黑", 10)
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            run.italic = True
            i += 1
            continue
        
        # List items
        list_match = re.match(r"^(\s*)[-*]\s+(.*)", line)
        if list_match:
            indent_level = len(list_match.group(1)) // 2
            text = list_match.group(2)
            # Clean markdown formatting
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
            text = re.sub(r"`([^`]+)`", r"\1", text)
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.left_indent = Inches(0.3 + indent_level * 0.2)
            p.clear()
            run = p.add_run(text)
            set_run_font(run, "Calibri", "微软雅黑", 10)
            i += 1
            continue
        
        # Numbered list
        num_match = re.match(r"^(\s*)\d+\.\s+(.*)", line)
        if num_match:
            text = num_match.group(2)
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
            text = re.sub(r"`([^`]+)`", r"\1", text)
            p = doc.add_paragraph(style="List Number")
            p.clear()
            run = p.add_run(text)
            set_run_font(run, "Calibri", "微软雅黑", 10)
            i += 1
            continue
        
        # Regular paragraph
        text = line.strip()
        if text:
            # Clean inline formatting
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
            text = re.sub(r"`([^`]+)`", r"\1", text)
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
            p = doc.add_paragraph(text)
            set_run_font(p.runs[0] if p.runs else p.add_run(""), "Calibri", "微软雅黑", 10.5)
        
        i += 1
    
    # Flush remaining table
    if in_table and table_header:
        add_table_from_rows(doc, table_header, table_rows)
    
    doc.save(docx_path)
    print(f"Saved: {docx_path}")


if __name__ == "__main__":
    base = os.path.dirname(os.path.abspath(__file__))
    md_path = os.path.join(base, "knowledge_guide.md")
    docx_path = os.path.join(base, "knowledge_guide.docx")
    parse_and_build(md_path, docx_path)
