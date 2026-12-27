# Live research storage

The entry point remains `live_research_state.json`. Legacy inline JSON is
accepted unchanged. On the next save, snapshots larger than 16 MiB are stored
as a small JSON manifest and content-addressed gzip chunks in
`live_research_state.json.chunks/` (at most 8 MiB uncompressed per chunk).
The manifest records ordered chunk lengths and SHA-256 digests, plus the total
logical length and digest. No signal, candle, fill, markout, or unknown field is
discarded by this storage layer. Existing derived-index compaction still applies.

Read the full ledger with `research_storage.read_research(Path(...))`;
`python -m atlas.legacy_storage live_research_state.json` validates the complete
snapshot. Publish the manifest and all referenced chunks in the same commit.
Do not manually edit the manifest or remove referenced chunks. Old Git
revisions retain their own prior snapshots. The single-writer scanner workflow
serializes save operations; writers outside that workflow must not run concurrently.
The challenge accounts and paper scanner state are unaffected.

Failed historical pushes were never committed; this migration preserves the
last successful ledger, not the unpersisted observations from expired runners.
