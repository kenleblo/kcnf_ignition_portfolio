"""
KCNF OPC UA server.

Mirrors the model's point table into an OPC UA address space:
  - one Variable per point, NodeId = ns=<idx>;s=<path>  e.g. s=Line1/Former01/Motor/Running
  - folders for each path segment
  - writable points accept client writes (Ignition tag writes)

Each scan:  read client writes -> step model -> publish changed values.

Run:  python -m sim.server [--port 4840] [--scan 0.5]
Ignition OPC item path:  nsu=urn:kcnf:sim;s=Line1/Former01/Motor/Running
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal

from asyncua import Server, ua

from .model import Plant, f32

NAMESPACE_URI = "urn:kcnf:sim"

VT = {
    "Boolean": ua.VariantType.Boolean,
    "Int32": ua.VariantType.Int32,
    "Float": ua.VariantType.Float,
    "Double": ua.VariantType.Double,
    "String": ua.VariantType.String,
}

log = logging.getLogger("kcnf")


def _norm(dtype, value):
    """Value as the client will read it back (Float is 32-bit on the wire)."""
    return f32(value) if dtype == "Float" else value


async def build_address_space(server, idx, plant):
    folders = {}
    nodes = {}
    objects = server.nodes.objects

    async def folder_for(path):
        if not path:
            return objects
        if path in folders:
            return folders[path]
        parent_path, _, name = path.rpartition("/")
        parent = await folder_for(parent_path)
        f = await parent.add_folder(ua.NodeId(path, idx), ua.QualifiedName(name, idx))
        folders[path] = f
        return f

    for path, meta in plant.P.meta.items():
        parent_path, _, name = path.rpartition("/")
        parent = await folder_for(parent_path)
        value = plant.P.v[path]
        node = await parent.add_variable(ua.NodeId(path, idx),
                                         ua.QualifiedName(name, idx),
                                         ua.Variant(value, VT[meta.dtype]))
        if meta.writable:
            await node.set_writable()
        desc = f"{meta.desc} [{meta.units}]" if meta.units else meta.desc
        try:
            await node.write_attribute(
                ua.AttributeIds.Description,
                ua.DataValue(ua.Variant(ua.LocalizedText(desc), ua.VariantType.LocalizedText)))
        except Exception:          # description is cosmetic; never fail startup on it
            pass
        nodes[path] = node
    return nodes


async def scan_loop(plant, nodes, scan_s, stop: asyncio.Event, max_scans=None):
    P = plant.P
    writable = [p for p, m in P.meta.items() if m.writable]
    published = {p: _norm(P.meta[p].dtype, P.v[p]) for p in P.meta}
    scans = 0
    while not stop.is_set():
        # 1. pick up client writes (value differs from what we last published)
        for path in writable:
            val = await nodes[path].read_value()
            if _norm(P.meta[path].dtype, val) != published[path]:
                try:
                    P.v[path] = P.coerce(path, val)
                    log.info("write %s = %r", path, val)
                except (TypeError, ValueError):
                    log.warning("bad write %s = %r", path, val)
                published[path] = _norm(P.meta[path].dtype, P.v[path])

        # 2. advance the process
        plant.step(scan_s)

        # 3. publish what changed
        for path, node in nodes.items():
            meta = P.meta[path]
            val = _norm(meta.dtype, P.v[path])
            if val != published[path]:
                await node.write_value(ua.Variant(P.v[path], VT[meta.dtype]))
                published[path] = val

        scans += 1
        if max_scans is not None and scans >= max_scans:
            break
        try:
            await asyncio.wait_for(stop.wait(), timeout=scan_s)
        except asyncio.TimeoutError:
            pass


async def main(port=4840, scan_s=0.5, seed=None, max_scans=None, host="0.0.0.0"):
    plant = Plant(seed=seed)
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://{host}:{port}/kcnf/")
    server.set_server_name("Ken's Chicken Nugget Factory Simulator")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    idx = await server.register_namespace(NAMESPACE_URI)
    nodes = await build_address_space(server, idx, plant)
    log.info("address space: %d variables, namespace %s = ns=%d",
             len(nodes), NAMESPACE_URI, idx)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):   # Windows
            pass

    async with server:
        log.info("serving on opc.tcp://<host>:%d/kcnf/  (scan %.2f s)", port, scan_s)
        await scan_loop(plant, nodes, scan_s, stop, max_scans)
    return plant, nodes


def cli():
    ap = argparse.ArgumentParser(description="KCNF OPC UA plant simulator")
    ap.add_argument("--host", default="0.0.0.0",
                    help="bind/advertised host (0.0.0.0 = all interfaces)")
    ap.add_argument("--port", type=int, default=4840)
    ap.add_argument("--scan", type=float, default=0.5, help="scan period, seconds")
    ap.add_argument("--seed", type=int, default=None, help="random seed (repeatable runs)")
    ap.add_argument("-v", "--verbose", action="store_true", help="log every client write")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("kcnf").setLevel(logging.INFO)
    try:
        asyncio.run(main(a.port, a.scan, a.seed, host=a.host))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    cli()
