#!/usr/bin/env bash
# Creates an access key for the stockfinder-backup IAM user (it may only
# upload to s3://stockfinder-backups-664418979724/stockfinder/) and writes it,
# with the bucket settings, straight into the server's .env. The key is never
# printed or saved on this machine. Run from your laptop:
#
#   scripts/install-backup-key.sh
#
# It does NOT restart the app (that would pause AutoPilot mid-session); the
# next scripts/deploy-lightsail.sh picks the settings up.
# To rotate: run it again, then delete the old key in IAM.
set -euo pipefail
HOST=ubuntu@100.59.178.174
SSH=(ssh -i ~/.ssh/laxmi-personal -o ConnectTimeout=10 "$HOST")
BUCKET=stockfinder-backups-664418979724

aws iam create-access-key --user-name stockfinder-backup \
  --query 'AccessKey.[AccessKeyId,SecretAccessKey]' --output text \
| "${SSH[@]}" "read -r id secret && cd ~/stockfinder/deploy/lightsail && test -f .env \
    && sed -i '/^BACKUP_S3_BUCKET=/d; /^AWS_ACCESS_KEY_ID=/d; /^AWS_SECRET_ACCESS_KEY=/d; /^AWS_REGION=/d' .env \
    && printf \"BACKUP_S3_BUCKET='%s'\nAWS_ACCESS_KEY_ID='%s'\nAWS_SECRET_ACCESS_KEY='%s'\nAWS_REGION='us-east-1'\n\" \
         '$BUCKET' \"\$id\" \"\$secret\" >> .env \
    && echo \"key installed: \${id:0:8}… (takes effect on the next deploy)\""
