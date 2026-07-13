#!/usr/bin/env python3
"""
Google Merchant Center product title/description manager.

Uses the Merchant API (merchantapi.googleapis.com/products/v1), the
current replacement for the deprecated Content API for Shopping.

Auth: a service account JSON key with the account added as a user on
the Merchant Center account (Settings > Account access), granted the
"https://www.googleapis.com/auth/content" scope.

Usage:
    export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account.json

    # 1. Pull current products into a CSV for review/editing
    python update_products.py list \
        --account-id 123456789 \
        --out products.csv

    # 2. Edit products.csv, filling in new_title / new_description columns

    # 3. Preview the changes (no API calls)
    python update_products.py update \
        --account-id 123456789 \
        --data-source-id 987654321 \
        --in products.csv \
        --dry-run

    # 4. Apply for real
    python update_products.py update \
        --account-id 123456789 \
        --data-source-id 987654321 \
        --in products.csv \
        --apply
"""
import argparse
import csv
import sys

import requests
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

SCOPES = ["https://www.googleapis.com/auth/content"]
BASE_URL = "https://merchantapi.googleapis.com/products/v1"

FIELDNAMES = [
    "offer_id",
    "content_language",
    "feed_label",
    "current_title",
    "current_description",
    "new_title",
    "new_description",
]


def get_session(credentials_path: str | None) -> AuthorizedSession:
    if credentials_path:
        creds = service_account.Credentials.from_service_account_file(
            credentials_path, scopes=SCOPES
        )
    else:
        # Falls back to GOOGLE_APPLICATION_CREDENTIALS env var.
        import google.auth

        creds, _ = google.auth.default(scopes=SCOPES)
    return AuthorizedSession(creds)


def cmd_list(args: argparse.Namespace) -> None:
    session = get_session(args.credentials)
    url = f"{BASE_URL}/accounts/{args.account_id}/products"
    params = {"pageSize": 250}
    rows = []

    while True:
        resp = session.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()

        for product in data.get("products", []):
            attrs = product.get("attributes", {})
            name = product.get("name", "")
            # name looks like: accounts/{account}/products/{channel}~{lang}~{feedLabel}~{offerId}
            product_id = name.split("/")[-1]
            parts = product_id.split("~")
            content_language = parts[1] if len(parts) > 1 else ""
            feed_label = parts[2] if len(parts) > 2 else ""
            offer_id = parts[3] if len(parts) > 3 else product.get("offerId", "")

            rows.append(
                {
                    "offer_id": offer_id,
                    "content_language": content_language,
                    "feed_label": feed_label,
                    "current_title": attrs.get("title", ""),
                    "current_description": attrs.get("description", ""),
                    "new_title": "",
                    "new_description": "",
                }
            )

        page_token = data.get("nextPageToken")
        if not page_token:
            break
        params["pageToken"] = page_token

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} products to {args.out}")


def cmd_update(args: argparse.Namespace) -> None:
    with open(args.infile, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = [r for r in reader if r.get("new_title") or r.get("new_description")]

    if not rows:
        print("No rows with new_title/new_description set; nothing to do.")
        return

    session = None if args.dry_run else get_session(args.credentials)
    data_source = f"accounts/{args.account_id}/dataSources/{args.data_source_id}"

    for row in rows:
        offer_id = row["offer_id"]
        content_language = row["content_language"]
        feed_label = row["feed_label"]
        product_input_id = f"{content_language}~{feed_label}~{offer_id}"

        update_mask_fields = []
        body_attrs = {}
        if row.get("new_title"):
            update_mask_fields.append("productAttributes.title")
            body_attrs["title"] = row["new_title"]
        if row.get("new_description"):
            update_mask_fields.append("productAttributes.description")
            body_attrs["description"] = row["new_description"]

        print(f"--- {offer_id} ---")
        if row.get("new_title"):
            print(f"  title:       {row['current_title']!r} -> {row['new_title']!r}")
        if row.get("new_description"):
            print(
                f"  description: {row['current_description'][:60]!r}... "
                f"-> {row['new_description'][:60]!r}..."
            )

        if args.dry_run:
            continue

        url = f"{BASE_URL}/accounts/{args.account_id}/productInputs/{product_input_id}"
        params = {
            "updateMask": ",".join(update_mask_fields),
            "dataSource": data_source,
        }
        body = {"productAttributes": body_attrs}

        resp = session.patch(url, params=params, json=body)
        if resp.status_code >= 400:
            print(f"  FAILED ({resp.status_code}): {resp.text}", file=sys.stderr)
        else:
            print("  OK")

    if args.dry_run:
        print(f"\nDry run: {len(rows)} product(s) would be updated. Re-run with --apply to push.")
    else:
        print(f"\nDone: attempted {len(rows)} update(s).")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--credentials", help="Path to service account JSON (defaults to GOOGLE_APPLICATION_CREDENTIALS)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="Fetch current products into a CSV")
    p_list.add_argument("--account-id", required=True)
    p_list.add_argument("--out", default="products.csv")
    p_list.set_defaults(func=cmd_list)

    p_update = sub.add_parser("update", help="Push title/description changes from a CSV")
    p_update.add_argument("--account-id", required=True)
    p_update.add_argument("--data-source-id", required=True, help="ID of the API data source to write through")
    p_update.add_argument("--in", dest="infile", required=True)
    group = p_update.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true", help="Print changes without calling the API")
    group.add_argument("--apply", dest="dry_run", action="store_false", help="Actually push the changes")
    p_update.set_defaults(func=cmd_update)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
