#!/usr/bin/env python3
"""Summarise a Terraform plan so a human can approve it with the facts in front of them.

Usage:
    terraform show -json tfplan | python scripts/plan_summary.py
Prints "Plan: X to add, Y to change, Z to destroy" (counted the way Terraform
counts, so a replacement is one add and one destroy) and lists what is destroyed.
"""
from __future__ import annotations

import json
import sys


def summarise(plan: dict) -> dict:
    add = change = destroy = 0
    destroyed = []
    for rc in plan.get("resource_changes", []):
        actions = rc["change"]["actions"]
        if "create" in actions:
            add += 1
        if "update" in actions:
            change += 1
        if "delete" in actions:
            destroy += 1
            destroyed.append(rc["address"])
    return {"add": add, "change": change, "destroy": destroy, "destroyed": destroyed}


def format_summary(s: dict) -> str:
    text = f"Plan: {s['add']} to add, {s['change']} to change, {s['destroy']} to destroy"
    if s["destroyed"]:
        text += "\nDestroyed or replaced:\n" + "\n".join(f"  - {a}" for a in s["destroyed"])
    return text


def main() -> None:
    print(format_summary(summarise(json.load(sys.stdin))))


if __name__ == "__main__":
    main()
