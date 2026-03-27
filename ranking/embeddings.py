"""
ranking/embeddings.py
=====================
Optional dense embedding support for semantic similarity scoring.

Uses sentence-transformers for encoding tweets and computing similarity
to reference financial/market phrases.

This module is OPTIONAL and only loaded when RANK_USE_EMBEDDINGS=true.
If sentence-transformers is not installed, gracefully falls back to
keyword-only scoring.
"""

from __future__ import annotations

import logging
from typing import List, Optional, Tuple

log = logging.getLogger("xscraper.ranking")

# Global model cache
_model = None
_reference_embeddings = None
_model_available = None


def is_available() -> bool:
    """Check if sentence-transformers is installed and usable."""
    global _model_available

    if _model_available is not None:
        return _model_available

    try:
        import sentence_transformers  # noqa: F401
        _model_available = True
    except ImportError:
        log.warning(
            "sentence-transformers not installed. Dense embeddings disabled. "
            "Install with: pip install sentence-transformers"
        )
        _model_available = False

    return _model_available


def load_model(model_name: str = "all-MiniLM-L6-v2") -> bool:
    """
    Load the embedding model and precompute reference embeddings.

    Args:
        model_name: HuggingFace model name (default: all-MiniLM-L6-v2)
                    - all-MiniLM-L6-v2: 384 dims, ~80ms/text, good balance
                    - all-mpnet-base-v2: 768 dims, better quality, slower
                    - paraphrase-MiniLM-L3-v2: 384 dims, fastest

    Returns:
        True if model loaded successfully
    """
    global _model, _reference_embeddings

    if not is_available():
        return False

    if _model is not None:
        return True

    try:
        from sentence_transformers import SentenceTransformer
        from ranking.keywords import REFERENCE_PHRASES

        log.info("Loading embedding model: %s", model_name)
        _model = SentenceTransformer(model_name)

        # Precompute reference embeddings
        log.info("Precomputing %d reference embeddings...", len(REFERENCE_PHRASES))
        _reference_embeddings = _model.encode(
            REFERENCE_PHRASES,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False
        )

        log.info("Embedding model ready")
        return True

    except Exception as e:
        log.error("Failed to load embedding model: %s", e)
        _model = None
        _reference_embeddings = None
        return False


def compute_similarity(text: str) -> Tuple[float, int]:
    """
    Compute semantic similarity between text and reference phrases.

    Args:
        text: Tweet text to analyze

    Returns:
        Tuple of (max_similarity_score, best_reference_index)
        Score is 0.0-1.0, higher = more similar to financial/market content
    """
    global _model, _reference_embeddings

    if _model is None or _reference_embeddings is None:
        return 0.0, -1

    try:
        import numpy as np

        # Encode the tweet
        tweet_embedding = _model.encode(
            [text],
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False
        )[0]

        # Compute cosine similarity with all references
        # Since embeddings are normalized, dot product = cosine similarity
        similarities = np.dot(_reference_embeddings, tweet_embedding)

        # Get best match
        best_idx = int(np.argmax(similarities))
        best_score = float(similarities[best_idx])

        return max(0.0, best_score), best_idx

    except Exception as e:
        log.debug("Embedding similarity failed: %s", e)
        return 0.0, -1


def compute_batch_similarity(texts: List[str]) -> List[Tuple[float, int]]:
    """
    Compute semantic similarity for a batch of texts (more efficient).

    Args:
        texts: List of tweet texts to analyze

    Returns:
        List of (max_similarity, best_reference_index) for each text
    """
    global _model, _reference_embeddings

    if _model is None or _reference_embeddings is None or not texts:
        return [(0.0, -1)] * len(texts)

    try:
        import numpy as np

        # Batch encode
        tweet_embeddings = _model.encode(
            texts,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
            batch_size=32
        )

        results = []
        for tweet_emb in tweet_embeddings:
            similarities = np.dot(_reference_embeddings, tweet_emb)
            best_idx = int(np.argmax(similarities))
            best_score = float(similarities[best_idx])
            results.append((max(0.0, best_score), best_idx))

        return results

    except Exception as e:
        log.debug("Batch embedding similarity failed: %s", e)
        return [(0.0, -1)] * len(texts)


def get_reference_phrase(index: int) -> Optional[str]:
    """Get the reference phrase at given index."""
    from ranking.keywords import REFERENCE_PHRASES

    if 0 <= index < len(REFERENCE_PHRASES):
        return REFERENCE_PHRASES[index]
    return None
