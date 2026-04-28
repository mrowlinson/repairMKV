#!/usr/bin/env python3
"""
extract_streams.py — salvage raw codec streams from a Matroska file whose
EBML/Segment/Tracks headers are damaged but whose Cluster data is intact.

Walks every Cluster, parses SimpleBlock + BlockGroup>Block, decodes the lacing
header, and writes per-track payloads. HEVC tracks are converted from
length-prefixed (HVCC) to Annex-B (start-code) form so ffmpeg can read them
without external CodecPrivate.

Usage:
  extract_streams.py <broken.mkv> <out_prefix>

Produces:
  <out_prefix>.track<N>.bin  (one file per track number seen)
  <out_prefix>.summary.txt   (counts, first bytes, guessed codec)
"""
import os
import sys
import struct

ID_CLUSTER     = 0x1F43B675
ID_TIMECODE    = 0xE7
ID_SIMPLEBLOCK = 0xA3
ID_BLOCKGROUP  = 0xA0
ID_BLOCK       = 0xA1

CLUSTER_MAGIC = b'\x1f\x43\xb6\x75'


def read_vint(buf, off, keep_marker=False):
    """EBML variable-length integer. Returns (value, byte_length)."""
    first = buf[off]
    if first == 0:
        raise ValueError("vint zero byte")
    mask = 0x80
    length = 1
    while not (first & mask):
        mask >>= 1
        length += 1
        if length > 8:
            raise ValueError("vint too long")
    if keep_marker:
        val = first
    else:
        val = first & (mask - 1)
    for i in range(1, length):
        val = (val << 8) | buf[off + i]
    return val, length


def read_id(buf, off):
    """Read an EBML element ID (variable-length). Returns (id, byte_length)."""
    first = buf[off]
    if first & 0x80:
        return buf[off], 1
    if first & 0x40:
        return (buf[off] << 8) | buf[off + 1], 2
    if first & 0x20:
        return (buf[off] << 16) | (buf[off + 1] << 8) | buf[off + 2], 3
    if first & 0x10:
        return (buf[off] << 24) | (buf[off + 1] << 16) | (buf[off + 2] << 8) | buf[off + 3], 4
    raise ValueError(f"bad id 0x{first:02x}")


def split_lacing(frame_data, flags):
    """Given a Block/SimpleBlock frame payload (after track#, timestamp, flags),
    return a list of frames according to the lacing bits in flags."""
    lacing = (flags >> 1) & 0x03  # bits 6..5: 00 none, 01 xiph, 10 fixed, 11 ebml
    if lacing == 0:
        return [frame_data]
    if not frame_data:
        return []
    n_frames = frame_data[0] + 1
    o = 1
    if lacing == 2:  # fixed-size
        body = frame_data[o:]
        sz = len(body) // n_frames
        return [body[i * sz:(i + 1) * sz] for i in range(n_frames)]
    if lacing == 1:  # xiph
        sizes = []
        for _ in range(n_frames - 1):
            s = 0
            while True:
                b = frame_data[o]; o += 1
                s += b
                if b != 255:
                    break
            sizes.append(s)
        out = []
        for s in sizes:
            out.append(frame_data[o:o + s]); o += s
        out.append(frame_data[o:])
        return out
    # EBML lacing
    sizes = []
    first_size, l = read_vint(frame_data, o); o += l
    sizes.append(first_size)
    prev = first_size
    for _ in range(n_frames - 2):
        diff_raw, l = read_vint(frame_data, o, keep_marker=True); o += l
        # strip the leading marker bit and re-sign-extend
        # EBML lacing diffs are signed: subtract 2^(7n-1)-1 type formula
        # Decode marker length
        first_byte = diff_raw >> ((l - 1) * 8)
        # find which bit is the marker
        mask = 0x80
        ml = 1
        while not (first_byte & mask):
            mask >>= 1; ml += 1
        # value bits: total bits - ml leading zeros - 1 marker = l*8 - ml
        bits = l * 8 - ml
        val = diff_raw & ((1 << bits) - 1)
        bias = (1 << (bits - 1)) - 1
        signed = val - bias
        cur = prev + signed
        sizes.append(cur)
        prev = cur
    out = []
    for s in sizes:
        out.append(frame_data[o:o + s]); o += s
    out.append(frame_data[o:])
    return out


