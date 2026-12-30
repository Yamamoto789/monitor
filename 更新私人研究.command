#!/bin/zsh
set -eu
cd -- "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
npm run research:sync
open "$PWD/runtime/research-latest.html"
