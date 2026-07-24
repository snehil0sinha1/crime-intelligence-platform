"""FUNCTION 6 — api
Catalyst component: Advanced I/O Function (Python) — the REST layer the hosted
dashboard calls. Protect with Catalyst Authentication (see README section 8);
routes marked IO_ONLY additionally require the 'InvestigatingOfficer' role and
write an AccessAudit row on every de-anonymisation.

Routes (GET unless noted):
  /lookups                     -> district / crime-head / sub-head / station name maps
  /stats?district=&month=      -> AggCrimeStats slices for the Command View
  /alerts                      -> active TrendAlert rows (red zones)
  /hotspots?band=              -> HotspotCell rows + crime-type names for the heat layer
  /network?hash=               -> ego network + SECOND-DEGREE edges (neighbour-to-
                                  neighbour) so real rings are distinguishable from
                                  query-artifact stars; nodes carry CommunityID
  /riskscore                   -> QuickML RiskScore predictions, highest first
  /gaps                        -> SerialGap audit rows
  /scorecard                   -> ValidationScore (the closing slide)
  /resolve?hash=   [IO_ONLY]   -> underlying Accused rows for one hash + audit log
"""
from __future__ import annotations

import json
import re

from common.db import insert_rows, zcql_all


def _rows(app, query: str) -> list[dict]:
    return list(zcql_all(app, query))


_HEX = re.compile(r"^[0-9a-fA-F]{6,64}$")


def _safe_hash(value: str) -> str | None:
    """PersonHash values are hex SHA-256 (or a hex prefix). Anything else is
    rejected rather than interpolated into ZCQL — these params come straight
    from the browser."""
    v = str(value or "").strip()
    return v if _HEX.match(v) else None


def _in_clause(values) -> str:
    """Render a ZCQL IN list. Values must already be validated."""
    return "','".join(sorted(set(values)))


def _lookups(app) -> dict:
    """District, crime-head and sub-head name maps, fetched in 3 queries."""
    districts = {int(r["DistrictID"]): r["DistrictName"]
                 for r in _rows(app, "SELECT DistrictID, DistrictName FROM District")}
    heads = {int(r["CrimeHeadID"]): r["CrimeGroupName"]
             for r in _rows(app, "SELECT CrimeHeadID, CrimeGroupName FROM CrimeHead")}
    subs = {}
    for r in _rows(app, "SELECT CrimeSubHeadID, CrimeHeadName, CrimeHeadID FROM CrimeSubHead"):
        subs[int(r["CrimeSubHeadID"])] = {"name": r["CrimeHeadName"],
                                          "head_id": int(r["CrimeHeadID"])}
    stations = {}
    # Only actual police stations (not district offices etc.). Unit.TypeID = 1
    # is the police-station type per the generator's UnitType seed. Without this
    # filter, "District Office" rows crowd out real stations at the ZCQL page
    # boundary and low UnitIDs get dropped from the response.
    for r in _rows(app, "SELECT UnitID, UnitName, DistrictID, TypeID FROM Unit "
                        "WHERE Active = 1"):
        stations[int(r["UnitID"])] = {"name": r["UnitName"],
                                      "district_id": int(r["DistrictID"] or 0),
                                      "type_id": int(r["TypeID"] or 0)}
    return {"districts": districts, "heads": heads, "subheads": subs,
            "stations": stations}


