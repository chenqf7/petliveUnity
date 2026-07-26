#!/usr/bin/env bash
set -euo pipefail

project_path="clients/unity/PetCompanion"
results_path="${project_path}/TestResults"

usage() {
  printf 'usage: scripts/unity.sh test <editmode|playmode>\n' >&2
  exit 64
}

if [[ "$#" -ne 2 || "${1:-}" != "test" ]]; then
  usage
fi

platform="${2:-}"
if [[ "${platform}" != "editmode" && "${platform}" != "playmode" ]]; then
  usage
fi

editor_binary="${UNITY_EDITOR_BINARY:-/Applications/Unity/Hub/Editor/6000.3.20f1/Unity.app/Contents/MacOS/Unity}"
batch_args=(
  -batchmode
  -nographics
  -projectPath "${project_path}"
  -runTests
  -testPlatform "${platform}"
  -testResults "${results_path}/${platform}.xml"
  -logFile "${results_path}/${platform}.log"
)

if [[ "${UNITY_DRY_RUN:-0}" == "1" ]]; then
  printf '%q' "${editor_binary}"
  printf ' %q' "${batch_args[@]}"
  printf '\n'
  exit 0
fi

if [[ ! -x "${editor_binary}" ]]; then
  printf 'Unity editor not found: %s\n' "${editor_binary}" >&2
  exit 69
fi

mkdir -p "${results_path}"
"${editor_binary}" "${batch_args[@]}"
