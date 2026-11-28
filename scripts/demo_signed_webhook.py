"""Deliver the newest layer event to the alerts app as a correctly HMAC-signed webhook
(same format as the layer's dispatcher: X-Signature: sha256=HMAC(secret, body)).
Needed because `watchlist_flight replay` runs in a separate process from the layer API,
so the layer's dispatcher never sees that event (the alerts backfill picks it up instead).
Usage: .venv/bin/python scripts/demo_signed_webhook.py LAYER_URL API_KEY ALERTS_URL ALERTS_DATA_DIR
"""
import hashlib, hmac, json, sys, urllib.request

layer, key, alerts, adir = sys.argv[1:5]
sub = json.load(open(f"{adir}/layer_subscription.json"))
req = urllib.request.Request(f"{layer}/v1/events?limit=1", headers={"X-API-Key": key})
event = json.load(urllib.request.urlopen(req))["items"][0]
body = json.dumps({"subscription_id": sub["id"], "delivery_id": "dlv_demo", "event": event}).encode()
sig = "sha256=" + hmac.new(sub["secret"].encode(), body, hashlib.sha256).hexdigest()
r = urllib.request.Request(f"{alerts}/hooks/layer", data=body, headers={"X-Signature": sig, "Content-Type": "application/json"})
print(event["id"], "->", urllib.request.urlopen(r).read().decode())
