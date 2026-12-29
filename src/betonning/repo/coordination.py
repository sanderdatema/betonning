"""Advisory coordination metadata for ticket planning."""
from __future__ import annotations

import json

from . import states


def get(conn, item_id):
    row = conn.execute("SELECT * FROM item_coordination WHERE item_id=?", (item_id,)).fetchone()
    if row is None:
        return None
    return {"owner": row["owner"], "scope": row["scope"],
            "files": json.loads(row["files_json"]),
            "interface_version": row["interface_version"],
            "integration_status": row["integration_status"]}


def save(conn, item_id, data):
    conn.execute("""INSERT INTO item_coordination
        (item_id,owner,scope,files_json,interface_version,integration_status)
        VALUES (?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET
        owner=excluded.owner, scope=excluded.scope, files_json=excluded.files_json,
        interface_version=excluded.interface_version, integration_status=excluded.integration_status""",
        (item_id, data["owner"], data["scope"], json.dumps(data["files"]),
         data["interface_version"], data["integration_status"]))


def overlaps(conn, item, files, interface_version):
    rows = conn.execute("""SELECT c.*, i.seq, i.title, s.name AS state, s.grp, p.key
        FROM item_coordination c JOIN items i ON i.id=c.item_id
        JOIN projects p ON p.id=i.project_id LEFT JOIN states s ON s.id=i.state_id
        WHERE i.project_id=? AND i.id<>? AND i.archived_at IS NULL
        ORDER BY i.seq""", (item["project_id"], item["id"]))
    wanted = set(files)
    result: list[dict] = []
    for row in rows:
        shared = sorted(wanted.intersection(json.loads(row["files_json"])))
        interface_match = bool(interface_version and interface_version == row["interface_version"])
        if shared or interface_match:
            if len(result) == 100:
                return result, True
            result.append({"ref": f"{row['key']}-{row['seq']}", "title": row["title"],
                           "state": row["state"], "closed": states.is_closed_group(row["grp"]),
                           "files": shared, "interface_match": interface_match,
                           "interface_version": row["interface_version"],
                           "interface_mismatch": bool(shared and interface_version and row["interface_version"]
                                                      and interface_version != row["interface_version"]),
                           "owner": row["owner"], "integration_status": row["integration_status"]})
    return result, False
