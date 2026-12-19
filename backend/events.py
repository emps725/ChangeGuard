"""Read only verified GitHub deliveries. Never use a payload URL to fetch code."""

import hashlib, hmac, os, json, re
from fastapi import HTTPException, Request


async def delivery(request: Request):
    secret = os.getenv("GITHUB_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(503, "Webhook disabled")
    body = bytearray()
    async for block in request.stream():
        if len(body) + len(block) > 2_000_000:
            raise HTTPException(413, "Delivery too large")
        body.extend(block)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(
        expected.encode(), request.headers.get("x-hub-signature-256", "").encode()
    ):
        raise HTTPException(403, "Invalid signature")
    event = request.headers.get("x-github-event")
    try:
        payload = json.loads(body)
        if event == "ping":
            return None
        if event == "push":
            if not payload["ref"].startswith("refs/heads/") or payload.get("deleted"):
                return None
            base, target = payload["before"], payload["after"]
            label = "Push · " + payload["ref"][11:]
            number = None
        elif event == "pull_request":
            if payload.get("action") not in [
                "opened",
                "synchronize",
                "reopened",
                "ready_for_review",
            ]:
                return None
            pr = payload["pull_request"]
            base, target = pr["base"]["sha"], pr["head"]["sha"]
            number = int(payload["number"])
            if number < 1:
                raise ValueError()
            label = f"PR #{number}"
        else:
            return None
        if not all(re.fullmatch("[0-9a-f]{40}", x) for x in [base, target]):
            raise ValueError()
        return (
            payload["repository"]["full_name"].lower(),
            base,
            target,
            label,
            number,
            hashlib.sha256(body).hexdigest(),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(400, "Invalid event data")
