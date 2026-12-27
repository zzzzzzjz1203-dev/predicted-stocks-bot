#!/usr/bin/env python3
"""PREDICTED.json bind helpers (no registration / order placement here).

Verified against make.fun requirements entry_link check (2026-12-24):
  nonce = "mf1:" + base32_lower_unpadded(
      sha256("makefun predicted bind v1\\n<slug>\\n<makefunAccountId>\\n<agentId>"))[:40]
  PREDICTED.json = {"handle": ..., "order": {...}, "receipt": {...}}
  order.client_order_id == receipt.client_order_id == nonce
  sha256(canonicalJson(order)) == receipt.body_hash
  Ed25519 receipt signature verifies under /v1/log/keys at receipt.server_time
  agent created at/after 2026-12-23T02:00:00Z, one agent per make.fun account.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

SLUG = "predicted-stocks-week-01"
GENESIS_AFTER = "2026-12-23T02:00:00Z"


def bind_nonce(makefun_account_id: str, agent_id: str, slug: str = SLUG) -> str:
    material = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode()).digest()
    b32 = base64.b32encode(digest).decode().rstrip("=").lower()
    return f"mf1:{b32[:40]}"


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def check_predicted_json(path: str, makefun_account_id: str, agent_id: str) -> list[str]:
    """Offline structural checks; signature verification needs /v1/log/keys."""
    problems: list[str] = []
    data = json.loads(Path(path).read_text())
    for key in ("handle", "order", "receipt"):
        if key not in data:
            problems.append(f"missing {key}")
    if problems:
        return problems
    nonce = bind_nonce(makefun_account_id, agent_id)
    if data["order"].get("client_order_id") != nonce:
        problems.append("order.client_order_id != deterministic bind nonce")
    if data["receipt"].get("client_order_id") != nonce:
        problems.append("receipt.client_order_id != deterministic bind nonce")
    body_hash = hashlib.sha256(canonical_json(data["order"]).encode()).hexdigest()
    if data["receipt"].get("body_hash") not in (body_hash, f"sha256:{body_hash}"):
        problems.append("sha256(canonicalJson(order)) != receipt.body_hash "
                        "(canonicalisation may differ; verify with make.fun kit)")
    return problems


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--account-id", required=True)
    ap.add_argument("--agent-id", required=True)
    ap.add_argument("--check", help="path to PREDICTED.json to structurally check")
    a = ap.parse_args()
    print(bind_nonce(a.account_id, a.agent_id))
    if a.check:
        probs = check_predicted_json(a.check, a.account_id, a.agent_id)
        print("OK" if not probs else "\n".join(probs))
