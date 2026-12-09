#!/usr/bin/env bash
# Download recent Vercel runtime logs for the mcp-finance-server project as JSON Lines.
#
# Usage:
#   scripts/download-vercel-logs.sh [--environment production|preview] [--since 1h]
#                                   [--limit 1000] [--output DIR]
#
# Examples:
#   scripts/download-vercel-logs.sh                       # production, last hour
#   scripts/download-vercel-logs.sh --since 24h          # production, last 24 hours
#   scripts/download-vercel-logs.sh -e preview --limit 200
#
# Requires the Vercel CLI (run through npx) and a signed-in session (`npx vercel login`).
# Each run writes one file: DIR/<project>-<environment>-<UTC timestamp>.jsonl
# Each line is a log record; the final line is a summary with pagination info.
set -euo pipefail

SCOPE="${VERCEL_SCOPE:-johns-projects-b46caff1}"
PROJECT="${VERCEL_PROJECT:-mcp-finance-server}"
ENVIRONMENT="production"
SINCE="1h"
LIMIT="1000"
OUTPUT_DIR=".vercel-logs"

usage() {
  sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -e|--environment) ENVIRONMENT="$2"; shift 2 ;;
    -s|--since)       SINCE="$2"; shift 2 ;;
    -n|--limit)       LIMIT="$2"; shift 2 ;;
    -o|--output)      OUTPUT_DIR="$2"; shift 2 ;;
    -h|--help)        usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if ! command -v npx >/dev/null 2>&1; then
  echo "npx is required (install Node.js)." >&2
  exit 1
fi

mkdir -p "$OUTPUT_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="$OUTPUT_DIR/$PROJECT-$ENVIRONMENT-$STAMP.jsonl"

echo "Downloading $ENVIRONMENT logs for $PROJECT (since $SINCE, up to $LIMIT records)..." >&2
npx --yes vercel logs \
  --scope "$SCOPE" \
  --project "$PROJECT" \
  --environment "$ENVIRONMENT" \
  --since "$SINCE" \
  --limit "$LIMIT" \
  --json > "$OUT_FILE"

# The CLI reports failures as a JSON object with status "error" on stdout.
if grep -q '"status":"error"' "$OUT_FILE"; then
  cat "$OUT_FILE" >&2
  rm -f "$OUT_FILE"
  exit 1
fi

RECORDS="$(grep -c '"type":"log"' "$OUT_FILE" || true)"
SUMMARY="$(tail -n 1 "$OUT_FILE")"

echo "Wrote $RECORDS log records to $OUT_FILE" >&2
if [[ "$SUMMARY" == *'"hasMore":true'* ]]; then
  echo "More records exist. Use the summary's 'next' value with: npx vercel logs --next <cursor>" >&2
fi
echo "$OUT_FILE"
