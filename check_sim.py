import asyncio
from asyncua import Client

URL = "opc.tcp://127.0.0.1:4840/kcnf/"

async def main():
    async with Client(URL) as c:
        idx = await c.get_namespace_index("urn:kcnf:sim")
        hb = c.get_node(f"ns={idx};s=Sim/Heartbeat")
        print("namespace index:", idx)
        for _ in range(3):
            print("heartbeat:", await hb.read_value())
            await asyncio.sleep(1)

asyncio.run(main())
