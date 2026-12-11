#!/usr/bin/env bash
# Build the final report PDF (10 pt, 1-inch margins) from Final-Report.md.
#   docs/report/final/build.sh      -> docs/report/Final-Report.pdf
# Needs pandoc 3 and xelatex (TeX Live), plus the Liberation fonts.
set -euo pipefail
cd "$(dirname "$0")"
pandoc Final-Report.md -o ../Final-Report.pdf \
  --pdf-engine=xelatex -H header.tex \
  -V fontsize=10pt -V geometry:margin=1in -V papersize=letter \
  -V colorlinks=true -V linkcolor=black -V urlcolor=blue!50!black \
  --resource-path=.:../.. --template=template.latex
echo "Wrote $(cd .. && pwd)/Final-Report.pdf"
