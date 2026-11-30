"""Phase 4: score sentiment with FinBERT (ProsusAI/finbert).

score = P(positive) - P(negative), in [-1, 1]. Only headlines are scored (not summaries), so
historical rows (headline only in practice) and live rows (headline + summary) are scored the
same way. Scores are stored per (raw_id, model) and never recomputed, which leaves room to add
an LLM scorer later under a different model name and compare the two on the same headlines.
"""
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from ml.config import FINBERT_MODEL

_model = None


def _load(model_name=FINBERT_MODEL):
    global _model
    if _model is None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        device = 'mps' if torch.backends.mps.is_available() else ('cuda' if torch.cuda.is_available() else 'cpu')
        tok = AutoTokenizer.from_pretrained(model_name)
        mdl = AutoModelForSequenceClassification.from_pretrained(model_name).to(device).eval()
        labels = {i: l.lower() for i, l in mdl.config.id2label.items()}
        _model = (tok, mdl, device, labels)
    return _model


def score_texts(texts, batch_size=128):
    """Returns a DataFrame with p_pos, p_neg, p_neu, score, label for each text."""
    import torch
    tok, mdl, device, labels = _load()
    order = np.argsort([len(t) for t in texts])  # length-sorted batches pad less
    probs = np.zeros((len(texts), len(labels)), dtype=np.float32)
    with torch.inference_mode():
        for start in range(0, len(texts), batch_size):
            idx = order[start:start + batch_size]
            enc = tok([texts[i] for i in idx], padding=True, truncation=True, max_length=64, return_tensors='pt').to(device)
            probs[idx] = torch.softmax(mdl(**enc).logits.float(), dim=-1).cpu().numpy()
    col = {name: i for i, name in labels.items()}
    out = pd.DataFrame({'p_pos': probs[:, col['positive']], 'p_neg': probs[:, col['negative']],
                        'p_neu': probs[:, col['neutral']]})
    out['score'] = out['p_pos'] - out['p_neg']
    out['label'] = np.array([labels[i] for i in range(len(labels))])[probs.argmax(axis=1)]
    return out


def score_new_headlines(conn, model_name=FINBERT_MODEL, batch_size=128):
    """Score kept headlines that have no score yet for this model."""
    todo = pd.read_sql(
        'SELECT DISTINCT c.raw_id, r.headline FROM clean_news c JOIN raw_news r ON r.id = c.raw_id '
        'LEFT JOIN scored_news s ON s.raw_id = c.raw_id AND s.model = ? '
        'WHERE c.kept = 1 AND s.raw_id IS NULL', conn, params=(model_name,))
    if todo.empty:
        return 0
    scored = score_texts(todo['headline'].tolist(), batch_size=batch_size)
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    conn.executemany(
        'INSERT OR IGNORE INTO scored_news (raw_id, model, p_pos, p_neg, p_neu, score, label, scored_at) '
        'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        [(int(r), model_name, float(s.p_pos), float(s.p_neg), float(s.p_neu), float(s.score), s.label, now)
         for r, s in zip(todo['raw_id'], scored.itertuples(index=False))])
    conn.commit()
    return len(todo)
