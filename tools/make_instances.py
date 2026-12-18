"""Generate Ignition UDT instance JSON from a CSV table.

Usage (from C:\\kcnf, in the venv):
    python tools\\make_instances.py tools\\instances.csv ignition\\tags\\KCNF_instances.json

Then in the Designer: Tag Browser -> right-click KCNF -> Import Tags ->
choose the JSON -> collision policy "Ignore" (existing tags are left alone).

Runs on ordinary Python 3.10+ outside Ignition; standard library only.
Check the output against one of your own instance exports first: if Ignition's
format differs (field names, data type spellings), change make_instance().
"""
import csv
import json
import sys

# Which CSV columns become parameters for each UDT, and their Ignition data types.
# OPCServer is left out on purpose: instances inherit the definition's default.
UDT_PARAMS = {
    "KCNF_Motor":    {"DevicePath": "String", "Description": "String", "Area": "String"},
    "KCNF_Former":   {"DevicePath": "String", "Description": "String", "Area": "String"},
    "KCNF_TempLoop": {"DevicePath": "String", "Description": "String", "Area": "String",
                      "HiHi_Limit": "Float4"},
}


def make_instance(row):
    """Build one UdtInstance dict from one CSV row."""
    udt = row["UDT"]
    if udt not in UDT_PARAMS:
        raise ValueError("Unknown UDT %r in row %r" % (udt, row))
    params = {}
    for name, dtype in UDT_PARAMS[udt].items():
        raw = (row.get(name) or "").strip()
        if not raw:
            raise ValueError("%s needs %s (row: %s)" % (udt, name, row["DevicePath"]))
        value = float(raw) if dtype.startswith("Float") else raw
        params[name] = {"dataType": dtype, "value": value}
    return {
        "name": row["DevicePath"].split("/")[-1],   # last segment = instance name
        "typeId": udt,
        "tagType": "UdtInstance",
        "parameters": params,
        # No "tags" list: members come from the definition, so there are no overrides.
    }


def get_folder(children, name):
    """Find a child folder by name in a list of tags, creating it if needed."""
    for tag in children:
        if tag["name"] == name and tag["tagType"] == "Folder":
            return tag
    folder = {"name": name, "tagType": "Folder", "tags": []}
    children.append(folder)
    return folder


def build_tree(rows):
    """Nest instances in folders that mirror DevicePath (tag path = KCNF/ + DevicePath)."""
    root = []
    seen = set()
    for row in rows:
        path = row["DevicePath"].strip().strip("/")
        if path in seen:
            raise ValueError("Duplicate DevicePath: " + path)
        seen.add(path)
        row["DevicePath"] = path
        children = root
        for folder_name in path.split("/")[:-1]:      # every segment except the last
            children = get_folder(children, folder_name)["tags"]
        children.append(make_instance(row))
    return root


def main(csv_path, json_path):
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    tree = build_tree(rows)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"tags": tree}, f, indent=2)

    counts = {}
    for row in rows:
        counts[row["UDT"]] = counts.get(row["UDT"], 0) + 1
    print("Wrote %d instances to %s" % (len(rows), json_path))
    for udt, n in sorted(counts.items()):
        print("  %-14s %d" % (udt, n))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
