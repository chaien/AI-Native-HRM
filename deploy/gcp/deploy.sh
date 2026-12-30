#!/usr/bin/env bash
# Dựng ảnh, cập nhật database, rồi mới đưa bản mới lên. Dùng cho cả lần đầu và các lần cập nhật.
#   PROJECT=ma-du-an ./deploy.sh
# Database chấm công nằm trong mạng công ty: đặt thêm NETWORK và SUBNET (mạng VPC đã nối VPN về công ty).
cd "$(dirname "$0")"; source ./common.sh
[ -f hrm.env.yaml ] || { echo "Chưa có hrm.env.yaml (sao chép từ hrm.env.example.yaml)" >&2; exit 1; }
tag="$IMAGE:$(date +%Y%m%d-%H%M%S)"

secrets="HR_DB_URL=hr-db-url:latest"
if has "${G[@]}" secrets describe attendance-db-url; then secrets+=",HR_ATTENDANCE_DB_URL=attendance-db-url:latest"; fi
if has "${G[@]}" secrets describe attendance-ca; then secrets+=",/secrets/attendance-ca.pem=attendance-ca:latest"; fi
net=()
if [ -n "${NETWORK:-}" ]; then net=(--network "$NETWORK" --subnet "${SUBNET:?cần đặt SUBNET}" --vpc-egress private-ranges-only); fi
common=(--region "$REGION" --image "$tag" --env-vars-file hrm.env.yaml "${net[@]}")

"${G[@]}" builds submit ../.. --tag "$tag"

"${G[@]}" run jobs deploy hrm-admin "${common[@]}" --service-account "$(sa hrm-admin)" --set-cloudsql-instances "$INSTANCE" \
  --set-secrets "$secrets,HR_DB_ADMIN_URL=hr-db-admin-url:latest,HR_APP_DB_PASSWORD=hr-app-password:latest,HR_OPS_DB_PASSWORD=hr-ops-password:latest,HR_OPS_AGENT_KEY=ops-agent-key:latest" --command hrm --args check --max-retries 0
"${G[@]}" run jobs execute hrm-admin --region "$REGION" --args migrate --wait

"${G[@]}" run jobs deploy hrm-etl "${common[@]}" --service-account "$(sa hrm-app)" --set-cloudsql-instances "$INSTANCE" \
  --set-secrets "$secrets" --command hrm --args etl-attendance --max-retries 1

# --allow-unauthenticated: Google không chặn trước; chính máy chủ MCP kiểm token Microsoft ở mọi lời gọi
"${G[@]}" run deploy hrm "${common[@]}" --service-account "$(sa hrm-app)" --add-cloudsql-instances "$INSTANCE" --set-secrets "$secrets" \
  --port 8000 --cpu 1 --memory 512Mi --min-instances 1 --max-instances 3 --allow-unauthenticated

if grep -q '^HR_ATTENDANCE_SOURCE: *"\?database' hrm.env.yaml; then
  "${G[@]}" run jobs add-iam-policy-binding hrm-etl --region "$REGION" --member "serviceAccount:$(sa hrm-scheduler)" --role roles/run.invoker >/dev/null
  has "${G[@]}" scheduler jobs describe hrm-etl --location "$REGION" ||
    "${G[@]}" scheduler jobs create http hrm-etl --location "$REGION" --schedule "10 8-22 * * *" --time-zone Asia/Ho_Chi_Minh --http-method POST \
      --uri "https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/hrm-etl:run" --oauth-service-account-email "$(sa hrm-scheduler)"
fi
# Thời hạn lưu dữ liệu cá nhân: chỉ chạy khi công ty đã đặt HR_RETENTION_DAYS
if grep -q '^HR_RETENTION_DAYS:' hrm.env.yaml; then
  "${G[@]}" run jobs deploy hrm-purge "${common[@]}" --service-account "$(sa hrm-admin)" --set-cloudsql-instances "$INSTANCE" \
    --set-secrets "HR_DB_ADMIN_URL=hr-db-admin-url:latest" --command hrm --args purge,--apply --max-retries 1
  "${G[@]}" run jobs add-iam-policy-binding hrm-purge --region "$REGION" --member "serviceAccount:$(sa hrm-scheduler)" --role roles/run.invoker >/dev/null
  has "${G[@]}" scheduler jobs describe hrm-purge --location "$REGION" ||
    "${G[@]}" scheduler jobs create http hrm-purge --location "$REGION" --schedule "40 2 * * *" --time-zone Asia/Ho_Chi_Minh --http-method POST \
      --uri "https://run.googleapis.com/v2/projects/$PROJECT/locations/$REGION/jobs/hrm-purge:run" --oauth-service-account-email "$(sa hrm-scheduler)"
elif has "${G[@]}" scheduler jobs describe hrm-purge --location "$REGION"; then      # bỏ cấu hình thì ngừng xoá
  "${G[@]}" scheduler jobs delete hrm-purge --location "$REGION"
fi
# Màn hình vận hành: bật khi đã đặt HR_OPS_URL
if grep -q '^HR_OPS_URL:' hrm.env.yaml; then
  "${G[@]}" run deploy hrm-ops "${common[@]}" --service-account "$(sa hrm-ops)" --add-cloudsql-instances "$INSTANCE" \
    --set-secrets "HR_OPS_DB_URL=hr-ops-db-url:latest,HR_OPS_SESSION_KEY=ops-session-key:latest,HR_OPS_AGENT_KEY=ops-agent-key:latest,HR_OPS_CLIENT_SECRET=ops-client-secret:latest" \
    --command hrm --args ops --port 8001 --cpu 1 --memory 512Mi --max-instances 2 --allow-unauthenticated
fi
echo "Xong. Soát cấu hình: ./admin.sh check"
