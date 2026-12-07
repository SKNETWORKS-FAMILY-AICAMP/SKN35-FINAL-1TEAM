"""네트워크 없이 S3 버전·조건부 쓰기·삭제 실패를 재현하는 테스트 저장소."""

import hashlib
import io
from itertools import count

from botocore.exceptions import ClientError


class FakeS3Client:
    def __init__(self):
        self.objects = {}
        self.calls = []
        self.sequence = count(1)
        self.versioning = "Enabled"
        self.delete_failure = False

    @staticmethod
    def error(code, operation):
        raise ClientError({"Error": {"Code": code, "Message": code}}, operation)

    def _current(self, key, version_id=None):
        versions = self.objects.get(key, [])
        found = next((v for v in reversed(versions) if version_id is None or v["VersionId"] == version_id), None)
        if found is None or found["marker"]:
            self.error("NoSuchKey", "GetObject")
        return found

    def _write(self, key, data, **kwargs):
        version = {"Key": key, "VersionId": str(next(self.sequence)), "data": data,
                   "ETag": hashlib.sha256(data).hexdigest(), "marker": False}
        self.objects.setdefault(key, []).append(version)
        return {"VersionId": version["VersionId"], "ETag": version["ETag"]}

    def get_bucket_versioning(self, **kwargs):
        return {"Status": self.versioning}

    def head_object(self, **kwargs):
        self.calls.append(("head_object", kwargs))
        v = self._current(kwargs["Key"])
        return {"VersionId": v["VersionId"], "ETag": v["ETag"], "ContentLength": len(v["data"])}

    def get_object(self, **kwargs):
        self.calls.append(("get_object", kwargs))
        return {"Body": io.BytesIO(self._current(kwargs["Key"])["data"])}

    def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs.copy()))
        if kwargs.get("IfNoneMatch") == "*" and (self.objects.get(kwargs["Key"]) or [{}])[-1].get("data") is not None:
            self.error("PreconditionFailed", "PutObject")
        data = kwargs["Body"].read()
        assert kwargs["ContentLength"] == len(data)
        return self._write(kwargs["Key"], data)

    def copy_object(self, **kwargs):
        self.calls.append(("copy_object", kwargs))
        if kwargs.get("IfNoneMatch") == "*" and (self.objects.get(kwargs["Key"]) or [{}])[-1].get("data") is not None:
            self.error("PreconditionFailed", "CopyObject")
        src = kwargs["CopySource"]
        v = self._current(src["Key"], src.get("VersionId"))
        if kwargs.get("CopySourceIfMatch") != v["ETag"]:
            self.error("PreconditionFailed", "CopyObject")
        return self._write(kwargs["Key"], v["data"])

    def delete_object(self, **kwargs):
        self.calls.append(("delete_object", kwargs))
        key = kwargs["Key"]
        if "VersionId" in kwargs:
            self.objects[key] = [v for v in self.objects.get(key, []) if v["VersionId"] != kwargs["VersionId"]]
        else:
            self.objects.setdefault(key, []).append({"Key": key, "VersionId": str(next(self.sequence)), "marker": True})
        return {}

    def delete_objects(self, **kwargs):
        self.calls.append(("delete_objects", kwargs))
        if self.delete_failure:
            return {"Errors": [{"Code": "AccessDenied"}]}
        for item in kwargs["Delete"]["Objects"]:
            self.delete_object(Bucket=kwargs["Bucket"], **item)
        return {}

    def get_paginator(self, operation):
        assert operation == "list_object_versions"
        return self

    def paginate(self, **kwargs):
        versions = [v for key, items in self.objects.items() if key.startswith(kwargs["Prefix"]) for v in items]
        for start in range(0, len(versions), 2):
            page = versions[start:start + 2]
            yield {"Versions": [v for v in page if not v["marker"]],
                   "DeleteMarkers": [v for v in page if v["marker"]]}
