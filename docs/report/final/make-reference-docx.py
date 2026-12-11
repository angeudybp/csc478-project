#!/usr/bin/env python3
"""Write reference.docx: pandoc's default Word styles, adjusted to match the PDF report.

The PDF (build.sh + header.tex) uses 10 pt Liberation Serif body text, justified, with 3 pt
between paragraphs; bold Liberation Sans headings in black; Liberation Mono code; small
upright captions with a bold "Figure N:" / "Table N:" label (tables captioned above, centred);
booktabs-style tables; US Letter, 1-inch margins; and a sans footer with the report name and
page number. Word gets the metric-compatible fonts Times New Roman / Arial / Courier New,
which every Word install has (LibreOffice maps them to the Liberation fonts). Usage:
    pandoc -o default.docx --print-default-data-file reference.docx
    python3 make-reference-docx.py default.docx reference.docx
"""
import re
import sys
import zipfile

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def fonts(name: str) -> str:
    return f'<w:rFonts w:ascii="{name}" w:hAnsi="{name}" w:eastAsia="{name}" w:cs="{name}" />'


SERIF, SANS, MONO = fonts("Times New Roman"), fonts("Arial"), fonts("Courier New")


def sz(half_points: int) -> str:
    return f'<w:sz w:val="{half_points}" /><w:szCs w:val="{half_points}" />'


# styleId -> (pPr children, rPr children). Replaces whatever pandoc's default had.
STYLES = {
    # 10 pt body, justified, \parskip 3pt.
    "BodyText": ('<w:spacing w:before="0" w:after="60" /><w:jc w:val="both" />', ""),
    # Lists and table cells: left-aligned (justified cells stretch badly), \arraystretch 1.12.
    "Compact": ('<w:spacing w:before="20" w:after="20" /><w:jc w:val="left" />', ""),
    # \LARGE bold sans / \large sans / normal sans, centred.
    "Title": ('<w:spacing w:before="0" w:after="60" w:line="240" w:lineRule="auto" />'
              '<w:jc w:val="center" />', SANS + '<w:b /><w:color w:val="000000" />' + sz(34)),
    "Subtitle": ('<w:spacing w:before="0" w:after="40" /><w:jc w:val="center" />',
                 SANS + '<w:b w:val="0" /><w:color w:val="000000" />' + sz(24)),
    # \titleformat{\section}{\sffamily\bfseries\large}, spacing 9pt before / 3pt after.
    "Heading1": ('<w:keepNext /><w:keepLines /><w:spacing w:before="180" w:after="60" />'
                 '<w:outlineLvl w:val="0" />',
                 SANS + '<w:b /><w:color w:val="000000" />' + sz(24)),
    "Heading2": ('<w:keepNext /><w:keepLines /><w:spacing w:before="160" w:after="60" />'
                 '<w:outlineLvl w:val="1" />',
                 SANS + '<w:b /><w:color w:val="000000" />' + sz(20)),
    # \captionsetup{font=small, labelfont=bf}: upright 9 pt; tables above and centred.
    "Caption": ('<w:spacing w:before="60" w:after="160" /><w:jc w:val="both" />', sz(18)),
    "TableCaption": ('<w:keepNext /><w:spacing w:before="160" w:after="60" />'
                     '<w:jc w:val="center" />', ""),
    "CaptionedFigure": ('<w:keepNext /><w:spacing w:before="120" w:after="0" />'
                        '<w:jc w:val="center" />', ""),
    # Liberation Mono at Scale=0.92 of 10 pt.
    "VerbatimChar": ("", MONO + sz(18)),
    # urlcolor=blue!50!black.
    "Hyperlink": ("", '<w:color w:val="000080" />'),
}

# Styles pandoc's default lacks, added whole.
NEW_STYLES = f"""
<w:style w:type="paragraph" w:customStyle="1" w:styleId="TitleLine3">
  <w:name w:val="Title Line 3" /><w:basedOn w:val="Subtitle" /><w:next w:val="BodyText" />
  <w:pPr><w:spacing w:before="0" w:after="120" /><w:jc w:val="center" /></w:pPr>
  <w:rPr>{SANS}<w:color w:val="000000" />{sz(20)}</w:rPr>
</w:style>
<w:style w:type="paragraph" w:customStyle="1" w:styleId="ReportInfo">
  <w:name w:val="Report Info" /><w:basedOn w:val="Normal" />
  <w:pPr><w:tabs><w:tab w:val="left" w:pos="1200" /></w:tabs>
    <w:spacing w:before="0" w:after="0" /><w:ind w:left="1200" w:hanging="1200" /></w:pPr>
</w:style>
<w:style w:type="paragraph" w:customStyle="1" w:styleId="SourceCode">
  <w:name w:val="Source Code" /><w:basedOn w:val="Normal" /><w:link w:val="VerbatimChar" />
  <w:pPr><w:spacing w:before="80" w:after="120" w:line="240" w:lineRule="auto" />
    <w:ind w:right="-240" /><w:jc w:val="left" /></w:pPr>
  <w:rPr>{MONO}{sz(15)}</w:rPr>
</w:style>
"""

