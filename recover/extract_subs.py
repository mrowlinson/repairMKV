#!/usr/bin/env python3
"""Re-walk the broken MKV and emit a proper SRT for the text-subtitle track.

Assumes default Matroska TimestampScale (1 ms per tick). Subtitles in MKV are
normally stored as Block (inside BlockGroup) with BlockDuration; SimpleBlock
entries are treated as 2-second defaults if found."""
import os, sys, struct

CLUSTER_MAGIC = b'\x1f\x43\xb6\x75'
ID_TIMECODE       = 0xE7
ID_SIMPLEBLOCK    = 0xA3
ID_BLOCKGROUP     = 0xA0
ID_BLOCK          = 0xA1
ID_BLOCKDURATION  = 0x9B

TARGET_TRACK = int(sys.argv[3]) if len(sys.argv) > 3 else 3
SRC = sys.argv[1]
OUT = sys.argv[2]

def read_vint(buf, off, keep_marker=False):
    first = buf[off]
    if first == 0: raise ValueError("vint zero")
    mask = 0x80; length = 1
    while not (first & mask):
        mask >>= 1; length += 1
        if length > 8: raise ValueError("vint too long")
    val = first if keep_marker else (first & (mask - 1))
    for i in range(1, length):
        val = (val << 8) | buf[off+i]
    return val, length

def read_id(buf, off):
    first = buf[off]
    if first & 0x80: return buf[off], 1
    if first & 0x40: return (buf[off]<<8)|buf[off+1], 2
    if first & 0x20: return (buf[off]<<16)|(buf[off+1]<<8)|buf[off+2], 3
    if first & 0x10: return (buf[off]<<24)|(buf[off+1]<<16)|(buf[off+2]<<8)|buf[off+3], 4
    raise ValueError(f"bad id 0x{first:02x}")

def fmt_ts(ms):
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

# Find first cluster
size = os.path.getsize(SRC)
f = open(SRC,'rb')
pos = 0
chunk = 8*1024*1024
first_cluster = None
while pos < size:
    f.seek(pos)
    buf = f.read(chunk + 4)
    idx = buf.find(CLUSTER_MAGIC)
    if idx >= 0:
        first_cluster = pos + idx
        break
    pos += chunk
print(f"first cluster at 0x{first_cluster:x}", file=sys.stderr)

entries = []  # list of (start_ms, dur_ms, text)
pos = first_cluster
n_clusters = 0
last_report = pos
while pos < size:
    f.seek(pos)
    head = f.read(16)
    if len(head) < 8: break
    if head[:4] != CLUSTER_MAGIC:
        # resync
        f.seek(pos)
        scan = f.read(chunk)
        idx = scan.find(CLUSTER_MAGIC, 1)
        if idx < 0: pos += chunk - 4; continue
        pos += idx; continue
    csize, csz_len = read_vint(head, 4)
    unknown = (1 << (7*csz_len)) - 1
    cluster_payload_off = pos + 4 + csz_len
    if csize == unknown:
        f.seek(cluster_payload_off)
        big = f.read(64*1024*1024)
        nxt = big.find(CLUSTER_MAGIC)
        payload = big if nxt < 0 else big[:nxt]
        cluster_end = cluster_payload_off + len(payload)
    else:
        cluster_end = cluster_payload_off + csize
        f.seek(cluster_payload_off)
        payload = f.read(csize)

    cluster_tc = 0
    o = 0
    while o < len(payload):
        try:
            eid, eid_len = read_id(payload, o)
            sz, sz_len = read_vint(payload, o+eid_len)
        except Exception:
            break
        body = o + eid_len + sz_len
        if body + sz > len(payload): break
        if eid == ID_TIMECODE:
            v = 0
            for k in range(sz):
                v = (v << 8) | payload[body+k]
            cluster_tc = v
        elif eid == ID_BLOCKGROUP:
            inner_o = body
            inner_end = body + sz
            block_start_ms = None
            block_dur_ms = None
            block_text = None
            while inner_o < inner_end:
                try:
                    iid, iid_len = read_id(payload, inner_o)
                    isz, isz_len = read_vint(payload, inner_o+iid_len)
                except Exception:
                    break
                ibody = inner_o + iid_len + isz_len
                if iid == ID_BLOCK:
                    try:
                        tn, tn_len = read_vint(payload, ibody)
                        if tn == TARGET_TRACK:
                            ts_delta = struct.unpack_from('>h', payload, ibody+tn_len)[0]
                            # flags = payload[ibody+tn_len+2]  # ignored — subs not laced
                            text = payload[ibody+tn_len+3 : ibody+isz].decode('utf-8','replace')
                            block_start_ms = cluster_tc + ts_delta
                            block_text = text
                    except Exception:
                        pass
                elif iid == ID_BLOCKDURATION:
                    v = 0
                    for k in range(isz):
                        v = (v << 8) | payload[ibody+k]
                    block_dur_ms = v
                inner_o = ibody + isz
            if block_text is not None:
                entries.append((block_start_ms, block_dur_ms or 2000, block_text))
        elif eid == ID_SIMPLEBLOCK:
            # SimpleBlocks for subs are unusual; assume 2s if encountered
            try:
                tn, tn_len = read_vint(payload, body)
                if tn == TARGET_TRACK:
                    ts_delta = struct.unpack_from('>h', payload, body+tn_len)[0]
                    text = payload[body+tn_len+3 : body+sz].decode('utf-8','replace')
                    entries.append((cluster_tc + ts_delta, 2000, text))
            except Exception:
                pass
        o = body + sz

    n_clusters += 1
    pos = cluster_end
    if pos - last_report > 400*1024*1024:
        print(f"  {100*pos/size:.1f}%  entries={len(entries)}", file=sys.stderr)
        last_report = pos

# Write SRT
entries.sort(key=lambda e: e[0])
with open(OUT,'w',encoding='utf-8') as out:
    for i, (start, dur, text) in enumerate(entries, 1):
        end = start + dur
        out.write(f"{i}\n{fmt_ts(start)} --> {fmt_ts(end)}\n{text}\n\n")
print(f"wrote {OUT} with {len(entries)} entries", file=sys.stderr)
