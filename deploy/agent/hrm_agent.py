"""Đo CPU, RAM, ổ đĩa của máy đang chạy và gửi về màn hình vận hành mỗi phút. Dùng cho Linux; máy Windows dùng hrm_agent.ps1.

    pip install psutil
    HRM_AGENT_URL=https://van-hanh.congty.vn HRM_AGENT_NAME=may-cham-cong HRM_AGENT_TOKEN=... python hrm_agent.py

Chỉ gửi ba con số phần trăm và tên máy. Không nhận lệnh từ ngoài, không mở cổng.
"""

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import psutil

SKIP = {"squashfs", "iso9660", "cdfs", "udf", "tmpfs", "devtmpfs", "overlay", ""}


def disk() -> float:
    """Phần trăm đã dùng của phân vùng đầy nhất."""
    used = []
    for p in psutil.disk_partitions(all=False):
        if p.fstype.lower() in SKIP or "cdrom" in p.opts:
            continue
        try:
            used.append(psutil.disk_usage(p.mountpoint).percent)
        except OSError:  # ổ rời đã rút, không có quyền đọc
            continue
    return max(used) if used else psutil.disk_usage(os.path.abspath(os.sep)).percent


def main() -> None:
    url, name, token = (os.environ.get(f"HRM_AGENT_{k}", "") for k in ("URL", "NAME", "TOKEN"))
    u = urlsplit(url)
    if not name or not token or (u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1")):
        sys.exit("Cần HRM_AGENT_URL (https), HRM_AGENT_NAME và HRM_AGENT_TOKEN.")
    every = float(os.environ.get("HRM_AGENT_SECONDS", "60"))
    psutil.cpu_percent()  # lần đo đầu chỉ làm mốc
    while True:
        time.sleep(every)
        try:
            body = json.dumps({"server": name, "cpu": psutil.cpu_percent(), "mem": psutil.virtual_memory().percent, "disk": disk()}).encode()
            req = urllib.request.Request(url.rstrip("/") + "/api/metrics", body, {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=15).close()
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:  # máy chủ vận hành tạm hỏng thì lần sau gửi tiếp
            print(f"Chưa gửi được: {e}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
