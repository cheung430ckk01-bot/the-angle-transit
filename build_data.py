import concurrent.futures
import datetime
import json
import math
import os
import re
import threading
import urllib.parse
import urllib.request

ORIGIN = {
    "nameTc": "The ANGLE 正門（巧明街 98 號）",
    "nameEn": "The ANGLE Main Entrance (98 How Ming Street)",
    "lat": 22.31278,
    "lon": 114.22145,
}

MTR_EXITS = [
    {
        "id": "MTR_KT_A2",
        "op": "MTR",
        "route": "觀塘站 A2",
        "nameTc": "港鐵觀塘站 A2 出口（apm／觀塘道）",
        "nameEn": "MTR Kwun Tong Station Exit A2",
        "lat": 22.31217,
        "lon": 114.22595,
        "destTc": "港鐵觀塘綫（調景嶺 ↔ 黃埔）",
        "destEn": "Kwun Tong Line",
    },
    {
        "id": "MTR_NTK_A",
        "op": "MTR",
        "route": "牛頭角站 A",
        "nameTc": "港鐵牛頭角站 A 出口（創紀之城）",
        "nameEn": "MTR Ngau Tau Kok Station Exit A",
        "lat": 22.31545,
        "lon": 114.21912,
        "destTc": "港鐵觀塘綫（調景嶺 ↔ 黃埔）",
        "destEn": "Kwun Tong Line",
    },
    {
        "id": "YMS_PTI",
        "op": "PTI",
        "route": "裕民坊總站",
        "nameTc": "裕民坊公共運輸交匯處（巴士／小巴總站）",
        "nameEn": "Yue Man Square Public Transport Interchange",
        "lat": 22.31375,
        "lon": 114.22545,
        "destTc": "多條巴士及專線小巴總站（KT²／YM²）",
        "destEn": "Multiple Bus & GMB Terminus",
    },
]

KMB_RADIUS_M = 450
CTB_RADIUS_M = 480
GMB_RADIUS_M = 480

CTB_PINNED_ROUTES = {
    "A22", "A29", "E22", "E22A", "E22C", "E22S", "E22X", "N29", "NA29",
    "601", "601P", "606", "606A", "606X", "608", "619", "619P", "619X",
    "641", "671", "671X", "690", "690S", "796S", "796P", "796X",
    "22", "22M", "N619", "N691", "N796",
}
CTB_AREA_RE = re.compile(r"觀塘|藍田|油塘|將軍澳|調景嶺|康城|秀茂坪|安達|寶達|鯉魚門|啟德|九龍灣|牛頭角|順利|順天")
GMB_STOP_RE = re.compile(
    r"巧明|創紀之城|觀塘|裕民坊|駿業|偉業|鴻圖|開源|牛頭角|物華|同仁|康寧|勵業|成業|The\s*ANGLE|How\s*Ming|Millennium|Kwun\s*Tong|Yue\s*Man|Tsun\s*Yip|Wai\s*Yip|Hung\s*To|Hoi\s*Yuen|Ngau\s*Tau\s*Kok",
    re.I,
)


