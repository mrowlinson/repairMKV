#!/usr/bin/env zsh
# Encode a tiny "donor" HEVC clip whose VPS/SPS/PPS match the broken file.
#
# THIS IS AN EXAMPLE — edit the x265 options below to match the encoder
# settings of YOUR broken file (extract them with MediaInfo from any intact
# sister file, or from a torrent / release description). The values shown
# here are from the original test case (a 1080p10 web-rip with x265 3.2+9).
#
# Only the bitstream-relevant options actually matter for the parameter sets
# we're going to harvest (resolution, profile/tier/level, ref count, GOP
# structure, SAO/deblock flags, CTU/TU sizes, VUI, etc). Rate-control,
# threading, and analysis-reuse settings have no effect on VPS/SPS/PPS.
set -e
cd "$(dirname "$0")"

W=1920
H=1080
FPS_NUM=24000
FPS_DEN=1001
N_FRAMES=8

# 10-bit YUV 4:2:0 grey frame (pixel value = 512 = mid-grey for 10-bit)
# Each sample is 2 bytes little-endian: 0x00 0x02
python3 - <<PY
import sys
W,H,N = ${W}, ${H}, ${N_FRAMES}
y_size = W*H
c_size = (W//2)*(H//2)
# value 512 = 0x0200 little-endian -> bytes 0x00 0x02
y = b'\x00\x02' * y_size
# chroma 512 too
c = b'\x00\x02' * c_size
frame = y + c + c
with open('donor_in.yuv','wb') as f:
    for _ in range(N):
        f.write(frame)
PY
ls -la donor_in.yuv

# x265 with the exact same options as the source (where they affect the bitstream).
# Threading / log / analysis-reuse omitted (no bitstream impact).
x265 \
  --input donor_in.yuv \
  --input-csp i420 \
  --input-depth 10 \
  --output-depth 10 \
  --input-res ${W}x${H} \
  --fps ${FPS_NUM}/${FPS_DEN} \
  --frames ${N_FRAMES} \
  --profile main10 \
  --high-tier \
  --level-idc 0 \
  --no-allow-non-conformance \
  --no-aud \
  --no-hrd \
  --open-gop \
  --min-keyint 23 \
  --keyint 250 \
  --gop-lookahead 0 \
  --bframes 8 \
  --b-adapt 2 \
  --b-pyramid \
  --bframe-bias 0 \
  --rc-lookahead 46 \
  --lookahead-slices 4 \
  --scenecut 40 \
  --radl 0 \
  --ref 4 \
  --ctu 64 \
  --min-cu-size 8 \
  --rect \
  --no-amp \
  --max-tu-size 32 \
  --tu-inter-depth 1 \
  --tu-intra-depth 1 \
  --limit-tu 0 \
  --rdoq-level 2 \
  --signhide \
  --no-tskip \
  --strong-intra-smoothing \
  --max-merge 3 \
  --limit-refs 3 \
  --limit-modes \
  --me 3 \
  --subme 3 \
  --merange 57 \
  --temporal-mvp \
  --weightp \
  --no-weightb \
  --deblock 0:0 \
  --sao \
  --selective-sao 4 \
  --rd 4 \
  --rskip 1 \
  --psy-rd 2.0 \
  --psy-rdoq 1.0 \
  --cbqpoffs 0 \
  --crqpoffs 0 \
  --crf 23.0 \
  --qcomp 0.60 \
  --qpstep 4 \
  --vbv-maxrate 4100 \
  --vbv-bufsize 15800 \
  --vbv-init 0.9 \
  --ipratio 1.40 \
  --pbratio 1.30 \
  --aq-mode 3 \
  --aq-strength 1.00 \
  --cutree \
  --qg-size 32 \
  --qpmax 69 \
  --qpmin 0 \
  --videoformat 5 \
  --range limited \
  --colorprim bt709 \
  --transfer bt709 \
  --colormatrix bt709 \
  --chromaloc 0 \
  --log2-max-poc-lsb 8 \
  --vui-timing-info \
  --vui-hrd-info \
  --slices 1 \
  --no-repeat-headers \
  --output donor.hevc

ls -la donor.hevc
echo "--- first 256 bytes ---"
xxd -l 256 donor.hevc
