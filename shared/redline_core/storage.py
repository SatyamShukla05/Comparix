"""Storage abstraction: local disk by default, S3-compatible (AWS S3 / MinIO / R2) when s3_bucket is set."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from fastapi.responses import FileResponse, RedirectResponse, Response


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root)

    def _p(self, job_id: str, name: str) -> Path:
        return self.root / job_id / name

    def put_file(self, job_id: str, name: str, src: str) -> None:
        dst = self._p(job_id, name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with open(src, "rb") as a, open(dst, "wb") as b:
            while chunk := a.read(1 << 20):
                b.write(chunk)

    def put_bytes(self, job_id: str, name: str, data: bytes) -> None:
        dst = self._p(job_id, name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)

    def download(self, job_id: str, name: str, dst: str) -> None:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        self.put_file_to(self._p(job_id, name), dst)

    def get_bytes(self, job_id: str, name: str) -> bytes:
        return self._p(job_id, name).read_bytes()

    def delete(self, job_id: str, name: str) -> None:
        self._p(job_id, name).unlink(missing_ok=True)

    def delete_prefix(self, job_id: str) -> None:
        folder = self.root / job_id
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def put_file_to(src: Path, dst: str) -> None:
        Path(dst).write_bytes(src.read_bytes())

    def usage(self) -> tuple[int, int]:
        """(total bytes, number of report.pdf files)"""
        size = reports = 0
        if self.root.exists():
            for f in self.root.rglob("*"):
                if f.is_file():
                    size += f.stat().st_size
                    reports += f.name == "report.pdf"
        return size, reports

    def response(self, job_id: str, name: str, download: bool = False, as_name: str | None = None) -> Response | None:
        p = self._p(job_id, name)
        if not p.exists():
            return None
        return FileResponse(p, filename=(as_name or name) if download else None)


class S3Storage:
    def __init__(
        self,
        bucket: str,
        endpoint: str | None = None,
        region: str = "us-east-1",
        access_key: str | None = None,
        secret_key: str | None = None,
    ):
        import boto3

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
        )

    def _k(self, job_id: str, name: str) -> str:
        return f"{job_id}/{name}"

    def put_file(self, job_id: str, name: str, src: str) -> None:
        self.client.upload_file(src, self.bucket, self._k(job_id, name))

    def put_bytes(self, job_id: str, name: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=self._k(job_id, name), Body=data)

    def download(self, job_id: str, name: str, dst: str) -> None:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        self.client.download_file(self.bucket, self._k(job_id, name), dst)

    def get_bytes(self, job_id: str, name: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=self._k(job_id, name))["Body"].read()

    def delete(self, job_id: str, name: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self._k(job_id, name))

    def delete_prefix(self, job_id: str) -> None:
        prefix = f"{job_id}/"
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objs})

    def usage(self) -> tuple[int, int]:
        size = reports = 0
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket):
            for o in page.get("Contents", []):
                size += o["Size"]
                reports += o["Key"].endswith("/report.pdf")
        return size, reports

    def response(self, job_id: str, name: str, download: bool = False, as_name: str | None = None) -> Response | None:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._k(job_id, name))
        except Exception:  # noqa: BLE001
            return None
        params = {"Bucket": self.bucket, "Key": self._k(job_id, name)}
        if download:
            params["ResponseContentDisposition"] = f'attachment; filename="{as_name or name}"'
        return RedirectResponse(self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=600))


def make_storage(
    storage_dir: str = "./data/storage",
    s3_bucket: str | None = None,
    s3_endpoint: str | None = None,
    s3_region: str = "us-east-1",
    s3_access_key: str | None = None,
    s3_secret_key: str | None = None,
) -> LocalStorage | S3Storage:
    if s3_bucket:
        return S3Storage(
            bucket=s3_bucket,
            endpoint=s3_endpoint,
            region=s3_region,
            access_key=s3_access_key,
            secret_key=s3_secret_key,
        )
    return LocalStorage(storage_dir)
