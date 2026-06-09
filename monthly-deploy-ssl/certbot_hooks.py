import argparse
import os
import sys
import time

from tencentcloud.common import credential
from tencentcloud.common.exception.tencent_cloud_sdk_exception import TencentCloudSDKException
from tencentcloud.dnspod.v20210323 import dnspod_client
from tencentcloud.dnspod.v20210323 import models as dnspod_models
from tencentcloud.ssl.v20191205 import models as ssl_models
from tencentcloud.ssl.v20191205 import ssl_client


# --- 配置区 ---
def _require_env(name):
    value = os.getenv(name)
    if not value:
        print(f"Missing required environment variable: {name}")
        sys.exit(1)
    return value


# DNS (DNSPod) 鉴权，用于 certbot DNS-01 验证
DNS_SECRET_ID = _require_env("DNS_SECRET_ID")
DNS_SECRET_KEY = _require_env("DNS_SECRET_KEY")

# SSL 鉴权，用于上传与部署证书
SSL_SECRET_ID = _require_env("SSL_SECRET_ID")
SSL_SECRET_KEY = _require_env("SSL_SECRET_KEY")

DOMAIN_NAME = _require_env("DOMAIN_NAME")  # 证书对应的域名

# COS 详细配置
COS_REGION = _require_env("COS_REGION")  # COS 实际地域
COS_BUCKET = _require_env("COS_BUCKET")  # 桶全称
COS_DOMAIN = _require_env("COS_DOMAIN")  # 自定义域名
# --------------


def get_dnspod_client():
    cred = credential.Credential(DNS_SECRET_ID, DNS_SECRET_KEY)
    return dnspod_client.DnspodClient(cred, "")


def get_ssl_client():
    cred = credential.Credential(SSL_SECRET_ID, SSL_SECRET_KEY)
    return ssl_client.SslClient(cred, "ap-beijing")


def get_domain_info(full_domain):
    # 处理通配符和多级域名
    # 假设证书是 *.example.com 或 example.com，CERTBOT_DOMAIN 都是 example.com
    # 核心逻辑是找到主域名和主机记录
    parts = full_domain.split(".")
    if len(parts) >= 2:
        domain = ".".join(parts[-2:])
        sub_domain = "_acme-challenge"
        if len(parts) > 2:
            sub_domain = "_acme-challenge." + ".".join(parts[:-2])
        return domain, sub_domain
    return full_domain, "_acme-challenge"


def create_txt_record():
    domain_name = os.getenv("CERTBOT_DOMAIN")
    validation_code = os.getenv("CERTBOT_VALIDATION")
    main_domain, sub_domain = get_domain_info(domain_name)

    client = get_dnspod_client()
    req = dnspod_models.CreateRecordRequest()
    req.Domain = main_domain
    req.RecordType = "TXT"
    req.RecordLine = "默认"
    req.Value = validation_code
    req.SubDomain = sub_domain

    try:
        client.CreateRecord(req)
        print(f"Successfully created TXT record for {sub_domain}.{main_domain}")
        # 等待 DNS 生效，建议 20-30 秒
        time.sleep(20)
    except TencentCloudSDKException as err:
        print(err)
        sys.exit(1)


def delete_txt_record():
    domain_name = os.getenv("CERTBOT_DOMAIN")
    main_domain, sub_domain = get_domain_info(domain_name)

    client = get_dnspod_client()

    # 1. 先找到对应的 RecordId
    list_req = dnspod_models.DescribeRecordListRequest()
    list_req.Domain = main_domain
    list_req.Subdomain = sub_domain

    try:
        resp = client.DescribeRecordList(list_req)
        for record in resp.RecordList:
            if record.Type == "TXT":
                # 2. 删除记录
                del_req = dnspod_models.DeleteRecordRequest()
                del_req.Domain = main_domain
                del_req.RecordId = record.RecordId
                client.DeleteRecord(del_req)
                print(f"Deleted record {record.RecordId}")
    except TencentCloudSDKException as err:
        print(err)


def cleanup_expired_certs(client):
    """搜索并删除所有已过期的上传证书"""
    print("Starting cleanup of expired certificates...")
    try:
        req = ssl_models.DescribeCertificatesRequest()
        # 状态码 3 表示已过期 (0审核中, 1已通过, 2失败, 3已过期...)
        req.CertificateStatus = [3]
        req.FilterSource = "upload"  # 只清理自己上传的，不碰腾讯云买的

        resp = client.DescribeCertificates(req)

        if not resp.Certificates:
            print("No expired certificates found.")
            return

        for cert in resp.Certificates:
            print(f"Deleting expired cert: {cert.CertificateId} ({cert.Domain})")
            del_req = ssl_models.DeleteCertificateRequest()
            del_req.CertificateId = cert.CertificateId
            try:
                client.DeleteCertificate(del_req)
                print(f"Successfully deleted {cert.CertificateId}")
            except TencentCloudSDKException as e:
                # 如果证书仍被云资源引用，即使过期也可能删除失败，这里做跳过处理
                print(f"Failed to delete {cert.CertificateId}: {e.message}")

    except TencentCloudSDKException as err:
        print(f"Cleanup Error: {err}")


def upload_and_deploy():
    client = get_ssl_client()

    # 1. 读取新签发的证书文件
    cert_path = f"/etc/letsencrypt/live/{DOMAIN_NAME}/fullchain.pem"
    key_path = f"/etc/letsencrypt/live/{DOMAIN_NAME}/privkey.pem"

    with open(cert_path, "r") as f:
        cert_content = f.read()
    with open(key_path, "r") as f:
        key_content = f.read()

    # 2. 上传新证书
    print("Uploading new certificate...")
    upload_req = ssl_models.UploadCertificateRequest()
    upload_req.CertificatePublicKey = cert_content
    upload_req.CertificatePrivateKey = key_content
    upload_req.Alias = f"Auto-Renew-{DOMAIN_NAME}-{time.strftime('%Y%m%d')}"

    try:
        # 假设上传成功拿到了 new_cert_id
        upload_resp = client.UploadCertificate(upload_req)
        new_cert_id = upload_resp.CertificateId
        print(f"Upload Success! New Cert ID: {new_cert_id}")

        # --- 核心修改部分：拼接 InstanceId ---
        # 格式为: Region|Bucket|Domain
        cos_instance_id = f"{COS_REGION}|{COS_BUCKET}|{COS_DOMAIN}"
        print("Deploying to COS...")

        deploy_req = ssl_models.DeployCertificateInstanceRequest()
        deploy_req.CertificateId = new_cert_id
        deploy_req.ResourceType = "cos"
        deploy_req.Status = 1
        deploy_req.InstanceIdList = [cos_instance_id]  # 使用拼接后的格式

        client.DeployCertificateInstance(deploy_req)
        print("COS deployment task created successfully.")

        # 4. 执行清理任务：删除过期的旧证书
        cleanup_expired_certs(client)

    except TencentCloudSDKException as err:
        print(f"Workflow Error: {err}")


def main():
    parser = argparse.ArgumentParser(description="Certbot DNS hooks and certificate deployment for Tencent Cloud")
    parser.add_argument(
        "action",
        choices=["auth", "cleanup", "deploy"],
        help="auth: create DNS TXT record; cleanup: delete DNS TXT record; deploy: upload and deploy certificate",
    )
    args = parser.parse_args()

    if args.action == "auth":
        create_txt_record()
    elif args.action == "cleanup":
        delete_txt_record()
    elif args.action == "deploy":
        upload_and_deploy()


if __name__ == "__main__":
    main()
