"""Provider-free review input and evidence checks for clip story completeness.

IDs are zero-based indices: clip_id in the supplied clips, segment_id in playback
order, and sentence_id in the original transcript. This module never moves cuts.
Malformed source/clip input raises ValueError when building a request; validation
returns a needs_review entry for each affected clip instead of trusting a verdict.
"""