def haversine(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def fetch_json(url, timeout=20, retries=2):
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last_err = e
    raise last_err


def clean_stop_tc(name):
    s = (name or "").strip()
    s = re.sub(r"\s*\([A-Z]{1,3}\d{2,4}\)\s*$", "", s)
    return s.strip()


def build_kmb(stops_out, routes_out, add_name):
    print("[KMB] Fetching stops, routes, route-stops...")
    stops_raw = fetch_json("https://data.etabus.gov.hk/v1/transport/kmb/stop/", timeout=30)["data"]
    routes_raw = fetch_json("https://data.etabus.gov.hk/v1/transport/kmb/route/", timeout=30)["data"]
    rs_raw = fetch_json("https://data.etabus.gov.hk/v1/transport/kmb/route-stop/", timeout=45)["data"]

    stop_map = {}
    near_ids = set()
    for s in stops_raw:
        sid = s["stop"]
        lat, lon = float(s["lat"]), float(s["long"])
        d = round(haversine(ORIGIN["lat"], ORIGIN["lon"], lat, lon))
        info = {
            "id": sid,
            "nameTc": clean_stop_tc(s.get("name_tc", "")),
            "nameEn": (s.get("name_en") or "").strip(),
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "dist": d,
        }
        stop_map[sid] = info
        if d <= KMB_RADIUS_M:
            near_ids.add(sid)

    route_meta = {}
    for r in routes_raw:
        key = (r["route"], r["bound"], str(r["service_type"]))
        route_meta[key] = {
            "origTc": (r.get("orig_tc") or "").strip(),
            "origEn": (r.get("orig_en") or "").strip(),
            "destTc": (r.get("dest_tc") or "").strip(),
            "destEn": (r.get("dest_en") or "").strip(),
        }

    rs_groups = {}
    for row in rs_raw:
        key = (row["route"], row["bound"], str(row["service_type"]))
        rs_groups.setdefault(key, []).append((int(row["seq"]), row["stop"]))

    # Keep nearest stop per (route, bound, service_type)
    best_per_route = {}
    used_stops = set()
    for key, seq_stops in rs_groups.items():
        if key not in route_meta:
            continue
        seq_stops.sort(key=lambda x: x[0])
        # Find nearest boarding stop within radius that is not the final terminus stop (allow if circular/only stop)
        candidates = []
        for idx, (seq, sid) in enumerate(seq_stops):
            if sid in near_ids:
                is_last = idx == len(seq_stops) - 1
                candidates.append((is_last, stop_map[sid]["dist"], idx, seq, sid))
        if not candidates:
            continue
        # Prefer non-last stop, then shortest distance
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        is_last, dist, idx, seq, sid = candidates[0]
        if is_last and len(seq_stops) > 1:
            # Skip terminus-only drop-off entries
            continue
        down_indices = []
        seen_n = set()
        for _, dsid in seq_stops[idx + 1 :]:
            dinfo = stop_map.get(dsid)
            if not dinfo:
                continue
            ni = add_name(dinfo["nameTc"], dinfo["nameEn"])
            if ni not in seen_n:
                seen_n.add(ni)
                down_indices.append(ni)

        route, bound, stype = key
        meta = route_meta[key]
        skey = f"KMB:{sid}"
        used_stops.add(sid)
        best_per_route[key] = {
            "op": "KMB",
            "route": route,
            "bound": bound,
            "serviceType": stype,
            "stopKey": skey,
            "stopId": sid,
            "seq": seq,
            "dist": dist,
            "origTc": meta["origTc"],
            "destTc": meta["destTc"],
            "origEn": meta["origEn"],
            "destEn": meta["destEn"],
            "down": down_indices,
        }

    for sid in used_stops:
        si = stop_map[sid]
        stops_out[f"KMB:{sid}"] = {
            "id": sid,
            "op": "KMB",
            "nameTc": si["nameTc"],
            "nameEn": si["nameEn"],
            "lat": si["lat"],
            "lon": si["lon"],
            "dist": si["dist"],
        }
    routes_out.extend(best_per_route.values())
    print(f"[KMB] Kept {len(used_stops)} stops, {len(best_per_route)} route-directions.")
    return len(used_stops), len(best_per_route)


def build_ctb(stops_out, routes_out, add_name):
    print("[CTB] Fetching route list...")
    all_routes = fetch_json("https://rt.data.gov.hk/v2/transport/citybus/route/CTB", timeout=25)["data"]
    candidates = []
    for r in all_routes:
        code = r["route"]
        orig_tc = (r.get("orig_tc") or "").strip()
        dest_tc = (r.get("dest_tc") or "").strip()
        if code in CTB_PINNED_ROUTES or CTB_AREA_RE.search(orig_tc) or CTB_AREA_RE.search(dest_tc):
            candidates.append(r)
    print(f"[CTB] Candidate routes: {len(candidates)}")

    tasks = []
    for r in candidates:
        code = r["route"]
        tasks.append((code, "outbound", "O", r))
        tasks.append((code, "inbound", "I", r))

    def get_rs(task):
        code, direction, dir_short, meta = task
        url = f"https://rt.data.gov.hk/v2/transport/citybus/route-stop/CTB/{urllib.parse.quote(code)}/{direction}"
        try:
            d = fetch_json(url, timeout=15, retries=1).get("data", [])
            if not d:
                return None
            return (code, direction, dir_short, meta, d)
        except Exception:
            return None

    route_stops_list = []
    all_stop_ids = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for res in ex.map(get_rs, tasks):
            if res:
                route_stops_list.append(res)
                for row in res[4]:
                    all_stop_ids.add(row["stop"])

    print(f"[CTB] Active route-dirs: {len(route_stops_list)}, unique stops to inspect: {len(all_stop_ids)}")

    stop_cache = {}
    lock = threading.Lock()

    def get_stop(sid):
        with lock:
            if sid in stop_cache:
                return stop_cache[sid]
        try:
            d = fetch_json(f"https://rt.data.gov.hk/v2/transport/citybus/stop/{sid}", timeout=12, retries=1).get("data", {})
            lat = float(d["lat"])
            lon = float(d["long"])
            info = {
                "id": sid,
                "nameTc": clean_stop_tc(d.get("name_tc", "")),
                "nameEn": (d.get("name_en") or "").strip(),
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "dist": round(haversine(ORIGIN["lat"], ORIGIN["lon"], lat, lon)),
            }
        except Exception:
            info = None
        with lock:
            stop_cache[sid] = info
        return info

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(get_stop, all_stop_ids))

    kept_routes = 0
    used_stops = set()
    for code, direction, dir_short, meta, rs in route_stops_list:
        rs.sort(key=lambda x: int(x["seq"]))
        cands = []
        for idx, row in enumerate(rs):
            sid = row["stop"]
            si = stop_cache.get(sid)
            if not si:
                continue
            if si["dist"] <= CTB_RADIUS_M:
                is_last = idx == len(rs) - 1
                cands.append((is_last, si["dist"], idx, int(row["seq"]), sid))
        if not cands:
            continue
        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        is_last, dist, idx, seq, sid = cands[0]
        if is_last and len(rs) > 1:
            continue

        orig_tc = (meta.get("orig_tc") or "").strip()
        dest_tc = (meta.get("dest_tc") or "").strip()
        orig_en = (meta.get("orig_en") or "").strip()
        dest_en = (meta.get("dest_en") or "").strip()
        if dir_short == "I":
            orig_tc, dest_tc = dest_tc, orig_tc
            orig_en, dest_en = dest_en, orig_en

        down_indices = []
        seen_n = set()
        for row in rs[idx + 1 :]:
            dsi = stop_cache.get(row["stop"])
            if not dsi:
                continue
            ni = add_name(dsi["nameTc"], dsi["nameEn"])
            if ni not in seen_n:
                seen_n.add(ni)
                down_indices.append(ni)

        used_stops.add(sid)
        routes_out.append({
            "op": "CTB",
            "route": code,
            "bound": dir_short,
            "serviceType": "1",
            "stopKey": f"CTB:{sid}",
            "stopId": sid,
            "seq": seq,
            "dist": dist,
            "origTc": orig_tc,
            "destTc": dest_tc,
            "origEn": orig_en,
            "destEn": dest_en,
            "down": down_indices,
        })
        kept_routes += 1

    for sid in used_stops:
        si = stop_cache[sid]
        stops_out[f"CTB:{sid}"] = {
            "id": sid,
            "op": "CTB",
            "nameTc": si["nameTc"],
            "nameEn": si["nameEn"],
            "lat": si["lat"],
            "lon": si["lon"],
            "dist": si["dist"],
        }
    print(f"[CTB] Kept {len(used_stops)} stops, {kept_routes} route-directions.")
    return len(used_stops), kept_routes


