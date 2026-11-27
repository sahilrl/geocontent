"""scripts/00_auth.py — does the SA key work?"""

import _bootstrap  # noqa: F401

from apps.gsc.services import cred as gsc_auth

creds = gsc_auth.get_credentials()
print(f"Service account: {creds.service_account_email}")

gsc_auth.verify_credentials(creds)

print("Token exchange OK")
print(f"  valid  : {creds.valid}")
print(f"  scope  : {creds.scopes[0]}")
print(f"  expiry : {creds.expiry}  (~1h; build() auto-refreshes)")