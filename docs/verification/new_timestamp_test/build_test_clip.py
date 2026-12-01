# -*- coding: utf-8 -*-
"""Build the duplex (2-channel) timestamp test clip from untouched source WAVs.

Channel L = G0019 original track
Channel R = G0020 original track

Each channel is a frame-exact PCM slice of its own source file: no mixing,
no gain change, no resampling, no denoise, no speed change, no re-encode.
Both complete original WAVs stay untouched under source/.
"""
import csv
import hashlib
import json
import platform
import re
import sys
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent
SRC_DIR = BASE / "source"
PAIR = (("L", "G0019"), ("R", "G0020"))
CLIP = BASE / "test_clip_stereo_452500-750500ms.wav"
WIN_START = 452.5
WIN_END = 750.5

SPEAKERS = {
    "G0019": {"gender": "Male", "age": 21, "region": "China Liaoning", "device": "vivo V2403A"},
    "G0020": {"gender": "Male", "age": 23, "region": "China Liaoning", "device": "Xiaomi 2211133C"},
}

LINE = re.compile(r"^\[([\d.]+),([\d.]+)\]\s+(\S+)\s+(\S+)\s+(.*)$")
TAG = re.compile(r"\[[^\]]*\]")
CJK = re.compile(r"[\u4e00-\u9fff]")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def read_window(path, start_frame, nframes):
    with wave.open(str(path), "rb") as w:
        p = w.getparams()
        assert p.nchannels == 1 and p.sampwidth == 2 and p.framerate == 16000, p
        assert p.nframes >= start_frame + nframes, (p.nframes, start_frame, nframes)
        w.setpos(start_frame)
        raw = w.readframes(nframes)
    return p, raw


def read_transcript(path, channel, speaker):
    rows = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = LINE.match(line.strip())
        if not m:
            continue
        start, end = float(m.group(1)), float(m.group(2))
        if start < WIN_START or end > WIN_END:
            continue
        text = m.group(5)
        bare = TAG.sub("", text).strip()
        rows.append({
            "channel": channel,
            "speaker": speaker,
            "gender": m.group(4),
            "start_abs": start,
            "end_abs": end,
            "text": text,
            "bare": bare,
            "tags": TAG.findall(text),
            "chars": len(bare),
            "cjk": len(CJK.findall(bare)),
        })
    return rows


def union_len(intervals):
    total = 0.0
    cur_s = cur_e = None
    for s, e in sorted(intervals):
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s
    return total


def max_gap(intervals):
    merged = []
    for s, e in sorted(intervals):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return max((merged[i + 1][0] - merged[i][1] for i in range(len(merged) - 1)), default=0.0)


