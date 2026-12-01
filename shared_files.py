import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobSasPermissions, BlobServiceClient, generate_blob_sas
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))
load_dotenv(Path(__file__).parent / ".venv" / ".env")

ACCOUNT_NAME = os.getenv("STORAGE_ACCOUNT_NAME", "rgprivateb6qpg9644")
CONTAINER_NAME = os.getenv("STORAGE_CONTAINER_NAME", "testck")
SAS_EXPIRY_HOURS = int(os.getenv("SAS_EXPIRY_HOURS", "1"))


def _get_service_client(account_name: str) -> BlobServiceClient:
    conn_str = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
    if conn_str:
        return BlobServiceClient.from_connection_string(conn_str)
    account_url = f"https://{account_name}.blob.core.windows.net"
    return BlobServiceClient(account_url, credential=DefaultAzureCredential())


def list_blob_urls(
    account_name: str = ACCOUNT_NAME,
    container_name: str = CONTAINER_NAME,
    expiry_hours: int = SAS_EXPIRY_HOURS,
) -> list[str]:
    """Return read-only SAS URLs for every blob in the container (public access is disabled)."""
    service = _get_service_client(account_name)
    container = service.get_container_client(container_name)

    start = datetime.now(timezone.utc) - timedelta(minutes=5)
    expiry = datetime.now(timezone.utc) + timedelta(hours=expiry_hours)

    account_key = getattr(service.credential, "account_key", None)
    # Without an account key (Entra ID auth), sign the SAS with a user delegation key instead.
    delegation_key = None if account_key else service.get_user_delegation_key(start, expiry)

    urls = []
    for blob in container.list_blobs():
        sas = generate_blob_sas(
            account_name=service.account_name,
            container_name=container_name,
            blob_name=blob.name,
            account_key=account_key,
            user_delegation_key=delegation_key,
            permission=BlobSasPermissions(read=True),
            start=start,
            expiry=expiry,
        )
        urls.append(f"{container.get_blob_client(blob.name).url}?{sas}")
    return urls


if __name__ == "__main__":
    urls = list_blob_urls()
    print(f"Found {len(urls)} file(s) in '{CONTAINER_NAME}' (SAS valid for {SAS_EXPIRY_HOURS}h):")
    for url in urls:
        print(url)
