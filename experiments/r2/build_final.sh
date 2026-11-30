#!/usr/bin/env bash
# Final build of the resubmission package (t-0022). Run from the article root in Git Bash.
#  1. analysis -> generated numbers, tables and figures
#  2. main.pdf (unmarked), page count into generated/pages.tex
#  3. main_diff.pdf against the submitted version bf9f0f1 (latexdiff-so: the MiKTeX latexdiff lacks Algorithm::Diff)
#  4. response.pdf and cover_letter.pdf
set -euo pipefail
PY=D:/artigos/genai-mbd-exp/.venv/Scripts/python.exe
ROOT=$(pwd)
OMP_NUM_THREADS=2 $PY experiments/analysis/r2_analysis.py experiments/out_r2 generated
$PY experiments/analysis/make_numbers.py generated/r2_summary.json "$ROOT"
latexmk -pdf -interaction=nonstopmode -halt-on-error main.tex > /dev/null
PAGES=$(grep -o 'Output written on [^(]*(\([0-9]*\) pages' main.log | grep -o '([0-9]*' | tr -d '(')
echo "\\expandafter\\def\\csname rv@pages\\endcsname{$PAGES}" >> generated/numbers.tex
latexmk -pdf -interaction=nonstopmode -halt-on-error main.tex > /dev/null
git show bf9f0f1:main.tex > generated/main_submitted.tex
perl "$(dirname "$(which latexmk)")/../../../scripts/latexdiff/latexdiff-so" --math-markup=0 --config="PICTUREENV=(?:picture|DIFnomarkup|table|table\*|figure|figure\*|tikzpicture|algorithm)[\w\d*@]*" generated/main_submitted.tex main.tex > main_diff.tex 2> /dev/null
latexmk -pdf -interaction=nonstopmode main_diff.tex > /dev/null || true
(cd response && latexmk -pdf -interaction=nonstopmode response.tex > /dev/null && latexmk -pdf -interaction=nonstopmode cover_letter.tex > /dev/null)
echo "main.pdf: $PAGES pages (limit 16)"; ls -la main.pdf main_diff.pdf response/response.pdf response/cover_letter.pdf
