"""Read the claims of a JWT without verifying it.

Used only to show who a stored login belongs to and when its access token
expires. Nothing here trusts a claim for a security decision.
"""

from __future__ import annotations

import base64
import json


def claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
