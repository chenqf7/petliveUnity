#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ -n "${UNITY_REPOSITORY_ROOT:-}" ]]; then
  repository_root="$(cd -- "${UNITY_REPOSITORY_ROOT}" && pwd -P)"
else
  repository_root="$(cd -- "${script_dir}/.." && pwd -P)"
fi

project_path="${repository_root}/clients/unity/PetCompanion"
results_path="${UNITY_TEST_RESULTS_DIR:-${project_path}/TestResults}"
if [[ "${results_path}" != /* ]]; then
  results_path="${repository_root}/${results_path}"
fi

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