# Booktabs look: rules above and below the table, one under the header row.
TABLE_BORDERS = ('<w:tblBorders><w:top w:val="single" w:sz="8" w:space="0" w:color="000000" />'
                 '<w:bottom w:val="single" w:sz="8" w:space="0" w:color="000000" />'
                 '</w:tblBorders>')

FOOTER = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:ftr {W} {R}><w:p><w:pPr><w:tabs><w:tab w:val="right" w:pos="9360"/></w:tabs></w:pPr>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:t>KubeVision — Final Technical Report</w:t></w:r>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:tab/></w:r>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:fldChar w:fldCharType="begin"/></w:r>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:fldChar w:fldCharType="separate"/></w:r>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:t>1</w:t></w:r>
<w:r><w:rPr>{SANS}{sz(16)}</w:rPr><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>"""

SECT = ('<w:sectPr><w:footerReference w:type="default" r:id="rIdKvFooter"/>'
        '<w:pgSz w:w="12240" w:h="15840"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>')


def set_style(styles: str, sid: str, ppr: str, rpr: str) -> str:
    m = re.search(rf'<w:style [^>]*w:styleId="{sid}"[^>]*>.*?</w:style>', styles, re.S)
    if not m:
        raise SystemExit(f"style {sid} not in pandoc's reference.docx")
    block = re.sub(r'<w:pPr>.*?</w:pPr>|<w:pPr\s*/>|<w:rPr>.*?</w:rPr>|<w:rPr\s*/>', '',
                   m.group(0), flags=re.S)
    extra = (f'<w:pPr>{ppr}</w:pPr>' if ppr else '') + (f'<w:rPr>{rpr}</w:rPr>' if rpr else '')
    block = block.replace('</w:style>', extra + '</w:style>')
    return styles.replace(m.group(0), block)


def main(src: str, dst: str) -> None:
    zin = zipfile.ZipFile(src)
    files = {n: zin.read(n) for n in zin.namelist()}

    s = files["word/styles.xml"].decode()
    s = re.sub(r'(<w:rPrDefault>\s*<w:rPr>\s*)<w:rFonts[^>]*/>\s*<w:sz w:val="24" />\s*'
               r'<w:szCs w:val="24" />', r'\1' + SERIF + sz(20), s, count=1)
    for sid, (ppr, rpr) in STYLES.items():
        s = set_style(s, sid, ppr, rpr)
    # Schema order inside tblPr: tblInd, then tblBorders.
    s = re.sub(r'(<w:style w:type="table" w:default="1" w:styleId="Table">.*?<w:tblPr>\s*'
               r'<w:tblInd [^>]*/>)',
               r'\1' + TABLE_BORDERS, s, count=1, flags=re.S)
    s = s.replace('</w:styles>', NEW_STYLES + '</w:styles>')
    files["word/styles.xml"] = s.encode()

    d = files["word/document.xml"].decode()
    d = re.sub(r'<w:sectPr\b.*?</w:sectPr>|<w:sectPr\s*/>', SECT, d, count=1, flags=re.S)
    if 'xmlns:r=' not in d.split('>', 2)[1]:
        d = d.replace('<w:document ', f'<w:document {R} ', 1)
    files["word/document.xml"] = d.encode()

    files["word/footer1.xml"] = FOOTER.encode()
    rels = files["word/_rels/document.xml.rels"].decode()
    files["word/_rels/document.xml.rels"] = rels.replace(
        '</Relationships>',
        '<Relationship Id="rIdKvFooter" Type="http://schemas.openxmlformats.org/'
        'officeDocument/2006/relationships/footer" Target="footer1.xml"/></Relationships>').encode()
    ct = files["[Content_Types].xml"].decode()
    files["[Content_Types].xml"] = ct.replace(
        '</Types>', '<Override PartName="/word/footer1.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/></Types>').encode()

    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for name, data in files.items():
            zout.writestr(name, data)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
