#!/usr/bin/env python3
"""Assemble the cut from the picked takes:  ./edit cut <slug>

picks.json: {"picks": [[start, end, "what's said"], ...]} in source seconds, in the order they play.
An optional 4th value speeds a take up (pitch kept), e.g. [12.4, 18.9, "the long explanation", 1.08]; 1.05-1.12 sounds natural.
Each take gets a tiny lead-in so the first consonant isn't clipped and ends a couple of frames early
(tight cuts keep the pace up), except the very last take, which keeps its full tail. Takes butt together
with no air between them, with 8 ms audio fades at every joint so there are no clicks.
Writes cut.mp4 + cut_map.json (where each take sits on the cut timeline).

Tune the feel in my-style/style.json -> "clip": {"lead_in": 0.03, "end_early": 0.08}
"""
import subprocess
import sys
from pathlib import Path

from common import ROOT, read_json, write_json

job = Path(sys.argv[1])
picks = read_json(job / "picks.json")["picks"]
feel = read_json(ROOT / "my-style" / "style.json", {}).get("clip", {})
LEAD_IN = float(feel.get("lead_in", 0.03))
END_EARLY = float(feel.get("end_early", 0.08))

segs, t = [], 0.0
for k, (s, e, *note) in enumerate(picks):
    last = k == len(picks) - 1
    # snap to whole frames: video can only be cut on frames, so unsnapped edges drift a little per take,
    # and over many takes the cut_map timings (and the captions built from them) fall out of sync
    a = round(round(max(0.0, s - LEAD_IN) * 30) / 30, 4)
    b = round(round((e + 0.08 if last else max(s + 0.2, e - END_EARLY)) * 30) / 30, 4)
    speed = float(note[1]) if len(note) > 1 and note[1] else 1.0
    out = round(round((b - a) / speed * 30) / 30, 4)  # length on the cut, whole frames
    segs.append({"s": a, "e": b, "cut_s": round(t, 3), "cut_e": round(t + out, 3), "note": note[0] if note else "", "speed": speed})
    t += out

parts, ins, inputs = [], [], []
for k, sg in enumerate(segs):
    d = sg["e"] - sg["s"]
    # each take is its own input, seeked to its start: trimming every take out of one shared input makes
    # ffmpeg buffer frames for all of them at once, which runs out of memory on long or high-res footage
    # an exact frame count per take (trim on the decoded stream), so every take is exactly its snapped length
    inputs += ["-ss", f"{sg['s']:.4f}", "-t", f"{d + 0.5:.3f}", "-i", str(job / "source.mp4")]
    nf = round(d * 30)
    sp = sg.get("speed", 1.0)
    nout = round((sg["cut_e"] - sg["cut_s"]) * 30)
    if sp == 1.0:
        parts.append(f"[{k}:v]trim=end_frame={nf},setpts=PTS-STARTPTS[v{k}];"
                     f"[{k}:a]atrim=duration={nf / 30:.4f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d=0.008,afade=t=out:st={max(0, d - 0.008):.3f}:d=0.008[a{k}];")
    else:
        # faster take: retime the picture, time-stretch the voice (pitch kept), then trim both to the exact frame count
        parts.append(f"[{k}:v]trim=end_frame={nf},setpts=(PTS-STARTPTS)/{sp},fps=30,trim=end_frame={nout},setpts=PTS-STARTPTS[v{k}];"
                     f"[{k}:a]atrim=duration={nf / 30:.4f},asetpts=PTS-STARTPTS,atempo={sp},apad,atrim=duration={nout / 30:.4f},"
                     f"afade=t=in:d=0.008,afade=t=out:st={max(0, nout / 30 - 0.008):.3f}:d=0.008[a{k}];")
    ins.append(f"[v{k}][a{k}]")
graph = job / ".cut_filter.txt"
graph.write_text("".join(parts) + "".join(ins) + f"concat=n={len(segs)}:v=1:a=1[v][a]")
tmp = job / "cut.tmp.mp4"
# the Mac's hardware encoder first (fast), x264 if it isn't available
ENCODERS = [["-c:v", "libx264", "-preset", "veryfast", "-crf", "17"]]
if sys.platform == "darwin":
    ENCODERS.insert(0, ["-c:v", "h264_videotoolbox", "-b:v", "16M", "-maxrate", "24M", "-bufsize", "32M"])
for enc in ENCODERS:
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *inputs,
                        "-filter_complex_script", str(graph), "-map", "[v]", "-map", "[a]", "-r", "30", *enc, "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(tmp)])
    if r.returncode == 0:
        break
else:
    sys.exit("ffmpeg couldn't assemble the cut (see the error above)")
tmp.replace(job / "cut.mp4")
graph.unlink()
write_json(job / "cut_map.json", {"duration": round(t, 3), "segments": segs})
src = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(job / "source.mp4")],
                     capture_output=True, text=True).stdout.strip()
print(f"{len(segs)} takes -> cut.mp4 ({float(src):.1f}s raw -> {t:.1f}s). Next: ./edit verify {job.name}")
