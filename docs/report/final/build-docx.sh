#!/usr/bin/env bash
# Build an editable Word version of the final report from Final-Report.md.
#   docs/report/final/build-docx.sh      -> docs/report/Final-Report.docx
# Needs pandoc 3, xelatex (TeX Live), pdftoppm (Poppler) and python3.
# The PDF (build.sh) stays the source of truth; this rebuild overwrites the .docx, so
# copy it elsewhere before editing it by hand if you want to keep your edits.
set -euo pipefail
cd "$(dirname "$0")"
out=../../diagrams/out
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Figure 1: Word cannot embed a PDF, so use a 300 dpi PNG of the cropped slide diagram.
pdftoppm -r 300 -png -singlefile "$out/architecture.pdf" "$out/architecture"

# Figure 2: compile the TikZ picture from the report on its own and rasterize it.
{
  printf '%s\n' '\documentclass{article}' '\usepackage{fontspec,tikz,xcolor}' \
    '\usepackage[active,tightpage]{preview}\PreviewEnvironment{tikzpicture}\setlength\PreviewBorder{4pt}' \
    '\setmainfont{Liberation Serif}\setsansfont{Liberation Sans}\setmonofont{Liberation Mono}[Scale=0.92]' \
    '\usetikzlibrary{positioning,arrows.meta}' '\begin{document}'
  sed -n '/\\begin{tikzpicture}/,/\\end{tikzpicture}/p' Final-Report.md
  printf '%s\n' '\end{document}'
} > "$work/persistence-chain.tex"
(cd "$work" && xelatex -interaction=batchmode persistence-chain.tex >/dev/null)
pdftoppm -r 300 -png -singlefile "$work/persistence-chain.pdf" "$out/persistence-chain"

# Word styles that match the PDF: serif body, sans headings, Letter, footer with page number.
pandoc -o "$work/default.docx" --print-default-data-file reference.docx
python3 make-reference-docx.py "$work/default.docx" "$work/reference.docx"

pandoc Final-Report.md -o ../Final-Report.docx \
  -t docx+native_numbering --lua-filter=docx-filter.lua \
  --reference-doc="$work/reference.docx" --resource-path=.:../..
python3 postprocess-docx.py ../Final-Report.docx
echo "Wrote $(cd .. && pwd)/Final-Report.docx"
