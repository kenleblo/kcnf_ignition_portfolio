"""Dump every simulator point to points.csv (handy for building tags / docs).

Run:  python -m sim.export_points [out.csv]
"""
import csv
import sys

from .model import Plant


def main(out="points.csv"):
    p = Plant(seed=0)
    with open(out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["OPC_Item_Path", "Path", "DataType", "Writable", "Units",
                    "Description", "Device_Class", "Member", "Initial_Value"])
        for path, m in p.P.meta.items():
            w.writerow([f"nsu=urn:kcnf:sim;s={path}", path, m.dtype,
                        "RW" if m.writable else "R", m.units, m.desc, m.udt,
                        m.member, p.P.v[path]])
    print(f"wrote {len(p.P.meta)} points to {out}")


if __name__ == "__main__":
    main(*sys.argv[1:2])
