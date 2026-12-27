"""all-MiniLM-L6-v2 sentence embeddings (pretrained, int8 ONNX) run with onnxruntime, without PyTorch."""
import os
import threading
from functools import lru_cache

import numpy as np

from ..config import ROOT

MODEL_DIR = ROOT / "models" / "all-MiniLM-L6-v2-int8"
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2 (int8 ONNX)"
DIM = 384
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _load():
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # read when the library loads
    import onnxruntime as ort
    from tokenizers import Tokenizer, models, normalizers, pre_tokenizers, processors

    ort.disable_telemetry_events()  # the library can report usage to its maker; this app promises that nothing leaves
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.enable_cpu_mem_arena = False  # keeps resident memory low on small hosts
    session = ort.InferenceSession(str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"])
    # Standard uncased BERT tokenisation, rebuilt from the model's vocabulary file.
    words = (MODEL_DIR / "vocab.txt").read_text(encoding="utf-8").split("\n")
    vocab = {word: i for i, word in enumerate(words) if word}
    tokenizer = Tokenizer(models.WordPiece(vocab, unk_token="[UNK]", max_input_chars_per_word=100))
    tokenizer.normalizer = normalizers.BertNormalizer(lowercase=True)
    tokenizer.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    tokenizer.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", vocab["[CLS]"]), ("[SEP]", vocab["[SEP]"])])
    tokenizer.enable_truncation(256)
    tokenizer.enable_padding(pad_id=vocab["[PAD]"], pad_token="[PAD]")
    return session, tokenizer


def embed(texts: list[str], batch: int = 16) -> np.ndarray:
    """Mean-pooled, L2-normalised vectors, so a dot product is the cosine similarity."""
    if not texts:
        return np.zeros((0, DIM), dtype=np.float32)
    with _lock:
        session, tokenizer = _load()
        names = {i.name for i in session.get_inputs()}
        out = []
        for i in range(0, len(texts), batch):
            enc = tokenizer.encode_batch([t or " " for t in texts[i:i + batch]])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
            hidden = session.run(None, {k: v for k, v in feed.items() if k in names})[0]
            weights = mask[..., None].astype(np.float32)
            pooled = (hidden * weights).sum(1) / np.maximum(weights.sum(1), 1e-9)
            out.append(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12))
    return np.vstack(out).astype(np.float32)
