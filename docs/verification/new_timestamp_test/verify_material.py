# -*- coding: utf-8 -*-
"""Independent checks for this test material.

1. SHA256 of every delivered file -> checksums.sha256
2. Hash + text overlap check against docs/verification/round98
3. Audio sanity: header and duration of the delivered clip
"""
import hashlib
import json
import wave
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROUND98 = BASE.parent / "round98"
CLIP = BASE / "test_clip_stereo_452500-750500ms.wav"
WIN_START, WIN_END = 452.5, 750.5
SEARCH = ["A1012", "G0020", "G0019", "MagicData", "multi-stream", "452500"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def main():
    # ---- overlap with round 98 -----------------------------------------
    ours = {p.name: sha256(p) for p in sorted(BASE.glob("*.wav"))}
    ours.update({p.name: sha256(p) for p in sorted((BASE / "source").glob("*.wav"))})
    theirs = []
    for p in sorted(ROUND98.rglob("*.wav")):
        theirs.append({"file": str(p.relative_to(ROUND98)).replace("\\", "/"), "sha256": sha256(p)})
    their_hashes = {t["sha256"] for t in theirs}
    matched = [n for n, h in ours.items() if h in their_hashes]

    hits = []
    for p in ROUND98.rglob("*"):
        if not p.is_file() or p.suffix.lower() in {".wav", ".mp3", ".mp4", ".png", ".jpg"}:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pat in SEARCH:
            if pat in text:
                hits.append({"file": str(p.relative_to(ROUND98)).replace("\\", "/"), "pattern": pat})

    overlap = {
        "ours": ours,
        "round98_slices": theirs,
        "round98_slice_count": len(theirs),
        "hash_match": bool(matched),
        "matched": matched,
        "text_search": {"patterns": SEARCH, "hits": hits},
        "conclusion": "OVERLAP FOUND" if (matched or hits) else "no overlap",
    }
    (BASE / "round98_overlap_check.json").write_text(
        json.dumps(overlap, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    # ---- audio sanity ---------------------------------------------------
    with wave.open(str(CLIP), "rb") as w:
        audio = {
            "channels": w.getnchannels(),
            "sample_width_bits": w.getsampwidth() * 8,
            "sample_rate": w.getframerate(),
            "frames": w.getnframes(),
            "duration_s": w.getnframes() / w.getframerate(),
        }
    assert (audio["channels"], audio["sample_width_bits"], audio["sample_rate"]) == (2, 16, 16000)
    assert abs(audio["duration_s"] - (WIN_END - WIN_START)) < 1e-9
    assert not matched and not hits, "round98 overlap detected"

    # ---- checksums ------------------------------------------------------
    lines = []
    for p in sorted(BASE.rglob("*")):
        if not p.is_file() or p.name == "checksums.sha256":
            continue
        lines.append("%s  %s" % (sha256(p), str(p.relative_to(BASE)).replace("\\", "/")))
    (BASE / "checksums.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps({
        "audio": audio,
        "clip_sha256": sha256(CLIP),
        "round98_slices_compared": len(theirs),
        "hash_overlap": matched,
        "text_hits": hits,
        "checksum_entries": len(lines),
    }, ensure_ascii=True, indent=1))


if __name__ == "__main__":
    main()
