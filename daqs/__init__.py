"""Scheherazade: fine-grained, resumable, accumulative rendering.

A frame is split into ``(frame, tile, sample-chunk)`` micro-tasks.  Every
chunk is written to a key that is fully determined by its indices, so a
re-run overwrites instead of duplicating, and recovery is just a directory
diff.  Merging is ``sum(spp * image) / sum(spp)``.
"""

__version__ = "0.1.0"
