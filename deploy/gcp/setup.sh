#!/usr/bin/env bash
# Tạo hạ tầng một lần. Chạy lại an toàn: cái gì có rồi thì bỏ qua, không đổi mật khẩu đã có.
#   PROJECT=ma-du-an ./setup.sh
cd "$(dirname "$0")"; source ./common.sh

"${G[@]}" services enable run.googleapis.com sqladmin.googleapis.com secretmanager.googleapis.com monitoring.googleapis.com \
  artifactregistry.googleapis.com cloudbuild.googleapis.com cloudscheduler.googleapis.com
has "${G[@]}" artifacts repositories describe hrm --location "$REGION" ||
  "${G[@]}" artifacts repositories create hrm --location "$REGION" --repository-format docker

# Database: không mở cho địa chỉ IP nào; chỉ vào được qua Cloud SQL Auth Proxy bằng quyền IAM. Sao lưu 01:00 giờ Việt Nam.
has "${G[@]}" sql instances describe hrm ||
  "${G[@]}" sql instances create hrm --region "$REGION" --database-version POSTGRES_16 --edition enterprise --tier db-custom-1-3840 \
    --storage-auto-increase --backup-start-time 18:00 --enable-point-in-time-recovery --retained-backups-count 30 --deletion-protection \
    --ssl-mode ENCRYPTED_ONLY
has "${G[@]}" sql databases describe hrm --instance hrm || "${G[@]}" sql databases create hrm --instance hrm

secret() { printf %s "$2" | "${G[@]}" secrets create "$1" --replication-policy user-managed --locations "$REGION" --data-file=-; }
if ! has "${G[@]}" secrets describe hr-db-url; then
  admin_pw=$(openssl rand -hex 24); app_pw=$(openssl rand -hex 24)
  "${G[@]}" sql users set-password postgres --instance hrm --password "$admin_pw"
  has "${G[@]}" secrets describe hr-db-admin-url && "${G[@]}" secrets delete hr-db-admin-url
  has "${G[@]}" secrets describe hr-app-password && "${G[@]}" secrets delete hr-app-password
  secret hr-db-admin-url "postgresql://postgres:$admin_pw@/hrm?host=/cloudsql/$INSTANCE"
  secret hr-app-password "$app_pw"
  secret hr-db-url "postgresql://hr_app:$app_pw@/hrm?host=/cloudsql/$INSTANCE"     # tạo sau cùng: đánh dấu đã xong
fi

if ! has "${G[@]}" secrets describe hr-ops-db-url; then      # màn hình vận hành
  ops_pw=$(openssl rand -hex 24)
  for s in hr-ops-password ops-session-key ops-agent-key; do has "${G[@]}" secrets describe $s && "${G[@]}" secrets delete $s; done
  secret hr-ops-password "$ops_pw"
  secret ops-session-key "$(openssl rand -hex 32)"
  secret ops-agent-key "$(openssl rand -hex 32)"
  secret hr-ops-db-url "postgresql://hr_ops:$ops_pw@/hrm?host=/cloudsql/$INSTANCE"
fi

# Mỗi phần một tài khoản riêng: máy chủ MCP không đọc được mật khẩu quản trị database
for a in hrm-app hrm-admin hrm-scheduler hrm-ops; do
  has "${G[@]}" iam service-accounts describe "$(sa $a)" || "${G[@]}" iam service-accounts create "$a"
done
allow() { "${G[@]}" secrets add-iam-policy-binding "$2" --member "serviceAccount:$(sa "$1")" --role roles/secretmanager.secretAccessor >/dev/null; }
for a in hrm-app hrm-admin; do
  "${G[@]}" projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$(sa $a)" --role roles/cloudsql.client --condition None >/dev/null
  allow $a hr-db-url
done
allow hrm-admin hr-db-admin-url
allow hrm-admin hr-app-password
allow hrm-admin hr-ops-password
allow hrm-admin ops-agent-key
# Màn hình vận hành: chỉ vào database bằng hr_ops, và chỉ đọc số đo máy chủ
for r in roles/cloudsql.client roles/monitoring.viewer; do
  "${G[@]}" projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$(sa hrm-ops)" --role $r --condition None >/dev/null
done
for s in hr-ops-db-url ops-session-key ops-agent-key; do allow hrm-ops $s; done
if has "${G[@]}" secrets describe ops-client-secret; then allow hrm-ops ops-client-secret; fi
if has "${G[@]}" secrets describe attendance-db-url; then allow hrm-app attendance-db-url; allow hrm-admin attendance-db-url; fi
if has "${G[@]}" secrets describe attendance-ca; then allow hrm-app attendance-ca; allow hrm-admin attendance-ca; fi
echo "Xong hạ tầng. Tiếp theo: điền hrm.env.yaml rồi chạy deploy.sh"