def handle(app, path: str, params: dict, user: dict | None = None) -> dict:
    
    if path == "/lookups":
        lk = _lookups(app)
        return {
            "districts": [{"id": k, "name": v} for k, v in sorted(lk["districts"].items())],
            "heads": [{"id": k, "name": v} for k, v in sorted(lk["heads"].items())],
            "subheads": [{"id": k, "name": v["name"], "head_id": v["head_id"]}
                          for k, v in sorted(lk["subheads"].items())],
            "stations": [{"id": k, "name": v["name"], "district_id": v["district_id"]}
                          for k, v in sorted(lk["stations"].items())],
        }

    if path == "/stats":
        where = []
        if params.get("district"):
            where.append(f"DistrictID = {int(params['district'])}")
        month = params.get("CrimeMonth") or params.get("month")
        if month:
            where.append(f"CrimeMonth = '{month[:7]}'")
        q = "SELECT * FROM AggCrimeStats" + (" WHERE " + " AND ".join(where) if where else "")
        return {"data": _rows(app, q)}

    if path == "/alerts":

        # Build lookup maps
        districts = {
            int(r["DistrictID"]): r["DistrictName"]
            for r in _rows(
                app,
                "SELECT DistrictID, DistrictName FROM District"
            )
        }

        crime_types = {
            int(r["CrimeSubHeadID"]): r["CrimeHeadName"]
            for r in _rows(
                app,
                "SELECT CrimeSubHeadID, CrimeHeadName FROM CrimeSubHead"
            )
        }

        alerts = _rows(
            app,
            "SELECT * FROM TrendAlert "
            "WHERE Status IN ('ACTIVE','RECENT')"
        )

        for alert in alerts:
            district_id = int(alert["DistrictID"])
            crime_id = int(alert["CrimeSubHeadID"])

            alert["DistrictName"] = districts.get(district_id, str(district_id))
            alert["CrimeHeadName"] = crime_types.get(crime_id, str(crime_id))


        return {"data": alerts}

    if path == "/hotspots":
        q = "SELECT * FROM HotspotCell"
        if params.get("band"):
            q += f" WHERE HourBand = {int(params['band'])}"
        rows = _rows(app, q)
        subs = _lookups(app)["subheads"]
        for r in rows:
            sid = int(r.get("CrimeSubHeadID", 0) or 0)
            r["CrimeTypeName"] = subs.get(sid, {}).get("name", str(sid))
        return {"data": rows}

    if path == "/network":
        h = _safe_hash(params.get("hash", ""))
        if not h:
            return {"error": "invalid hash", "status": 400}

        # First degree: every edge touching the traced person.
        edges = _rows(app, f"SELECT * FROM PersonEdge WHERE HashA = '{h}' OR HashB = '{h}'")
        neighbours = {e["HashB"] if e["HashA"] == h else e["HashA"] for e in edges}
        neighbours = {n for n in (_safe_hash(x) for x in neighbours) if n}
        neighbours = set(sorted(neighbours)[:60])          # keep the IN clause sane

        # Second degree: edges BETWEEN the neighbours. Without these every trace
        # renders as a star (an artifact of the query, not a finding) and a real
        # ring is indistinguishable from someone who co-offended with strangers.
        if neighbours:
            nb = _in_clause(neighbours)
            edges += _rows(app, "SELECT * FROM PersonEdge "
                                f"WHERE HashA IN ('{nb}') AND HashB IN ('{nb}')")

        # Nodes in ONE query instead of one-per-neighbour (the old loop issued up
        # to 51 round trips and was timing out).
        node_hashes = neighbours | {h}
        stats = _rows(app, "SELECT * FROM PersonStats "
                           f"WHERE PersonHash IN ('{_in_clause(node_hashes)}')")

        # Community makeup of what is on screen — the gang-detection claim, shown.
        communities: dict = {}
        for s in stats:
            cid = s.get("CommunityID") or "?"
            communities[cid] = communities.get(cid, 0) + 1
        focus = next((s for s in stats if s.get("PersonHash") == h), {})

        return {
            "edges": edges,
            "nodes": stats,
            "focus": {"PersonHash": h,
                      "CaseCount": focus.get("CaseCount"),
                      "Degree": focus.get("Degree"),
                      "CommunityID": focus.get("CommunityID")},
            "communities": [{"id": k, "size": v} for k, v in
                            sorted(communities.items(), key=lambda kv: -kv[1])],
            "second_degree_edges": max(len(edges) - len(neighbours), 0),
        }

    if path == "/gaps":
        return {"data": _rows(app, "SELECT * FROM SerialGap")}

    if path == "/scorecard":
        return {"data": _rows(app, "SELECT * FROM ValidationScore")}

    if path == "/resolve":
        if (user or {}).get("role_name") != "InvestigatingOfficer":
            return {"error": "forbidden", "status": 403}

        person_hash = _safe_hash(params.get("hash"))
        if not person_hash:
            return {"error": "missing or malformed hash", "status": 400}

        insert_rows(app, "AccessAudit", [{
            "UserID": user["user_id"],
            "PersonHash": person_hash,
            "Reason": params.get("reason", "unspecified")
        }])

        return {
            "data": _rows(
                app,
                f"SELECT * FROM Accused WHERE PersonHash = '{person_hash}'"
            )
        }
    if path == "/riskscore":
        rows = _rows(app, "SELECT * FROM RiskScore ORDER BY Probability DESC")

        # Enrich server-side. /lookups pagination on Unit has proven flaky in
        # this deployment, so instead of relying on the full lookup map, query
        # ONLY the stations RiskScore references (~450 unique IDs), batched in
        # IN-clauses of 50 to stay under any query-length ceiling.
        station_ids = sorted({int(r["PoliceStationID"]) for r in rows
                              if r.get("PoliceStationID") is not None})
        stations: dict = {}
        for i in range(0, len(station_ids), 50):
            batch = ",".join(str(x) for x in station_ids[i:i + 50])
            for u in _rows(app, "SELECT UnitID, UnitName, DistrictID FROM Unit "
                                f"WHERE UnitID IN ({batch})"):
                stations[int(u["UnitID"])] = u

        districts = {int(d["DistrictID"]): d["DistrictName"] for d in
                     _rows(app, "SELECT DistrictID, DistrictName FROM District")}

        head_ids = sorted({int(r["CrimeHeadID"]) for r in rows
                           if r.get("CrimeHeadID") is not None})
        heads: dict = {}
        if head_ids:
            batch = ",".join(str(x) for x in head_ids)
            for h in _rows(app, "SELECT CrimeHeadID, CrimeGroupName FROM CrimeHead "
                                f"WHERE CrimeHeadID IN ({batch})"):
                heads[int(h["CrimeHeadID"])] = h["CrimeGroupName"]

        for r in rows:
            sid = int(r.get("PoliceStationID") or 0)
            hid = int(r.get("CrimeHeadID") or 0)
            st = stations.get(sid)
            r["StationName"] = st["UnitName"] if st else f"PS-{sid}"
            r["DistrictName"] = (districts.get(int(st["DistrictID"] or 0), "n/a")
                                 if st else "n/a")
            r["CrimeHeadName"] = heads.get(hid, f"Group {hid}")

        return {"data": rows}

    return {"error": "not_found", "status": 404}