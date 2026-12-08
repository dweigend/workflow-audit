#!/usr/bin/env bash
set -eu

root=$(git rev-parse --show-toplevel)
cd -- "$root"

# Character classes let the patterns describe sensitive prefixes without
# embedding a matching example in this file.
patterns=(
  -e '/[h]ome/[[:alnum:]_][[:alnum:]_.-]*'
  -e '/[U]sers/'
  -e 'tail[[:alnum:]-]*[.]ts[.]net'
  -e '(gh[pousr]_|github_pat_)[[:alnum:]_]{20,}'
  -e 'sk-(proj-|ant-|svcacct-)?[[:alnum:]_-]{20,}'
  -e 'xox[baprs]-[[:alnum:]-]{10,}'
  -e '(AKIA|ASIA)[A-Z0-9]{16}'
  -e '-----BEGIN ([A-Z0-9]+ )*PRIVATE KE[Y]-----'
)

result=0

# Personal agent instruction files belong in a private overlay, never in Git.
# Anonymized templates use a different name, such as AGENTS.example.md.
if agent_files=$(git ls-files --cached --others --exclude-standard \
  | grep -E '(^|/)(AGENTS|CLAUDE|GEMINI)[.]md$'); then
  printf 'Personal agent instruction files must not be committed:\n%s\n' "$agent_files" >&2
  result=1
fi
# Search file contents as text and print paths only, so matches stay out of logs.
for scope in staged working-tree; do
  options=(--no-textconv -a -l -i -E)
  if [[ "$scope" == staged ]]; then
    options+=(--cached)
  fi

  if matches=$(LC_ALL=C git --no-pager grep "${options[@]}" "${patterns[@]}" --); then
    printf 'Potential private data in %s files:\n%s\n' "$scope" "$matches" >&2
    result=1
  else
    status=$?
    if [[ "$status" -ne 1 ]]; then
      printf 'Unable to scan %s files (git grep exit %s).\n' "$scope" "$status" >&2
      exit "$status"
    fi
  fi
done

exit "$result"
