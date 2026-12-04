#!/usr/bin/env python3
"""
DNS Threat Sentinel Manager & Investigation CLI

Works locally against http://127.0.0.1:9129 by default, or over SSH when
DNS_THREAT_SSH_HOST is set.

Usage:
  ./dns_threat_manager.py list
  ./dns_threat_manager.py history
  ./dns_threat_manager.py whitelist <domain_or_suffix>
  ./dns_threat_manager.py show-whitelist
  ./dns_threat_manager.py reset
  ./dns_threat_manager.py pihole-whitelist <domain>
"""

import os
import sys
import json
import urllib.request
import subprocess

SENTINEL_URL = os.environ.get("DNS_THREAT_URL", "http://127.0.0.1:9129").rstrip("/")
SSH_HOST = os.environ.get("DNS_THREAT_SSH_HOST", "").strip()
PIHOLE_ALLOW_CMD = os.environ.get("PIHOLE_ALLOW_CMD", "pihole allow")


def call_sentinel(path, method="GET", data=None):
    """Calls Sentinel locally over HTTP, or via SSH if DNS_THREAT_SSH_HOST is set."""
    if SSH_HOST:
        if data:
            cmd = f"curl -s -X {method} -H 'Content-Type: application/json' -d '{json.dumps(data)}' {SENTINEL_URL}{path}"
        else:
            cmd = f"curl -s -X {method} {SENTINEL_URL}{path}"
        proc = subprocess.run(["ssh", SSH_HOST, cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if proc.returncode != 0:
            print(f"Error communicating with {SSH_HOST}: {proc.stderr}")
            return None
        raw = proc.stdout
    else:
        body = json.dumps(data).encode("utf-8") if data is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(f"{SENTINEL_URL}{path}", data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
        except Exception as e:
            print(f"Error communicating with {SENTINEL_URL}{path}: {e}")
            return None

    try:
        return json.loads(raw)
    except Exception:
        return raw


def cmd_list(history=False):
    path = "/history" if history else "/threats"
    data = call_sentinel(path)
    if not data or not isinstance(data, list):
        print(f"No threat records returned from {path} (or empty).")
        return

    print("=" * 110)
    print(f"  DNS THREAT SENTINEL // INTERCEPTED DGA & ANOMALOUS DNS QUERIES ({'HISTORICAL' if history else 'ACTIVE'})")
    print("=" * 110)
    print(f"{'TIME (UTC)':<20} | {'CLIENT IP':<15} | {'SCORE':<5} | {'ENT':<4} | {'STATUS':<9} | {'DOMAIN'}")
    print("-" * 110)

    for item in data:
        t_str = item.get("time", "")[:19]
        client = item.get("client", "")
        score = f"{item.get('score', 0.0):.2f}"
        ent = f"{item.get('entropy', 0.0):.1f}"
        status = item.get("pihole_status", "Allowed")
        domain = item.get("domain", "")
        print(f"{t_str:<20} | {client:<15} | {score:<5} | {ent:<4} | {status:<9} | {domain}")

    print("=" * 110)
    print("To whitelist a domain or suffix, run:")
    print("  ./dns_threat_manager.py whitelist <domain_or_suffix>\n")


def cmd_whitelist(domain):
    data = call_sentinel("/whitelist", method="POST", data={"domain": domain})
    print(f"Response: {data}")


def cmd_show_whitelist():
    data = call_sentinel("/whitelist")
    if isinstance(data, dict):
        wl = data.get("whitelist", [])
        print(f"Active Whitelist ({len(wl)} items):")
        for item in sorted(wl):
            print(f"  - {item}")
    else:
        print(data)


def cmd_reset():
    data = call_sentinel("/reset", method="POST")
    print(f"Response: {data}")


def cmd_pihole_whitelist(domain):
    parts = PIHOLE_ALLOW_CMD.split() + [domain]
    if SSH_HOST:
        proc = subprocess.run(["ssh", SSH_HOST, " ".join(parts)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    else:
        proc = subprocess.run(parts, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.stdout:
        print(proc.stdout)
    if proc.stderr:
        print(proc.stderr)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return

    action = sys.argv[1].lower()
    if action in ("list", "threats"):
        cmd_list(history=False)
    elif action in ("history", "all"):
        cmd_list(history=True)
    elif action == "whitelist":
        if len(sys.argv) < 3:
            print("Usage: ./dns_threat_manager.py whitelist <domain_or_suffix>")
            return
        cmd_whitelist(sys.argv[2])
    elif action in ("show-whitelist", "whitelist-list", "wl"):
        cmd_show_whitelist()
    elif action == "reset":
        cmd_reset()
    elif action == "pihole-whitelist":
        if len(sys.argv) < 3:
            print("Usage: ./dns_threat_manager.py pihole-whitelist <domain>")
            return
        cmd_pihole_whitelist(sys.argv[2])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
