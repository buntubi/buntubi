---
"@buntubi/sdk": patch
---

Webhook deliveries reach the app as soon as the change that records them commits, instead of up to the worker's interval (5 s) later.
