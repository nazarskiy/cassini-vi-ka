# 3. Watchlists and alerts (second app, building)

Users subscribe to an airfield, tail number, operator, area or border segment. When something breaks its baseline, they get a webhook, email or Slack message, for example:
- "Il-76 traffic at this airfield is 3× normal."
- "A watchlisted aircraft switched its transponder off in a cell that normally has good coverage."

- **User:** customs, Frontex, compliance teams.
- **+** A clear SaaS business. Simple to build (about 3 hours on top of the layer). It proves the layer is a platform, because a second, different consumer runs on the same events.
- **−** Not impressive enough to be the main showcase.

## Minimal scope
- A subscription model: target (H3 cell / polygon / tail number / operator), a rule (event type plus a threshold relative to the baseline) and a channel.
- A worker that matches new events against the subscriptions.
- A small UI: list of subscriptions, alert feed, and evidence for each alert.
