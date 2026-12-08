"""Render ResumeDoc / CoverLetter to DOCX and PDF (pure Python, no Word needed)."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from fpdf import FPDF

from .config import page_size
from .models import CoverLetter, DocEntry, ResumeDoc

ACCENT = (31, 78, 121)


# ======================= DOCX =======================
def _docx_base() -> Document:
    doc = Document()
    sec = doc.sections[0]
    if page_size() == "A4":
        sec.page_width, sec.page_height = Inches(8.27), Inches(11.69)
    else:
        sec.page_width, sec.page_height = Inches(8.5), Inches(11)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Inches(0.7))
    sec.top_margin = sec.bottom_margin = Inches(0.6)
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(10.5)
    st.paragraph_format.space_after = Pt(2)
    return doc


def _rule(paragraph):
    pPr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", "1F4E79")):
        bottom.set(qn(k), v)
    bdr.append(bottom)
    pPr.append(bdr)


def _heading(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    r = p.add_run(text.upper())
    r.bold, r.font.size, r.font.color.rgb = True, Pt(11), RGBColor(*ACCENT)
    _rule(p)


def _header(doc, name, contact):
    p = doc.add_paragraph()
    p.alignment = 1
    r = p.add_run(name)
    r.bold, r.font.size = True, Pt(20)
    if contact:
        c = doc.add_paragraph(" | ".join(contact))
        c.alignment = 1
        c.runs[0].font.size = Pt(9.5)


def _entry_docx(doc, e: DocEntry, width):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT)
    p.add_run(e.heading).bold = True
    if e.subheading:
        p.add_run(f", {e.subheading}")
    if e.dates:
        p.add_run(f"\t{e.dates}").italic = True
    if e.location:
        lp = doc.add_paragraph(e.location)
        lp.runs[0].italic, lp.runs[0].font.size = True, Pt(9.5)
    for b in e.bullets:
        bp = doc.add_paragraph(b.text, style="List Bullet")
        bp.paragraph_format.space_after = Pt(1)


def resume_docx(r: ResumeDoc, path: Path) -> Path:
    doc = _docx_base()
    sec = doc.sections[0]
    width = sec.page_width - sec.left_margin - sec.right_margin
    _header(doc, r.name, r.contact)
    if r.headline:
        h = doc.add_paragraph()
        h.alignment = 1
        hr = h.add_run(r.headline)
        hr.bold, hr.font.color.rgb = True, RGBColor(*ACCENT)
    if r.summary:
        _heading(doc, "Summary")
        doc.add_paragraph(r.summary)
    if r.skills:
        _heading(doc, "Skills")
        doc.add_paragraph(" | ".join(r.skills))
    for title, items in (("Experience", r.experience), ("Projects", r.projects), ("Education", r.education)):
        if items:
            _heading(doc, title)
            for e in items:
                _entry_docx(doc, e, width)
    if r.certifications:
        _heading(doc, "Certifications")
        for c in r.certifications:
            doc.add_paragraph(c, style="List Bullet")
    doc.save(path)
    return path


def letter_docx(letter: CoverLetter, r: ResumeDoc, company: str, path: Path) -> Path:
    doc = _docx_base()
    _header(doc, r.name, r.contact)
    doc.add_paragraph()
    doc.add_paragraph(date.today().strftime("%B %d, %Y"))
    doc.add_paragraph(f"{company}")
    doc.add_paragraph()
    doc.add_paragraph(letter.greeting)
    for para in letter.paragraphs:
        p = doc.add_paragraph(para)
        p.paragraph_format.space_after = Pt(8)
    doc.add_paragraph(letter.closing)
    doc.add_paragraph(r.name)
    doc.save(path)
    return path


# ======================= PDF =======================
FONT_CANDIDATES = [
    ("C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf", "C:/Windows/Fonts/calibrii.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/ariali.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf", "/Library/Fonts/Arial Italic.ttf"),
]


class _PDF(FPDF):
    def __init__(self):
        super().__init__(format=page_size())
        self.set_margins(18, 15, 18)
        self.set_auto_page_break(True, 15)
        self.unicode = False
        for reg, bold, ital in FONT_CANDIDATES:
            if all(Path(p).exists() for p in (reg, bold, ital)):
                self.add_font("Body", "", reg)
                self.add_font("Body", "B", bold)
                self.add_font("Body", "I", ital)
                self.unicode = True
                break
        self.fam = "Body" if self.unicode else "Helvetica"
        self.add_page()

    def t(self, s: str) -> str:
        if self.unicode:
            return s
        rep = {"\u2013": "-", "\u2014": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2022": "-"}
        for k, v in rep.items():
            s = s.replace(k, v)
        return s.encode("latin-1", "replace").decode("latin-1")

    def font(self, style="", size=10.5, color=(0, 0, 0)):
        self.set_font(self.fam, style, size)
        self.set_text_color(*color)

    def line_text(self, text, h=5, align="L"):
        self.multi_cell(0, h, self.t(text), align=align, new_x="LMARGIN", new_y="NEXT")

    def header_block(self, name, contact):
        self.font("B", 20)
        self.line_text(name, 9, "C")
        if contact:
            self.font("", 9.5)
            self.line_text(" | ".join(contact), 5, "C")

    def section(self, title):
        self.ln(2.5)
        self.font("B", 11, ACCENT)
        self.cell(0, 6, self.t(title.upper()), new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*ACCENT)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(1.5)
        self.font()

    def bullet(self, text):
        self.set_x(self.l_margin + 2)
        self.cell(4, 5, "\u2022" if self.unicode else "-")
        self.multi_cell(0, 5, self.t(text), new_x="LMARGIN", new_y="NEXT")
        self.ln(0.4)

    def entry(self, e: DocEntry):
        self.ln(1)
        self.font("I", 10)
        dw = self.get_string_width(self.t(e.dates)) + 2 if e.dates else 0
        self.font("B", 10.5)
        left = e.heading + (f", {e.subheading}" if e.subheading else "")
        self.cell(self.epw - dw, 5.5, self.t(left))
        self.font("I", 10)
        self.cell(0, 5.5, self.t(e.dates), align="R", new_x="LMARGIN", new_y="NEXT")
        if e.location:
            self.font("I", 9.5, (90, 90, 90))
            self.line_text(e.location, 4.5)
        self.font()
        for b in e.bullets:
            self.bullet(b.text)


def resume_pdf(r: ResumeDoc, path: Path) -> Path:
    pdf = _PDF()
    pdf.header_block(r.name, r.contact)
    if r.headline:
        pdf.font("B", 11.5, ACCENT)
        pdf.line_text(r.headline, 6, "C")
    pdf.font()
    if r.summary:
        pdf.section("Summary")
        pdf.line_text(r.summary)
    if r.skills:
        pdf.section("Skills")
        pdf.line_text(" | ".join(r.skills))
    for title, items in (("Experience", r.experience), ("Projects", r.projects), ("Education", r.education)):
        if items:
            pdf.section(title)
            for e in items:
                pdf.entry(e)
    if r.certifications:
        pdf.section("Certifications")
        for c in r.certifications:
            pdf.bullet(c)
    pdf.output(str(path))
    return path


def letter_pdf(letter: CoverLetter, r: ResumeDoc, company: str, path: Path) -> Path:
    pdf = _PDF()
    pdf.set_margins(25, 20, 25)
    pdf.set_x(25)
    pdf.header_block(r.name, r.contact)
    pdf.ln(8)
    pdf.font("", 11)
    pdf.line_text(date.today().strftime("%B %d, %Y"), 6)
    pdf.line_text(company, 6)
    pdf.ln(5)
    pdf.line_text(letter.greeting, 6)
    pdf.ln(2)
    for para in letter.paragraphs:
        pdf.line_text(para, 5.6)
        pdf.ln(3)
    pdf.line_text(letter.closing, 6)
    pdf.line_text(r.name, 6)
    pdf.output(str(path))
    return path


def export_all(folder: Path, resume: ResumeDoc, letter: CoverLetter | None, company: str) -> list[Path]:
    out = [resume_docx(resume, folder / "resume.docx"), resume_pdf(resume, folder / "resume.pdf")]
    if letter:
        out += [letter_docx(letter, resume, company, folder / "cover_letter.docx"),
                letter_pdf(letter, resume, company, folder / "cover_letter.pdf")]
    return out
