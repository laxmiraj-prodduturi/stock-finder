#!/usr/bin/env bash
# launch-ec2.sh — Launch a stock-finder EC2 instance from your Mac terminal.
#
# Prerequisites on your Mac:
#   brew install awscli
#   aws configure          (enter your Access Key, Secret, region)
#
# Usage:
#   chmod +x scripts/launch-ec2.sh
#   bash scripts/launch-ec2.sh
#
# What it creates:
#   - Key pair        stockfinder-key  (~/.ssh/stockfinder-key.pem)
#   - Security group  stockfinder-sg   (SSH from your IP, HTTP from anywhere)
#   - EC2 t3.small    Amazon Linux 2023, root 20 GB + data volume 20 GB
#
# All resources are tagged  Project=stockfinder  for easy cleanup.

set -euo pipefail

# ── Config — change these if needed ──────────────────────────────────────────
REGION="${AWS_DEFAULT_REGION:-us-east-1}"
INSTANCE_TYPE="t3.small"
KEY_NAME="stockfinder-key"
KEY_PATH="$HOME/.ssh/${KEY_NAME}.pem"
SG_NAME="stockfinder-sg"
APP_NAME="stockfinder"
ROOT_VOL_GB=20        # OS + app code
DATA_VOL_GB=20        # MySQL data (mounted at /data by setup-ec2.sh)
# ─────────────────────────────────────────────────────────────────────────────

echo "============================================================"
echo " Stock Finder — EC2 Launch Script"
echo " Region: ${REGION}   Instance: ${INSTANCE_TYPE}"
echo "============================================================"
echo ""

# ── Preflight checks ─────────────────────────────────────────────────────────
if ! command -v aws &>/dev/null; then
    echo "ERROR: AWS CLI not found. Install it first:"
    echo "  brew install awscli && aws configure"
    exit 1
fi

# Verify credentials work
if ! aws sts get-caller-identity --region "${REGION}" &>/dev/null; then
    echo "ERROR: AWS credentials not configured or expired."
    echo "  Run: aws configure"
    exit 1
fi

ACCOUNT_ID=$(aws sts get-caller-identity --region "${REGION}" --query Account --output text)
echo "Account: ${ACCOUNT_ID}  Region: ${REGION}"
echo ""

# ── Key pair ─────────────────────────────────────────────────────────────────
echo "==> [1/5] Key pair"
if aws ec2 describe-key-pairs --key-names "${KEY_NAME}" --region "${REGION}" &>/dev/null; then
    echo "    Key pair '${KEY_NAME}' already exists in AWS."
    if [ ! -f "${KEY_PATH}" ]; then
        echo "    WARNING: ${KEY_PATH} not found locally — you may not be able to SSH."
        echo "    Delete the key pair in AWS and re-run this script to get a new .pem file."
    else
        echo "    Local key: ${KEY_PATH}  ✓"
    fi
else
    echo "    Creating key pair '${KEY_NAME}'..."
    aws ec2 create-key-pair \
        --key-name "${KEY_NAME}" \
        --region "${REGION}" \
        --tag-specifications "ResourceType=key-pair,Tags=[{Key=Project,Value=${APP_NAME}}]" \
        --query 'KeyMaterial' \
        --output text > "${KEY_PATH}"
    chmod 400 "${KEY_PATH}"
    echo "    Key saved to ${KEY_PATH}  ✓"
fi

