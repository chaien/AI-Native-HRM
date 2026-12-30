"""CPU, RAM, ổ đĩa của dịch vụ Google Cloud (Cloud Run, Cloud SQL), đọc từ Cloud Monitoring. Chỉ đọc; cần quyền roles/monitoring.viewer."""

import time
from datetime import UTC, datetime, timedelta

import httpx2

METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
# (chỉ số, tên số đo, nhãn chứa tên máy, nhóm, cách gộp 15 phút). Cloud Run trả phân bố theo từng phiên bản đang chạy nên lấy bách phân vị 99.
SERIES = [
    ("run.googleapis.com/container/cpu/utilizations", "cpu", "service_name", "Cloud Run", "ALIGN_PERCENTILE_99"),
    ("run.googleapis.com/container/memory/utilizations", "mem", "service_name", "Cloud Run", "ALIGN_PERCENTILE_99"),
    ("cloudsql.googleapis.com/database/cpu/utilization", "cpu", "database_id", "Cloud SQL", "ALIGN_MEAN"),
    ("cloudsql.googleapis.com/database/memory/utilization", "mem", "database_id", "Cloud SQL", "ALIGN_MEAN"),
    ("cloudsql.googleapis.com/database/disk/utilization", "disk", "database_id", "Cloud SQL", "ALIGN_MEAN"),
]


class CloudMetrics:
    def __init__(self, project: str, transport=None):
        self.project, self.transport = project, transport
        self.cached: tuple[float, list[dict]] | None = None

    async def servers(self) -> list[dict]:
        """Lỗi mạng hay thiếu quyền thì ném httpx2.HTTPError; nơi gọi báo lên màn hình."""
        if self.cached and time.monotonic() - self.cached[0] < 60:
            return self.cached[1]
        now = datetime.now(UTC)
        out: dict[str, dict] = {}
        async with httpx2.AsyncClient(timeout=10, transport=self.transport) as h:
            r = await h.get(METADATA, headers={"Metadata-Flavor": "Google"})
            r.raise_for_status()
            auth = {"Authorization": f"Bearer {r.json()['access_token']}"}
            for metric, key, label, group, aligner in SERIES:
                page = ""
                while True:
                    r = await h.get(f"https://monitoring.googleapis.com/v3/projects/{self.project}/timeSeries", headers=auth, params={
                        "filter": f'metric.type = "{metric}"', "interval.startTime": (now - timedelta(hours=24)).isoformat(), "interval.endTime": now.isoformat(),
                        "aggregation.alignmentPeriod": "900s", "aggregation.perSeriesAligner": aligner, **({"pageToken": page} if page else {})})
                    r.raise_for_status()
                    data = r.json()
                    for ts in data.get("timeSeries", []):
                        name = ts.get("resource", {}).get("labels", {}).get(label, "?").rpartition(":")[2]
                        pts = out.setdefault(f"{group}: {name}", {})
                        for p in ts["points"]:
                            at, v = p["interval"]["endTime"], round(float(p["value"].get("doubleValue", 0)) * 100, 1)
                            row = pts.setdefault(at, {"at": at})
                            row[key] = max(v, row.get(key, 0))  # nhiều phiên bản cùng tên: lấy bản tải nặng nhất
                    if not (page := data.get("nextPageToken", "")):
                        break
        servers = []
        for name, pts in sorted(out.items()):
            points = [pts[t] for t in sorted(pts)]
            current = {k: next((p[k] for p in reversed(points) if k in p), None) for k in ("cpu", "mem", "disk")}
            peak = {k: max((p[k] for p in points if k in p), default=None) for k in current}
            servers.append({"name": name, "peak": peak, "last": points[-1]["at"], "points": points, "current": current, "cpu_15m": current["cpu"], "cloud": True})
        self.cached = (time.monotonic(), servers)
        return servers
