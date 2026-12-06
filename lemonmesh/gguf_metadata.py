"""Bounded GGUF v3 metadata inspection; does not load model tensors."""
import hashlib
import struct


def tokenizer_signature(path):
    """Conservative compatibility check: every tokenizer.* field must match exactly."""
    with open(path, "rb") as stream:
        def read(n):
            if n < 0 or stream.tell() + n > 64 * 1024 * 1024:
                raise ValueError("GGUF metadata exceeds inspection limit")
            data = stream.read(n)
            if len(data) != n:
                raise ValueError("Truncated GGUF metadata")
            return data

        def integer(fmt):
            return struct.unpack(fmt, read(struct.calcsize(fmt)))[0]

        def string():
            return read(integer("<Q"))

        def skip(kind, depth=0):
            widths = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
            if kind in widths:
                read(widths[kind])
            elif kind == 8:
                string()
            elif kind == 9 and depth == 0:
                subtype, count = integer("<I"), integer("<Q")
                if count > 2_000_000:
                    raise ValueError("GGUF array too large")
                if subtype in widths:
                    read(widths[subtype] * count)
                else:
                    for _ in range(count):
                        skip(subtype, depth + 1)
            else:
                raise ValueError("Unsupported GGUF metadata type")

        if read(4) != b"GGUF" or integer("<I") != 3:
            raise ValueError("Expected GGUF version 3")
        integer("<Q")  # Tensor count; tensors are never read.
        count = integer("<Q")
        if count > 10000:
            raise ValueError("Too many GGUF metadata keys")
        fields, seen = {}, set()
        for _ in range(count):
            key = string().decode("utf-8")
            if key in seen:
                raise ValueError("Duplicate GGUF key")
            seen.add(key)
            start = stream.tell()
            skip(integer("<I"))
            end = stream.tell()
            if key.startswith("tokenizer."):
                stream.seek(start)
                fields[key] = read(end - start)
        if not {"tokenizer.ggml.model", "tokenizer.ggml.tokens"} <= fields.keys():
            raise ValueError("Missing tokenizer metadata")
        digest = hashlib.sha256(b"lemonmesh-gguf-tokenizer-v1\0")
        for key, value in sorted(fields.items()):
            encoded = key.encode("utf-8")
            digest.update(struct.pack("<Q", len(encoded)) + encoded)
            digest.update(struct.pack("<Q", len(value)) + value)
        return digest.hexdigest()
