"""Turn an Ignition tag export (JSON) back into the instances CSV.

Usage (from C:\\kcnf, in the venv):
    python tools\\export_to_csv.py ignition\\tags\\KCNF.json tools\\instances_from_export.csv

Export the KCNF folder first (Tag Browser -> right-click KCNF -> Export -> JSON).
Only UDT instances are written; plain tags are skipped. Nested instances inside
a UDT (the Motor in each Former) are skipped too, because the Former creates them.
"""
import csv
import json
import sys

COLUMNS = ["UDT", "DevicePath", "Description", "Area", "HiHi_Limit"]


def param_value(p):
    """Parameter values export either as {"value": x} or as a bare value."""
    return p.get("value", "") if isinstance(p, dict) else p


def walk(tags, rows):
    for tag in tags:
        if tag.get("tagType") == "UdtInstance":
            params = tag.get("parameters", {})
            rows.append({
                "UDT": tag.get("typeId", ""),
                "DevicePath": param_value(params.get("DevicePath", "")),
                "Description": param_value(params.get("Description", "")),
                "Area": param_value(params.get("Area", "")),
                "HiHi_Limit": param_value(params.get("HiHi_Limit", "")),
            })
            # don't descend: anything inside is a member or a nested UDT
        elif tag.get("tagType") == "Folder":
            walk(tag.get("tags", []), rows)


def main(json_path, csv_path):
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    top = data["tags"] if "tags" in data and "name" not in data else [data]
    rows = []
    walk(top, rows)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print("Wrote %d instances to %s" % (len(rows), csv_path))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
