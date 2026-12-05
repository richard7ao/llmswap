# providers

One module per CLI. To add one: subclass `ProfileProvider` (or `Provider` when the CLI needs its own engine, as Claude does), register it in `registry.py`, add a row to [docs/providers.md](../../../docs/providers.md).

Rules that hold for every provider:

- Every fact about the CLI's storage or usage endpoint has evidence in the module docstring: the CLI version read or what was measured. Do not guess.
- A login is written into a slot only when its identity matches that slot, and the default login is never overwritten when it is not saved. Capture the live login back before replacing it.
- Never run a logout: it revokes the refresh token on the provider's side.
- Never post a refresh token yourself when the CLI can refresh its own login; read usage through the CLI where possible.
- A bearer token goes only to the host the module names, and redirects are refused (`httpjson.py`).
- `UsageError` carries a short fixed code, never a message that could contain a token.
