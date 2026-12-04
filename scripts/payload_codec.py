"""Compression for independently readable, byte-exact publisher payloads."""

import base64
from functools import lru_cache
from threading import local
import zlib

import zstandard


DICTIONARY_KEY = "zstd_dict_base64"


class CompactCodec:
    def __init__(self, samples, row_count):
        self.dictionary = None
        self.plain = zstandard.ZstdCompressor(level=5)
        self.trained = None
        training = samples[:-32]
        validation = samples[-32:]
        if len(training) >= 64:
            size = min(16 * 1024, sum(map(len, training)) // 16)
            if size >= 1024:
                try:
                    candidate = zstandard.train_dictionary(size, training)
                except zstandard.ZstdError:
                    return
                trained = zstandard.ZstdCompressor(level=5, dict_data=candidate)
                savings = sum(
                    min(len(self.plain.compress(sample)), len(zlib.compress(sample, 3)))
                    - len(trained.compress(sample))
                    for sample in validation
                )
                dictionary = base64.b64encode(candidate.as_bytes()).decode("ascii")
                if savings * row_count > len(dictionary) * len(validation):
                    self.dictionary = dictionary
                    self.trained = trained

    def compress(self, kind, data):
        if self.trained is not None:
            return f"{kind}-zstd-dict", self.trained.compress(data)
        standard = zlib.compress(data, 3)
        compressed = self.plain.compress(data)
        if len(compressed) < len(standard):
            return f"{kind}-zstd", compressed
        return f"{kind}-zlib", standard


_decoder_cache = local()


def _make_decompressor(dictionary):
    if dictionary is None:
        return zstandard.ZstdDecompressor()
    data = base64.b64decode(dictionary, validate=True)
    return zstandard.ZstdDecompressor(dict_data=zstandard.ZstdCompressionDict(data))


def _decompressor(dictionary):
    # Zstandard decompression contexts cannot be shared between threads.
    if not hasattr(_decoder_cache, "get"):
        _decoder_cache.get = lru_cache(maxsize=16)(_make_decompressor)
    return _decoder_cache.get(dictionary)


def unpack(fmt, data, metadata=None):
    if fmt in ("json-zlib", "tsv-zlib"):
        return zlib.decompress(data)
    if fmt in ("json-zstd", "tsv-zstd"):
        return _decompressor(None).decompress(data)
    if fmt in ("json-zstd-dict", "tsv-zstd-dict"):
        if metadata is None:
            raise ValueError("Compressed payload requires its dataset dictionary")
        return _decompressor(metadata[DICTIONARY_KEY]).decompress(data)
    raise ValueError(f"Unsupported publisher payload format {fmt!r}")
