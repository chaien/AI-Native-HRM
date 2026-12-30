#!/usr/bin/env bash
# Chạy một lệnh quản trị trên cloud rồi in kết quả. Ví dụ:
#   PROJECT=ma-du-an ./admin.sh check
#   PROJECT=ma-du-an ./admin.sh bootstrap-user an --external-id <Object ID> --name "An" --role ACCESS_ADMIN
cd "$(dirname "$0")"; source ./common.sh
args=$(IFS='|'; echo "$*")
ok=0
run=$("${G[@]}" run jobs execute hrm-admin --region "$REGION" --args "^|^$args" --wait --format 'value(metadata.name)') || ok=1
[ -n "$run" ] || run=$("${G[@]}" run jobs executions list --job hrm-admin --region "$REGION" --limit 1 --format 'value(metadata.name)')
sleep 5     # nhật ký tới chậm vài giây
"${G[@]}" logging read "resource.type=cloud_run_job AND labels.\"run.googleapis.com/execution_name\"=\"$run\" AND textPayload:*" --order asc --limit 100 --format 'value(textPayload)'
exit $ok
