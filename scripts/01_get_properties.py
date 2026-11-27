"""
scripts/00_get_properties.py

Fetch all Google Search Console properties accessible to the service account.
"""

import _bootstrap  # noqa: F401

from googleapiclient.discovery import build

from apps.gsc.services import cred as gsc_auth


def main():
    credentials = gsc_auth.get_credentials()

    service = build(
        "searchconsole",
        "v1",
        credentials=credentials,
        cache_discovery=False,
    )

    sites = service.sites().list().execute().get("siteEntry", [])

    if not sites:
        raise SystemExit(
            "Service account can access 0 properties. "
            "Add its email as a user to your Search Console properties."
        )

    print(f"\n{len(sites)} properties accessible to this service account:\n")

    headers = ["Site URL", "Property Type", "Permission Level"]

    rows = [
        [
            site["siteUrl"],
            "Domain" if site["siteUrl"].startswith("sc-domain:") else "URL Prefix",
            site["permissionLevel"],
        ]
        for site in sites
    ]

    widths = [
        max(len(headers[i]), *(len(row[i]) for row in rows))
        for i in range(len(headers))
    ]

    print(" | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))))
    print("-+-".join("-" * width for width in widths))

    for row in rows:
        print(" | ".join(row[i].ljust(widths[i]) for i in range(len(headers))))

    print(f"\nTotal: {len(sites)}")


if __name__ == "__main__":
    main()
