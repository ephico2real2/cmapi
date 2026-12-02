#!/bin/bash
# doc-page.sh <repo-worktree> <docs/NN-file.md> <out.html> <page title>
# Renders one cmapi doc to an Artifact page fragment: TOC rail, wrapped tables, images left as relative paths
# (published beside the page through the Artifact `files` map).
set -euo pipefail
repo=$1 src=$2 out=$3 title=$4
commit=$(git -C "$repo" rev-parse --short=8 HEAD)
pandoc "$repo/$src" -f gfm -t html5 -s --toc --toc-depth=2 \
  --template "$(dirname "$0")/doc-page.tmpl" \
  -M pagetitle="$title" -V srcpath="$src" -V commit="$commit" \
  -o "$out"
# Wide tables scroll inside their own box, never the page.
perl -0pi -e 's#<table>#<div class="table-scroll"><table>#g; s#</table>#</table></div>#g' "$out"
# Relative links resolve against the repository, not the page: point them at the file on GitHub, except the two docs that
# have their own page (PAGE_01 and PAGE_02, when set).
perl -pi -e 's#href="02-technical-design-v2\.md(\#[^"]*)?"#"href=\"".($ENV{PAGE_02}||"https://github.com/ephico2real2/cmapi/blob/main/docs/02-technical-design-v2.md").($1||"")."\""#ge; s#href="01-design-and-architecture\.md(\#[^"]*)?"#"href=\"".($ENV{PAGE_01}||"https://github.com/ephico2real2/cmapi/blob/main/docs/01-design-and-architecture.md").($1||"")."\""#ge; s#href="(?!https?:|\#|mailto:)([^"]+)"#href="https://github.com/ephico2real2/cmapi/blob/main/docs/$1"#g' "$out"
echo "$out $(wc -c < "$out") bytes, commit $commit"
# A link out of docs/ ("../x") becomes the repository path itself, since GitHub does not fold "..".
perl -pi -e 's#/blob/main/docs/\.\./#/blob/main/#g' "$out"
