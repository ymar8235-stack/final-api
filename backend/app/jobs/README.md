# jobs

The only place a service-role key may appear.

Student requests never need one: they run on the RLS-bound session, and the
database decides what they can see. A service key bypasses RLS entirely, so any
code holding one can read every student's files by id. That is why it is
confined to background work here, which runs with no student on the request.

`scripts/check_service_key_usage.py` fails CI if the string appears anywhere
else. The check is deliberately dumb: it greps, so it cannot be argued with.
