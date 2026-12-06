import time

import jwt
from django.conf import settings


def service_headers(service_name: str = "exam_service") -> dict:
    """Short-lived token that the other services accept (role SERVICE)."""
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": f"svc_{service_name}",
            "uid": f"svc_{service_name}",
            "role": "SERVICE",
            "iat": now - 10,  # small allowance for clock differences between hosts
            "exp": now + 300,
        },
        settings.JWT_SIGNING_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}