def build_gmb(stops_out, routes_out, add_name):
    print("[GMB] Fetching KLN and NT route lists...")
    route_codes = []
    for region in ("KLN", "NT"):
        data = fetch_json(f"https://data.etagmb.gov.hk/route/{region}", timeout=20).get("data", {})
        for code in data.get("routes", []):
            route_codes.append((region, code))
    print(f"[GMB] Total KLN+NT route codes: {len(route_codes)}")

    # Step 1: fetch route details (only keep routes with matching Kwun Tong area descriptions first? No, check all quickly in parallel!)
    def get_route_detail(rc):
        region, code = rc
        try:
            d = fetch_json(f"https://data.etagmb.gov.hk/route/{region}/{urllib.parse.quote(code)}", timeout=12, retries=1).get("data", [])
            out = []
            for item in d:
                rid = item.get("route_id")
                for dr in item.get("directions", []):
                    out.append({
                        "region": region,
                        "code": code,
                        "routeId": rid,
                        "routeSeq": dr.get("route_seq"),
                        "origTc": (dr.get("orig_tc") or "").strip(),
                        "destTc": (dr.get("dest_tc") or "").strip(),
                        "origEn": (dr.get("orig_en") or "").strip(),
                        "destEn": (dr.get("dest_en") or "").strip(),
                        "descTc": (item.get("description_tc") or "").strip(),
                    })
            return out
        except Exception:
            return []

    dir_entries = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        for batch in ex.map(get_route_detail, route_codes):
            # Prioritize normal service or all directions
            for b in batch:
                # Filter out special overnight/unusual only if needed, keep all for now but dedupe by (code, orig, dest, desc)
                dir_entries.append(b)
    # Dedupe to normal service first
    print(f"[GMB] Total route-directions fetched: {len(dir_entries)}")

    # Fetch route-stops for KLN + relevant NT routes (avoid fetching hundreds of Yuen Long/Tai Po internal routes where possible,
    # while checking all KLN routes + any NT route mentioning Kwun Tong/East Kowloon)
    nt_re = re.compile(r"觀塘|藍田|油塘|將軍澳|調景嶺|康城|秀茂坪|牛頭角|九龍灣|坪石|彩虹|順利|彩雲|新蒲崗|旺角|佐敦|尖沙咀|寶琳|坑口|西貢|科大|清水灣|鯉魚門|啟德|翠林|安達|寶達|麗港城|裕民坊")
    filtered_dirs = []
    for dr in dir_entries:
        if dr["region"] == "KLN":
            filtered_dirs.append(dr)
        elif nt_re.search(dr["origTc"] + " " + dr["destTc"]):
            filtered_dirs.append(dr)
    print(f"[GMB] Filtered route-dirs to inspect stops: {len(filtered_dirs)}")

    def get_gmb_rs(dr):
        url = f"https://data.etagmb.gov.hk/route-stop/{dr['routeId']}/{dr['routeSeq']}"
        try:
            rs = fetch_json(url, timeout=12, retries=1).get("data", {}).get("route_stops", [])
            if not rs:
                return None
            # Check if any stop name matches Kwun Tong / How Ming area
            has_cand = any(GMB_STOP_RE.search((s.get("name_tc") or "") + " " + (s.get("name_en") or "")) for s in rs)
            if not has_cand:
                return None
            return (dr, rs)
        except Exception:
            return None

    matched_rs = []
    cand_stop_ids = set()
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        for res in ex.map(get_gmb_rs, filtered_dirs):
            if res:
                dr, rs = res
                matched_rs.append((dr, rs))
                for s in rs:
                    txt = (s.get("name_tc") or "") + " " + (s.get("name_en") or "")
                    if GMB_STOP_RE.search(txt):
                        cand_stop_ids.add(s["stop_id"])

    print(f"[GMB] Candidate route-dirs with area stop names: {len(matched_rs)}, stops to geocode: {len(cand_stop_ids)}")

    stop_cache = {}
    lock = threading.Lock()

    def get_gmb_stop(sid):
        with lock:
            if sid in stop_cache:
                return stop_cache[sid]
        try:
            d = fetch_json(f"https://data.etagmb.gov.hk/stop/{sid}", timeout=12, retries=1).get("data", {})
            wgs = (d.get("coordinates") or {}).get("wgs84") or {}
            lat = float(wgs["latitude"])
            lon = float(wgs["longitude"])
            info = {
                "id": str(sid),
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "dist": round(haversine(ORIGIN["lat"], ORIGIN["lon"], lat, lon)),
            }
        except Exception:
            info = None
        with lock:
            stop_cache[sid] = info
        return info

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(get_gmb_stop, cand_stop_ids))

    # Deduplicate keeping nearest boarding stop per (region, code, origTc, destTc, descTc)
    best = {}
    for dr, rs in matched_rs:
        rs.sort(key=lambda x: int(x.get("stop_seq", 0)))
        cands = []
        for idx, s in enumerate(rs):
            sid = s["stop_id"]
            si = stop_cache.get(sid)
            if not si:
                continue
            if si["dist"] <= GMB_RADIUS_M:
                is_last = idx == len(rs) - 1
                cands.append((is_last, si["dist"], idx, int(s["stop_seq"]), s, si))
        if not cands:
            continue
        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        is_last, dist, idx, stop_seq, s, si = cands[0]
        if is_last and len(rs) > 1:
            continue

        # Prefer normal service if duplicate (region, code, destTc)
        is_normal = 0 if ("正常" in dr["descTc"] or dr["descTc"] == "") else 1
        dkey = (dr["region"], dr["code"], dr["origTc"], dr["destTc"])
        if dkey in best and best[dkey][0] <= is_normal and best[dkey][1] <= dist:
            continue

        down_indices = []
        seen_n = set()
        for ds in rs[idx + 1 :]:
            ni = add_name(clean_stop_tc(ds.get("name_tc", "")), (ds.get("name_en") or "").strip())
            if ni not in seen_n:
                seen_n.add(ni)
                down_indices.append(ni)

        stop_name_tc = clean_stop_tc(s.get("name_tc", ""))
        stop_name_en = (s.get("name_en") or "").strip()
        best[dkey] = (
            is_normal,
            dist,
            {
                "op": "GMB",
                "region": dr["region"],
                "route": dr["code"],
                "routeId": dr["routeId"],
                "routeSeq": dr["routeSeq"],
                "stopSeq": stop_seq,
                "stopKey": f"GMB:{si['id']}",
                "stopId": si["id"],
                "dist": dist,
                "origTc": dr["origTc"],
                "destTc": dr["destTc"],
                "origEn": dr["origEn"],
                "destEn": dr["destEn"],
                "note": dr["descTc"] if is_normal else "",
                "down": down_indices,
            },
            {
                "id": si["id"],
                "op": "GMB",
                "nameTc": stop_name_tc,
                "nameEn": stop_name_en,
                "lat": si["lat"],
                "lon": si["lon"],
                "dist": si["dist"],
            },
        )

    used_stops = set()
    for _, _, rinfo, sinfo in best.values():
        routes_out.append(rinfo)
        stops_out[rinfo["stopKey"]] = sinfo
        used_stops.add(rinfo["stopKey"])
    print(f"[GMB] Kept {len(used_stops)} stops, {len(best)} route-directions.")
    return len(used_stops), len(best)


