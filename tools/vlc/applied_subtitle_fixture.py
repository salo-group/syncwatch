# SPDX-License-Identifier: Apache-2.0
"""Create an authored two-track Matroska fixture for the VLC output check."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile


ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 320
PlayResY: 180

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,26,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,{alignment},5,5,5,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
{events}
"""

EARLY = """Dialogue: 0,0:00:00.02,0:03:40.00,Default,,0,0,0,,Long caption
Dialogue: 0,0:03:03.18,0:03:04.00,Default,,0,0,0,,Expired overlapping caption"""
LATE = "Dialogue: 0,0:03:03.18,0:03:40.00,Default,,0,0,0,,Late caption"
VIDEO = ("color=gray:s=320x180:r=10:d=300,"
         "drawbox=0:0:24:24:0xbfbfbf:t=fill:enable='gte(t,199)*lt(t,220)',"
         "drawbox=0:0:24:24:0x404040:t=fill:enable='between(t,220,240)'")


def create(destination, ffmpeg):
    with tempfile.TemporaryDirectory(prefix="sw-marked-fixture-", dir=destination.parent) as name:
        directory = Path(name)
        early, late = directory / "early.ass", directory / "late.ass"
        early.write_text(ASS.format(alignment=2, events=EARLY), encoding="ascii", newline="\n")
        late.write_text(ASS.format(alignment=8, events=LATE), encoding="ascii", newline="\n")
        movie = directory / "marked.mkv"
        subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", VIDEO, "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=300",
                        "-i", str(early), "-i", str(late), "-map", "0:v", "-map", "1:a", "-map", "2:s", "-map", "3:s",
                        "-map_metadata", "-1", "-fflags", "+bitexact", "-c:v", "libx264", "-threads:v", "1",
                        "-preset", "ultrafast", "-g", "10", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-c:s", "ass",
                        "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=rus",
                        "-disposition:s:0", "0", "-disposition:s:1", "0", str(movie)],
                       check=True, timeout=60)
        os.link(movie, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("movie", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg", help="Path to the test fixture encoder")
    options = parser.parse_args()
    create(options.movie.absolute(), options.ffmpeg)