def hevc_lengthprefixed_to_annexb(payload):
    """Convert one frame's worth of length-prefixed NALs (4-byte BE length) to
    Annex-B (00 00 00 01 startcode) form. If decoding fails, return raw."""
    out = bytearray()
    o = 0
    while o + 4 <= len(payload):
        nal_len = struct.unpack_from('>I', payload, o)[0]
        o += 4
        if nal_len == 0 or o + nal_len > len(payload):
            return bytes(payload)  # malformed — keep raw
        out += b'\x00\x00\x00\x01'
        out += payload[o:o + nal_len]
        o += nal_len
    if o != len(payload):
        return bytes(payload)
    return bytes(out)


def looks_like_hevc(first_bytes):
    if len(first_bytes) < 6:
        return False
    nal_len = struct.unpack_from('>I', first_bytes, 0)[0]
    if not (1 <= nal_len <= 50_000_000):
        return False
    nal_byte = first_bytes[4]
    nal_type = (nal_byte >> 1) & 0x3F
    return nal_type < 64  # all HEVC NAL types fit in 6 bits


def looks_like_eac3(first_bytes):
    return b'\x0b\x77' in first_bytes[:8]


def guess_codec(first_payload):
    if looks_like_hevc(first_payload):
        return 'hevc'
    if looks_like_eac3(first_payload):
        return 'eac3'
    # simple text / SubStation / SRT will start with printable ASCII
    if first_payload and all(32 <= b < 127 or b in (9, 10, 13) for b in first_payload[:16]):
        return 'text'
    return 'unknown'


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    src = sys.argv[1]
    out_prefix = sys.argv[2]

    size = os.path.getsize(src)
    track_files = {}
    track_counts = {}
    track_first_payload = {}
    track_codec = {}

    f = open(src, 'rb')

    # Find first cluster
    start = 0
    chunk = 8 * 1024 * 1024
    while start < size:
        f.seek(start)
        buf = f.read(chunk + 4)
        idx = buf.find(CLUSTER_MAGIC)
        if idx >= 0:
            cluster_off = start + idx
            break
        start += chunk
    else:
        print("no cluster magic found", file=sys.stderr)
        sys.exit(1)

    print(f"first cluster at 0x{cluster_off:x}", file=sys.stderr)

    pos = cluster_off
    n_clusters = 0
    n_blocks = 0
    last_report = 0

    # Stream cluster-by-cluster — we read header (id+size), then read the
    # cluster payload, then advance.
    while pos < size:
        f.seek(pos)
        head = f.read(16)
        if len(head) < 8:
            break
        if head[:4] != CLUSTER_MAGIC:
            # resync: scan for next cluster magic
            f.seek(pos)
            scan = f.read(chunk)
            idx = scan.find(CLUSTER_MAGIC, 1)
            if idx < 0:
                pos += chunk - 4
                continue
            pos += idx
            continue
        try:
            csize, csz_len = read_vint(head, 4)
        except Exception:
            pos += 1
            continue
        # Detect "unknown size" cluster (all 1s payload)
        # Mask = (1<<(7*csz_len))-1
        unknown_mark = (1 << (7 * csz_len)) - 1
        cluster_payload_off = pos + 4 + csz_len
        if csize == unknown_mark:
            # Walk forward until next cluster magic or EOF
            f.seek(cluster_payload_off)
            # Read until next CLUSTER_MAGIC
            cap = 64 * 1024 * 1024
            big = f.read(cap)
            nxt = big.find(CLUSTER_MAGIC)
            if nxt < 0:
                payload = big
                cluster_end = cluster_payload_off + len(big)
            else:
                payload = big[:nxt]
                cluster_end = cluster_payload_off + nxt
        else:
            cluster_end = cluster_payload_off + csize
            f.seek(cluster_payload_off)
            payload = f.read(csize)

        # Walk inside cluster
        o = 0
        while o < len(payload):
            try:
                eid, eid_len = read_id(payload, o)
                sz, sz_len = read_vint(payload, o + eid_len)
            except Exception:
                break
            body = o + eid_len + sz_len
            if body + sz > len(payload):
                break

            if eid == ID_TIMECODE:
                pass
            elif eid == ID_SIMPLEBLOCK or eid == ID_BLOCK:
                # Note: BLOCK is inside BLOCKGROUP, but format is identical (no keyframe flag)
                try:
                    tn, tn_len = read_vint(payload, body)
                    flags = payload[body + tn_len + 2]
                    frame_data = payload[body + tn_len + 3 : body + sz]
                    frames = split_lacing(frame_data, flags)
                    if tn not in track_files:
                        track_files[tn] = open(f"{out_prefix}.track{tn}.bin", 'wb')
                        track_counts[tn] = 0
                        track_first_payload[tn] = frames[0][:32] if frames else b''
                        track_codec[tn] = guess_codec(track_first_payload[tn])
                    fh = track_files[tn]
                    codec = track_codec[tn]
                    for fr in frames:
                        if codec == 'hevc':
                            fh.write(hevc_lengthprefixed_to_annexb(fr))
                        else:
                            fh.write(fr)
                    track_counts[tn] += len(frames)
                    n_blocks += 1
                except Exception:
                    pass
            elif eid == ID_BLOCKGROUP:
                # Walk into the group looking for Block
                inner_o = body
                inner_end = body + sz
                while inner_o < inner_end:
                    try:
                        iid, iid_len = read_id(payload, inner_o)
                        isz, isz_len = read_vint(payload, inner_o + iid_len)
                    except Exception:
                        break
                    ibody = inner_o + iid_len + isz_len
                    if iid == ID_BLOCK:
                        try:
                            tn, tn_len = read_vint(payload, ibody)
                            flags = payload[ibody + tn_len + 2]
                            frame_data = payload[ibody + tn_len + 3 : ibody + isz]
                            frames = split_lacing(frame_data, flags)
                            if tn not in track_files:
                                track_files[tn] = open(f"{out_prefix}.track{tn}.bin", 'wb')
                                track_counts[tn] = 0
                                track_first_payload[tn] = frames[0][:32] if frames else b''
                                track_codec[tn] = guess_codec(track_first_payload[tn])
                            fh = track_files[tn]
                            codec = track_codec[tn]
                            for fr in frames:
                                if codec == 'hevc':
                                    fh.write(hevc_lengthprefixed_to_annexb(fr))
                                else:
                                    fh.write(fr)
                            track_counts[tn] += len(frames)
                            n_blocks += 1
                        except Exception:
                            pass
                    inner_o = ibody + isz
            o = body + sz

        n_clusters += 1
        pos = cluster_end

        if pos - last_report > 200 * 1024 * 1024:
            pct = 100.0 * pos / size
            print(f"  ... {pct:5.1f}%  clusters={n_clusters}  blocks={n_blocks}", file=sys.stderr)
            last_report = pos

    for fh in track_files.values():
        fh.close()

    summary_path = f"{out_prefix}.summary.txt"
    with open(summary_path, 'w') as s:
        s.write(f"source: {src}\n")
        s.write(f"size:   {size}\n")
        s.write(f"first cluster: 0x{cluster_off:x}\n")
        s.write(f"clusters: {n_clusters}\n")
        s.write(f"blocks:   {n_blocks}\n\n")
        for tn in sorted(track_files.keys()):
            s.write(f"track {tn}: codec={track_codec[tn]} frames={track_counts[tn]} "
                    f"first_bytes={track_first_payload[tn].hex(' ')}\n")
    print(open(summary_path).read(), file=sys.stderr)


if __name__ == '__main__':
    main()
