"""Distil — the batch distillation layer over the raw capture store.

Reads ``capture/server/data/artefacts.jsonl`` read-only and writes an
append-only derived file (``capture/server/data/derived/distilled.jsonl``) with
one typed answer record per (url, question-set version). This package never
touches the capture path, the server, the extension, or the agent service.
"""

__all__ = ["__version__"]

__version__ = "v1"
