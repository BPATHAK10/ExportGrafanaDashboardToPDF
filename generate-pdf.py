#!/usr/bin/env python3
"""
Grafana APIServer Automated PDF Batch Exporter (Streamlined)
"""

import os
import json
import time
import argparse
import requests
from typing import List, Dict, Any, Optional
from urllib.parse import urlencode


# =====================================================================
# 1. MINIMAL ARGUMENT PARSER & CONFIG LOADER
# =====================================================================
def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Grafana APIServer PDF Exporter",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument("--config", default="config.json", help="Path to JSON config file")
    parser.add_argument("--uid", nargs="+", help="Run specific dashboard UIDs (overrides batch discovery)")
    parser.add_argument("--list-only", action="store_true", help="List discovered dashboards without exporting")
    return parser.parse_args()


# =====================================================================
# 1. CONFIGURATION LOADER & ARGUMENT PARSER
# =====================================================================
def load_config(config_path: str) -> Dict[str, Any]:
    """Loads settings from a JSON config file if it exists."""
    if not os.path.exists(config_path):
        print(f"[WARNING] Config file '{config_path}' not found. Using script defaults.")
        return {}
    
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[ERROR] Failed to parse JSON config '{config_path}': {e}")
        return {}


# =====================================================================
# 2. APISERVER CLIENT (listDashboard)
# =====================================================================
def get_auth_headers(cfg_grafana: Dict[str, Any]) -> tuple[Dict[str, str], Optional[tuple[str, str]]]:
    headers = {"Accept": "application/json"}
    auth = None
    if cfg_grafana.get("token"):
        headers["Authorization"] = f"Bearer {cfg_grafana['token']}"
    else:
        auth = (cfg_grafana.get("user", "admin"), cfg_grafana.get("password", "admin"))
    return headers, auth


def list_dashboards_apiserver(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Retrieves dashboards from Grafana APIServer using cursor pagination."""
    cfg = config["grafana"]
    endpoint = f"{cfg['url'].rstrip('/')}/apis/dashboard.grafana.app/{cfg['api_version']}/namespaces/{cfg['namespace']}/dashboards"
    headers, auth = get_auth_headers(cfg)
    
    all_resources = []
    continue_token = None
    
    print(f"[INFO] Querying Grafana APIServer:\n       -> {endpoint}")
    
    while True:
        params: Dict[str, Any] = {"limit": 500}
        if continue_token:
            params["continue"] = continue_token
            
        try:
            res = requests.get(endpoint, params=params, headers=headers, auth=auth, timeout=10)
            res.raise_for_status()
            payload = res.json()
            
            all_resources.extend(payload.get("items", []))
            continue_token = payload.get("metadata", {}).get("continue")
            if not continue_token:
                break
        except Exception as e:
            print(f"[ERROR] APIServer communication failed: {e}")
            break
            
    return all_resources


# =====================================================================
# 3. URL BUILDER & EXPORT ENGINE
# =====================================================================
def build_target_url(uid: str, config: Dict[str, Any]) -> str:
    """Builds internal URL, appending optional time/theme parameters only if defined."""
    base_url = f"{config['grafana']['internal_url'].rstrip('/')}/d/{uid}"
    query_params: Dict[str, Any] = {"kiosk": "1"}
    
    settings = config.get("export_settings", {})
    for param in ["from", "to", "theme"]:
        if settings.get(param):
            query_params[param] = settings[param]
            
    return f"{base_url}?{urlencode(query_params)}"


def trigger_pdf_export(uid: str, config: Dict[str, Any]) -> Optional[str]:
    """Sends the PDF generation request to the Puppeteer service."""
    target_url = build_target_url(uid, config)
    cfg_exp = config["exporter"]
    
    payload = {
        "url": target_url,
        "pdfWidthPx": cfg_exp.get("width_px", 1920),
        "pdfHeightPx": cfg_exp.get("height_px", "auto")
    }
    
    try:
        start_time = time.time()
        res = requests.post(cfg_exp["url"], json=payload, headers={"Content-Type": "application/json"}, timeout=120)
        duration = round(time.time() - start_time, 2)
        
        if res.status_code == 200 and res.json().get("pdfUrl"):
            pdf_url = res.json()["pdfUrl"]
            print(f"  [OK] Generated in {duration}s -> {pdf_url}")
            return pdf_url
        print(f"  [FAILED] Exporter HTTP {res.status_code}: {res.text}")
        return None
    except Exception as e:
        print(f"  [ERROR] Export failed: {e}")
        return None


# =====================================================================
# 4. MAIN ORCHESTRATOR
# =====================================================================
def main():
    args = parse_arguments()
    config = load_config(args.config)
    
    print("==========================================================")
    print("       Grafana APIServer Batch PDF Exporter               ")
    print("==========================================================")
    
    # Resolve target UIDs
    if args.uid:
        target_uids = args.uid
        print(f"[INFO] Manual override: Target set to {len(target_uids)} specified UID(s).")
    elif config.get("operational", {}).get("target_uids"):
        target_uids = config["operational"]["target_uids"]
        print(f"[INFO] Loaded {len(target_uids)} target UID(s) from config.json.")
    else:
        resources = list_dashboards_apiserver(config)
        if not resources:
            print("[WARNING] No dashboards discovered or auth failed. Exiting.")
            return
            
        excluded = set(config.get("operational", {}).get("exclude_folders", []))
        target_uids = []
        
        for item in resources:
            meta = item.get("metadata", {})
            uid = meta.get("name")
            folder = meta.get("annotations", {}).get("grafana.app/folderTitle", "General")
            
            if folder not in excluded and uid:
                target_uids.append(uid)
                
        print(f"[INFO] Discovered {len(resources)} dashboards ({len(target_uids)} after folder exclusions).")

    # List-only mode check
    if args.list_only:
        print("\n[LIST ONLY MODE] Target Dashboard UIDs:")
        print("----------------------------------------------------------")
        for idx, uid in enumerate(target_uids, 1):
            print(f" {idx:3d}. {uid}")
        print("==========================================================")
        return

    # Run Export Loop
    settings = config.get("export_settings", {})
    print("\n[INFO] Starting export pipeline...")
    print(f"       Time: {settings.get('from') or 'Default'} -> {settings.get('to') or 'Default'} | Theme: {settings.get('theme') or 'Default'}")
    print("----------------------------------------------------------")
    
    results = {}
    for idx, uid in enumerate(target_uids, 1):
        print(f"\n[{idx}/{len(target_uids)}] Exporting UID: '{uid}'...")
        results[uid] = trigger_pdf_export(uid, config)
        if idx < len(target_uids):
            time.sleep(2)
            
    # Summary
    print("\n==========================================================")
    print("                    EXPORT SUMMARY                        ")
    print("==========================================================")
    success = sum(1 for url in results.values() if url)
    print(f"Total Processed : {len(target_uids)} | Success: {success} | Failed: {len(target_uids) - success}")
    print("----------------------------------------------------------")
    for uid, url in results.items():
        print(f" [{'OK' if url else 'ERR'}] {uid} -> {url or 'N/A'}")
    print("==========================================================")


if __name__ == "__main__":
    main()