def main():
    stops_out = {}
    routes_out = []
    name_pool = []
    name_idx = {}

    def add_name(tc, en):
        tc = (tc or "").strip()
        en = (en or "").strip()
        key = (tc, en)
        if key not in name_idx:
            name_idx[key] = len(name_pool)
            name_pool.append([tc, en])
        return name_idx[key]

    k_s, k_r = build_kmb(stops_out, routes_out, add_name)
    c_s, c_r = build_ctb(stops_out, routes_out, add_name)
    g_s, g_r = build_gmb(stops_out, routes_out, add_name)

    for m in MTR_EXITS:
        m["dist"] = round(haversine(ORIGIN["lat"], ORIGIN["lon"], m["lat"], m["lon"]))

    routes_out.sort(key=lambda x: (x["dist"], x["op"], x["route"]))

    payload = {
        "generatedAt": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
        "origin": ORIGIN,
        "mtrExits": MTR_EXITS,
        "stats": {
            "kmbStops": k_s,
            "kmbRoutes": k_r,
            "ctbStops": c_s,
            "ctbRoutes": c_r,
            "gmbStops": g_s,
            "gmbRoutes": g_r,
            "totalRoutes": len(routes_out),
            "totalStops": len(stops_out),
        },
        "stops": stops_out,
        "names": name_pool,
        "routes": routes_out,
    }

    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "transit-data.js")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("window.TRANSIT_DATA = ")
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    size_kb = os.path.getsize(out_path) / 1024
    print(f"\nDONE -> {out_path} ({size_kb:.1f} KB)")
    print("STATS:", json.dumps(payload["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
