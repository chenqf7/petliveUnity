#!/usr/bin/env bash
set -euo pipefail

project_path="clients/unity/PetCompanion"
results_path="${project_path}/TestResults"
mkdir -p "${results_path}"

usage() {
  printf 'usage: scripts/unity.sh test <editmode|playmode>\n' >&2
  exit 64
}

if [[ "${1:-}" != "test" ]]; then
  usage
fi

platform="${2:-}"
if [[ "${platform}" != "editmode" && "${platform}" != "playmode" ]]; then
  usage
fi

editor_binary="${UNITY_EDITOR_BINARY:-/Applications/Unity/Hub/Editor/6000.3.7f1/Unity.app/Contents/MacOS/Unity}"
if [[ ! -x "${editor_binary}" ]]; then
  printf 'Unity editor not found: %s\n' "${editor_binary}" >&2
  exit 69
fi

"${editor_binary}" \
  -batchmode \
  -nographics \
  -quit \
  -projectPath "${project_path}" \
  -runTests \
  -testPlatform "${platform}" \
  -testResults "${results_path}/${platform}.xml" \
  -logFile "${results_path}/${platform}.log"
