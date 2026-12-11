#!/usr/bin/env python3
"""Finish the pandoc-built Final-Report.docx so it matches the PDF (used by build-docx.sh).

1. Caption labels: bold "Figure N:" / "Table N:" (\\captionsetup{labelfont=bf}); pandoc writes
   them in the caption's plain style.
2. Code blocks: 7.5 pt, so the longest line (105 characters) fits without wrapping, as in the
   PDF where verbatim never wraps. Pandoc styles code-block runs with the same character style
   as inline code (9 pt), so the size has to be set on those runs.
3. Space after tables: LaTeX puts \\intextsep below a table; Word puts nothing.
Usage: python3 postprocess-docx.py Final-Report.docx   (rewrites the file in place)
"""
import re
import sys
import zipfile

BOLD = '<w:rPr><w:b /><w:bCs /></w:rPr>'


def bold_label(par: str) -> str:
    # <w:r><w:t ..>Figure </w:t></w:r><w:fldSimple ..><w:r><w:t>1</w:t></w:r></w:fldSimple>
    # [bookmarkEnd] <w:r><w:t ..>: caption text...</w:t></w:r>
    par = re.sub(r'<w:r><w:t xml:space="preserve">(Figure|Table) </w:t></w:r>',
                 rf'<w:r>{BOLD}<w:t xml:space="preserve">\1 </w:t></w:r>', par, count=1)
    par = re.sub(r'(<w:fldSimple [^>]*>)<w:r><w:t>', rf'\1<w:r>{BOLD}<w:t>', par, count=1)
    par = re.sub(r'<w:r><w:t xml:space="preserve">: ',
                 rf'<w:r>{BOLD}<w:t>:</w:t></w:r><w:r><w:t xml:space="preserve"> ', par, count=1)
    return par


def main(path: str) -> None:
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    d = files["word/document.xml"].decode()

    def fix(m: re.Match) -> str:
        par = m.group(0)
        if re.search(r'<w:pStyle w:val="(ImageCaption|TableCaption)" />', par):
            return bold_label(par)
        if '<w:pStyle w:val="SourceCode" />' in par:
            return par.replace('<w:rStyle w:val="VerbatimChar" />',
                               '<w:rStyle w:val="VerbatimChar" /><w:sz w:val="15" />'
                               '<w:szCs w:val="15" />')
        return par

    d = re.sub(r'<w:p>(?:(?!</w:p>).)*</w:p>', fix, d, flags=re.S)
    def space_after_table(m: re.Match) -> str:
        head, ppr = m.group(1), m.group(2)
        gap = '<w:spacing w:before="160" />'
        if ppr is None:
            return f'{head}<w:pPr>{gap}</w:pPr>'
        if '<w:spacing' in ppr:  # already spaced: leave it
            return head + ppr
        # pStyle must stay the first child of pPr.
        style = re.match(r'<w:pPr>(<w:pStyle [^>]*/>)?', ppr)
        return head + style.group(0) + gap + ppr[style.end():]

    d = re.sub(r'(</w:tbl>\s*<w:p>)(<w:pPr>.*?</w:pPr>)?', space_after_table, d, flags=re.S)
    files["word/document.xml"] = d.encode()

    # Pandoc declares each image with an Override; add the Default too, which stricter
    # validators expect.
    ct = files["[Content_Types].xml"].decode()
    if 'Extension="png"' not in ct:
        ct = ct.replace('<Default ', '<Default Extension="png" ContentType="image/png" /><Default ', 1)
        files["[Content_Types].xml"] = ct.encode()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)


if __name__ == "__main__":
    main(sys.argv[1])