# ── Security group ────────────────────────────────────────────────────────────
echo ""
echo "==> [2/5] Security group"
MY_IP=$(curl -s --max-time 5 https://checkip.amazonaws.com || echo "0.0.0.0")
MY_IP="${MY_IP}/32"
echo "    Your public IP: ${MY_IP}"

SG_ID=$(aws ec2 describe-security-groups \
    --filters "Name=group-name,Values=${SG_NAME}" \
    --region "${REGION}" \
    --query 'SecurityGroups[0].GroupId' \
    --output text 2>/dev/null || true)

if [ -z "${SG_ID}" ] || [ "${SG_ID}" = "None" ]; then
    echo "    Creating security group '${SG_NAME}'..."
    SG_ID=$(aws ec2 create-security-group \
        --group-name "${SG_NAME}" \
        --description "Stock Finder app — SSH + HTTP" \
        --region "${REGION}" \
        --tag-specifications "ResourceType=security-group,Tags=[{Key=Project,Value=${APP_NAME}}]" \
        --query 'GroupId' \
        --output text)

    # SSH — restricted to your IP
    aws ec2 authorize-security-group-ingress \
        --group-id "${SG_ID}" \
        --protocol tcp --port 22 \
        --cidr "${MY_IP}" \
        --region "${REGION}" > /dev/null

    # HTTP — open to world (CloudFront will front this later)
    aws ec2 authorize-security-group-ingress \
        --group-id "${SG_ID}" \
        --protocol tcp --port 80 \
        --cidr "0.0.0.0/0" \
        --region "${REGION}" > /dev/null

    # HTTPS — open to world
    aws ec2 authorize-security-group-ingress \
        --group-id "${SG_ID}" \
        --protocol tcp --port 443 \
        --cidr "0.0.0.0/0" \
        --region "${REGION}" > /dev/null

    echo "    Security group created: ${SG_ID}  ✓"
else
    echo "    Security group '${SG_NAME}' already exists: ${SG_ID}  ✓"
fi

# ── Latest Amazon Linux 2023 AMI ──────────────────────────────────────────────
echo ""
echo "==> [3/5] Find latest Amazon Linux 2023 AMI"
AMI_ID=$(aws ssm get-parameter \
    --name "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64" \
    --region "${REGION}" \
    --query 'Parameter.Value' \
    --output text)
echo "    AMI: ${AMI_ID}  ✓"

# ── Launch instance ───────────────────────────────────────────────────────────
echo ""
echo "==> [4/5] Launch EC2 instance (${INSTANCE_TYPE})"

INSTANCE_ID=$(aws ec2 run-instances \
    --image-id "${AMI_ID}" \
    --instance-type "${INSTANCE_TYPE}" \
    --key-name "${KEY_NAME}" \
    --security-group-ids "${SG_ID}" \
    --region "${REGION}" \
    --block-device-mappings "[
        {
            \"DeviceName\": \"/dev/xvda\",
            \"Ebs\": {
                \"VolumeSize\": ${ROOT_VOL_GB},
                \"VolumeType\": \"gp3\",
                \"DeleteOnTermination\": true
            }
        },
        {
            \"DeviceName\": \"/dev/xvdb\",
            \"Ebs\": {
                \"VolumeSize\": ${DATA_VOL_GB},
                \"VolumeType\": \"gp3\",
                \"DeleteOnTermination\": false
            }
        }
    ]" \
    --tag-specifications "
        ResourceType=instance,Tags=[
            {Key=Name,Value=${APP_NAME}},
            {Key=Project,Value=${APP_NAME}}
        ]
        ResourceType=volume,Tags=[
            {Key=Project,Value=${APP_NAME}}
        ]" \
    --query 'Instances[0].InstanceId' \
    --output text)

echo "    Instance launched: ${INSTANCE_ID}"
echo "    Waiting for it to reach 'running' state (takes ~30s)..."

aws ec2 wait instance-running \
    --instance-ids "${INSTANCE_ID}" \
    --region "${REGION}"

PUBLIC_IP=$(aws ec2 describe-instances \
    --instance-ids "${INSTANCE_ID}" \
    --region "${REGION}" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' \
    --output text)

echo "    Instance running  ✓"
echo "    Public IP: ${PUBLIC_IP}"

# ── Wait for SSH to be ready ──────────────────────────────────────────────────
echo ""
echo "==> [5/5] Waiting for SSH to be ready..."
for i in $(seq 1 30); do
    if ssh -o StrictHostKeyChecking=no \
           -o ConnectTimeout=5 \
           -o BatchMode=yes \
           -i "${KEY_PATH}" \
           "ec2-user@${PUBLIC_IP}" "echo ok" &>/dev/null; then
        echo "    SSH ready  ✓"
        break
    fi
    printf "    Attempt %d/30...\r" "${i}"
    sleep 5
    if [ "${i}" -eq 30 ]; then
        echo "    SSH not ready yet — try manually in a minute."
    fi
done

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo "============================================================"
echo " Instance ready!"
echo "============================================================"
echo ""
echo " Instance ID:  ${INSTANCE_ID}"
echo " Public IP:    ${PUBLIC_IP}"
echo " Key:          ${KEY_PATH}"
echo ""
echo " Next — run these commands from your Mac:"
echo ""
echo "   # 1. Copy your code to the server"
echo "   rsync -av -e \"ssh -i ${KEY_PATH}\" \\"
echo "     --exclude='.env' --exclude='ui/node_modules' --exclude='ui/dist' --exclude='__pycache__' --exclude='.git' \\"
echo "     $(pwd)/ ec2-user@${PUBLIC_IP}:/opt/stockfinder/"
echo ""
echo "   # 2. SSH in"
echo "   ssh -i ${KEY_PATH} ec2-user@${PUBLIC_IP}"
echo ""
echo "   # 3. On the server — run setup (takes ~3 min)"
echo "   sudo bash /opt/stockfinder/scripts/setup-ec2.sh"
echo ""
echo "   # 4. Create your .env with real API keys"
echo "   cp /opt/stockfinder/.env.example /opt/stockfinder/.env"
echo "   nano /opt/stockfinder/.env"
echo ""
echo "   # 5. Deploy"
echo "   sudo bash /opt/stockfinder/scripts/deploy.sh"
echo ""
echo " App will be at:  http://${PUBLIC_IP}/"
echo ""
echo " To stop/terminate later:"
echo "   aws ec2 stop-instances --instance-ids ${INSTANCE_ID} --region ${REGION}"
echo "   aws ec2 terminate-instances --instance-ids ${INSTANCE_ID} --region ${REGION}"
echo ""
