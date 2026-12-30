# Dùng chung cho setup.sh và deploy.sh
set -euo pipefail
: "${PROJECT:?cần đặt PROJECT (mã dự án Google Cloud)}"
REGION="${REGION:-asia-southeast1}"          # Singapore
INSTANCE="$PROJECT:$REGION:hrm"
IMAGE="$REGION-docker.pkg.dev/$PROJECT/hrm/hrm-mcp"
G=(gcloud --project "$PROJECT" --quiet)
sa() { echo "$1@$PROJECT.iam.gserviceaccount.com"; }
has() { "$@" >/dev/null 2>&1; }
