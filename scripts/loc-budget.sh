#!/usr/bin/env bash
set -euo pipefail

cd -- "$(git rev-parse --show-toplevel)"
git ls-files -z | (
  declare -A caps=([ingest]=4050 [engine]=2400 [dashboard]=2800 [scripts]=120 [total]=9000)
  declare -A counts=([ingest]=0 [engine]=0 [dashboard]=0 [scripts]=0 [total]=0)

  while IFS= read -r -d '' path; do
    case "$path" in
      uv.lock|*/uv.lock|bun.lock|*/bun.lock|*.md|fixtures/*.json|*/fixtures/*.json) continue ;;
      services/ingest/*) bucket=ingest ;;
      services/audit-engine/*) bucket=engine ;;
      scripts/*) bucket=scripts ;;
      apps/dashboard/*)
        case "${path#apps/dashboard/}" in
          tsconfig.json|prettier.config.js|.prettierignore|.gitignore|components.json|.fallowrc.jsonc|playwright.config.ts|vite.shared.ts|\
          scripts/check-pages.ts|tests/check-pages.test.ts|tests/ui-contract.e2e.ts|static/fonts/*|static/favicon.svg|\
          src/app.html|src/app.d.ts|src/error.html|src/styles/theme.css|src/styles/shell.css|src/styles/error.css|\
          src/lib/components/ui/*|src/lib/app/*|src/lib/dataviz/frame.ts|src/lib/state/selection.ts|\
          src/lib/hooks/is-mobile.svelte.ts|src/lib/utils.ts|src/routes/+layout.svelte|src/routes/+error.svelte) continue ;;
        esac
        bucket=dashboard ;;
      *) bucket= ;;
    esac
    lines=$(wc -l < "$path")
    counts[total]=$((counts[total] + lines))
    if [[ -n "$bucket" ]]; then
      counts[$bucket]=$((counts[$bucket] + lines))
    fi
  done

  status=0
  for bucket in ingest engine dashboard scripts total; do
    printf '%-9s %5d / %d\n' "$bucket" "${counts[$bucket]}" "${caps[$bucket]}"
    if (( counts[$bucket] > caps[$bucket] )); then status=1; fi
  done
  exit "$status"
)
