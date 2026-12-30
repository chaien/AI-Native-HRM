"""uv run python tests/lifecycle/run.py [--html docs/kich-ban-vong-doi.html]"""

import argparse
import asyncio
import sys

from scenario import Failed, Scenario, run
from stack import Stack, date, missing


def play(echo=print) -> Scenario:
    st = Stack()
    t = Scenario(st, echo)

    async def go():
        await run(t)
        t.catalog = {u: await st.tools(u) for u in ("nvkd", "truongkd", "hrkd", "cnb", "giamdoc", "tonggd", "quyen1", "quyen2", "kiemtoan", "system")}

    try:
        st.start(date(2027, 2, 22))
        asyncio.run(go())
    finally:
        st.stop()
    return t


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Chạy kịch bản vòng đời một nhân viên trên hệ thống tạm, đồng hồ giả")
    p.add_argument("--html", help="Ghi biên bản chạy ra tệp HTML")
    a = p.parse_args()
    if why := missing():
        sys.exit(f"Không chạy được: {why}")
    try:
        t = play()
    except Failed as e:
        sys.exit(f"\nKHÔNG ĐẠT. {e}")
    print(f"\nĐẠT cả {len(t.steps)} bước; dùng {len(t.st.used)}/{len(set().union(*t.catalog.values()))} chức năng.")
    if a.html:
        from report import write
        write(t, a.html)