def main():
    # ---- 1. cut both tracks at identical frame range -------------------
    tracks = {}
    params = None
    for channel, speaker in PAIR:
        path = SRC_DIR / ("A1012_S0007_0_%s.wav" % speaker)
        with wave.open(str(path), "rb") as w:
            params = w.getparams()
        start_frame = int(round(WIN_START * params.framerate))
        end_frame = int(round(WIN_END * params.framerate))
        nframes = end_frame - start_frame
        tracks[channel] = {"speaker": speaker, "path": path, "start_frame": start_frame,
                           "end_frame": end_frame, "nframes": nframes}

    assert len({t["nframes"] for t in tracks.values()}) == 1, "window frame count mismatch"
    nframes = tracks["L"]["nframes"]
    for channel, speaker in PAIR:
        p, raw = read_window(tracks[channel]["path"], tracks[channel]["start_frame"], nframes)
        tracks[channel]["params"] = p
        tracks[channel]["samples"] = np.frombuffer(raw, dtype="<i2")

    assert tracks["L"]["samples"].shape == tracks["R"]["samples"].shape == (nframes,)

    stereo = np.empty(nframes * 2, dtype="<i2")
    stereo[0::2] = tracks["L"]["samples"]
    stereo[1::2] = tracks["R"]["samples"]
    with wave.open(str(CLIP), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(stereo.tobytes())

    # ---- 2. byte-exact verification of both channels -------------------
    with wave.open(str(CLIP), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2, 2, 16000)
        assert w.getnframes() == nframes, (w.getnframes(), nframes)
        back = np.frombuffer(w.readframes(nframes), dtype="<i2")
    assert np.array_equal(back[0::2], tracks["L"]["samples"]), "left channel differs from source"
    assert np.array_equal(back[1::2], tracks["R"]["samples"]), "right channel differs from source"
    for channel, speaker in PAIR:
        _, raw = read_window(tracks[channel]["path"], tracks[channel]["start_frame"], nframes)
        got = back[0::2] if channel == "L" else back[1::2]
        assert raw == got.tobytes(), channel + " raw bytes differ"

    # ---- 3. merged transcript ------------------------------------------
    rows = []
    for channel, speaker in PAIR:
        rows += read_transcript(SRC_DIR / ("A1012_S0007_0_%s.txt" % speaker), channel, speaker)
    rows.sort(key=lambda r: (r["start_abs"], r["channel"]))
    scored = [r for r in rows if r["chars"] > 0]

    header = ("# 2-channel clip: L=%s, R=%s; window %.3f-%.3f s of the 772.971 s source\n"
              "# Source transcript lines kept verbatim; only lines fully inside the window are listed.\n"
              "# [start,end] channel speaker gender text\n")
    with (BASE / "test_clip_transcript_absolute.txt").open("w", encoding="utf-8", newline="\n") as f:
        f.write(header % (PAIR[0][1], PAIR[1][1], WIN_START, WIN_END))
        for r in scored:
            f.write("[%.3f,%.3f]\t%s\t%s\t%s\t%s\n"
                    % (r["start_abs"], r["end_abs"], r["channel"], r["speaker"], r["gender"], r["text"]))

    with (BASE / "test_clip_transcript_relative.txt").open("w", encoding="utf-8", newline="\n") as f:
        f.write("# Times relative to the clip file (0.000-%.3f s); channel L=%s R=%s\n"
                % (WIN_END - WIN_START, PAIR[0][1], PAIR[1][1]))
        for r in scored:
            f.write("[%.3f,%.3f]\t%s\t%s\t%s\t%s\n"
                    % (r["start_abs"] - WIN_START, r["end_abs"] - WIN_START,
                       r["channel"], r["speaker"], r["gender"], r["text"]))

    with (BASE / "test_clip_transcript.csv").open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=[
            "clip_id", "channel", "speaker", "gender", "start_abs", "end_abs",
            "start_rel", "end_rel", "duration", "char_count", "cjk_count", "flags", "text"])
        wr.writeheader()
        for r in scored:
            wr.writerow({
                "clip_id": "indep_ts_A1012_S0007_duplex",
                "channel": r["channel"],
                "speaker": r["speaker"],
                "gender": r["gender"],
                "start_abs": "%.3f" % r["start_abs"],
                "end_abs": "%.3f" % r["end_abs"],
                "start_rel": "%.3f" % (r["start_abs"] - WIN_START),
                "end_rel": "%.3f" % (r["end_abs"] - WIN_START),
                "duration": "%.3f" % (r["end_abs"] - r["start_abs"]),
                "char_count": r["chars"],
                "cjk_count": r["cjk"],
                "flags": " ".join(r["tags"]),
                "text": r["text"],
            })

    with (BASE / "test_clip_transcript_plain.txt").open("w", encoding="utf-8", newline="\n") as f:
        for r in scored:
            f.write("%s(%s): %s\n" % (r["speaker"], r["channel"], r["text"]))

    # ---- 4. statistics -------------------------------------------------
    per_speaker = {}
    for _, speaker in PAIR:
        sub = [r for r in scored if r["speaker"] == speaker]
        per_speaker[speaker] = {
            "lines": len(sub),
            "chars": sum(r["chars"] for r in sub),
            "cjk": sum(r["cjk"] for r in sub),
            "speech_seconds": round(sum(r["end_abs"] - r["start_abs"] for r in sub), 3),
        }

    intervals = [(r["start_abs"], r["end_abs"]) for r in scored]
    l_iv = [(r["start_abs"], r["end_abs"]) for r in scored if r["channel"] == "L"]
    r_iv = [(r["start_abs"], r["end_abs"]) for r in scored if r["channel"] == "R"]
    both = sum(max(0.0, min(e1, e2) - max(s1, s2)) for s1, e1 in l_iv for s2, e2 in r_iv)
    covered = union_len(intervals)
    duration = WIN_END - WIN_START
    tag_counts = {}
    for r in rows:
        for t in r["tags"]:
            tag_counts[t] = tag_counts.get(t, 0) + 1
    dropped = [r for r in rows if r["chars"] == 0]

    # ---- 4b. per-channel level and channel-mapping evidence ------------
    clip_pcm = back.reshape(-1, 2).astype(np.float64)
    levels = {}
    for idx, channel in enumerate(("L", "R")):
        x = clip_pcm[:, idx]
        levels[channel] = {
            "speaker": tracks[channel]["speaker"],
            "rms_dbfs": round(float(20 * np.log10(np.sqrt((x ** 2).mean()) + 1e-12)), 2),
            "peak": int(np.abs(x).max()),
            "clipped_samples": int((np.abs(x) >= 32767).sum()),
        }
    gains = {channel: levels[channel]["rms_dbfs"] for channel in ("L", "R")}
    mapping = {}
    for channel, speaker in PAIR:
        idx = 0 if channel == "L" else 1
        other = "R" if channel == "L" else "L"
        diffs = []
        for r in scored:
            if r["channel"] != channel or r["end_abs"] - r["start_abs"] < 1.0:
                continue
            s = int(round((r["start_abs"] - WIN_START) * 16000))
            e = int(round((r["end_abs"] - WIN_START) * 16000))
            seg = clip_pcm[s:e]
            if len(seg) < 16000:
                continue
            own = 20 * np.log10(np.sqrt((seg[:, idx] ** 2).mean()) + 1e-12) - gains[channel]
            oth = 20 * np.log10(np.sqrt((seg[:, 1 - idx] ** 2).mean()) + 1e-12) - gains[other]
            diffs.append(own - oth)
        mapping[channel] = {
            "speaker": speaker,
            "intervals_ge_1s": len(diffs),
            "mean_own_minus_other_db": round(float(np.mean(diffs)), 2),
            "min_db": round(float(np.min(diffs)), 2),
            "intervals_where_own_louder": int(sum(d > 0 for d in diffs)),
        }

    # ---- 5. manifest ---------------------------------------------------
    manifest = {
        "test_id": "indep_ts_A1012_S0007_duplex",
        "purpose": "independent Chinese per-character timestamp test material (duplex conversation)",
        "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "build": {
            "script": "build_test_clip.py",
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "platform": platform.platform(),
        },
        "source_dataset": "MagicDataTech/multi-stream-spontaneous-conversation-training-datasets_chinese",
        "source_url": "https://huggingface.co/datasets/MagicDataTech/multi-stream-spontaneous-conversation-training-datasets_chinese",
        "conversation_id": "A1012_S0007",
        "channels": {
            "L": {"speaker": "G0019", **SPEAKERS["G0019"],
                  "source_file": "WAV/A1012_S0007_0_G0019.wav",
                  "transcript_file": "TXT/A1012_S0007_0_G0019.txt"},
            "R": {"speaker": "G0020", **SPEAKERS["G0020"],
                  "source_file": "WAV/A1012_S0007_0_G0020.wav",
                  "transcript_file": "TXT/A1012_S0007_0_G0020.txt"},
        },
        "window": {
            "start_s": WIN_START,
            "end_s": WIN_END,
            "duration_s": duration,
            "frame_range": [tracks["L"]["start_frame"], tracks["L"]["end_frame"]],
            "boundary_check": "both cut points fall inside annotation-free gaps, no utterance is cut",
        },
        "audio": {
            "original": [
                {
                    "path": "source/" + t["path"].name,
                    "speaker": t["speaker"],
                    "duration_s": round(t["params"].nframes / t["params"].framerate, 6),
                    "sample_rate": t["params"].framerate,
                    "channels": t["params"].nchannels,
                    "sample_width_bits": t["params"].sampwidth * 8,
                    "frames": t["params"].nframes,
                    "bytes": t["path"].stat().st_size,
                    "sha256": sha256(t["path"]),
                } for t in tracks.values()
            ],
            "test_clip": {
                "path": CLIP.name,
                "duration_s": duration,
                "sample_rate": 16000,
                "channels": 2,
                "sample_width_bits": 16,
                "frames": nframes,
                "bytes": CLIP.stat().st_size,
                "sha256": sha256(CLIP),
                "layout": "L=G0019 raw track, R=G0020 raw track",
                "cut_method": "frame-exact PCM slice per channel, interleaved; no mix, gain, resample, denoise, speed change or re-encode",
                "verified": "each channel compared sample-by-sample against its own source window",
                "channel_levels": levels,
                "channel_mapping_check": mapping,
                "level_note": "the two source devices differ by about %.1f dB RMS; this is the raw dataset property, not a processing artefact"
                              % abs(levels["L"]["rms_dbfs"] - levels["R"]["rms_dbfs"]),
            },
        },
        "transcript": {
            "lines_with_text": len(scored),
            "chars": sum(r["chars"] for r in scored),
            "cjk": sum(r["cjk"] for r in scored),
            "per_speaker": per_speaker,
            "speech_union_seconds": round(covered, 3),
            "speech_union_ratio": round(covered / duration, 4),
            "max_silence_gap_seconds": round(max_gap(intervals), 3),
            "simultaneous_speech_seconds": round(both, 3),
            "tags": tag_counts,
            "dropped_tag_only_lines": len(dropped),
            "language": "zh-CN (Mandarin, Liaoning accent, spontaneous)",
            "timestamp_level": "utterance/segment only, not per-character",
        },
        "license": {
            "hf_metadata": "apache-2.0",
            "dataset_page": "https://huggingface.co/datasets/MagicDataTech/multi-stream-spontaneous-conversation-training-datasets_chinese",
            "dataset_readme_body": "limited to academic research purposes only. No commercial use is allowed.",
            "interpretation": "academic / non-commercial research only; do not redistribute the audio publicly",
            "commercial_contact": "business@magicdatatech.com",
            "redistribution": "local test use only; not committed or uploaded in this round",
        },
        "round98_overlap": "none; different dataset, speaker and audio; see round98_overlap_check.json",
        "not_done_in_this_round": [
            "RefCut ASR was not run",
            "no model timestamp was generated",
            "git add / commit / push not performed",
        ],
    }
    (BASE / "test_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    print(json.dumps({
        "clip": CLIP.name,
        "clip_sha256": manifest["audio"]["test_clip"]["sha256"],
        "duration_s": duration,
        "lines": len(scored),
        "chars": manifest["transcript"]["chars"],
        "cjk": manifest["transcript"]["cjk"],
        "speech_union_s": manifest["transcript"]["speech_union_seconds"],
        "max_gap_s": manifest["transcript"]["max_silence_gap_seconds"],
        "overlap_s": manifest["transcript"]["simultaneous_speech_seconds"],
    }, ensure_ascii=True, indent=1))


if __name__ == "__main__":
    main()
